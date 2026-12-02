"""쇼핑쇼츠: 영상 1개 + 물품명 → 재미있게 소개하는 9:16 쇼츠(자막 + 내레이션).

흐름(텔레그램):
1. 영상을 보내면서 설명란에 물품명(둘째 줄부터는 강조하고 싶은 점·메모, 선택)
2. accept → prepare: 영상에서 장면 사진을 뽑아 AI가 보고 대본을 쓴다 → 대본 먼저 확인
   [✅ 영상 만들기] [✏️ 고치기(답장)] [🔄 다른 버전] [🗑 버리기]
3. produce: 타입캐스트로 줄마다 내레이션 → 원본 영상을 받은 그대로(순서·길이 유지) 세로 화면에 맞추고
   자막(ASS) + 내레이션 + 원본 소리(작게) → 완성본과 복사용 제목·설명을 텔레그램으로

원본 영상은 자르거나 순서를 바꾸지 않는다(사용자 요청 2026-12-02). 예외: 원본에 글자(자막)가 박힌 구간은 뺀다.
AI가 장면 사진(약 1초 간격)에서 글자가 박힌 사진을 골라 주면 그 앞뒤 반 간격씩을 잘라낸다.
대본 한 줄 = 내레이터 한 마디 + 말을 시작할 원본 영상 시각(at). 내레이션이 영상보다 길면 마지막 장면을 멈춘 채 이어간다.
목소리: 내레이터 한 명만(인물 목소리 없음). 쇼핑쇼츠에 어울리는 밝은 목소리를 처음 한 번 고른 뒤 고정(채널 목소리).

설정(.env, 모두 선택):
SHORTS_TEMPO=1.12        말 빠르기(타입캐스트 audio_tempo)
SHORTS_ORIG_VOLUME=0.15  원본 영상 소리 크기(0 이면 끔)
SHORTS_AD_LABEL=광고      화면 왼쪽 위에 내내 작게 보이는 광고 표시(배경 없이 글자만, 비우면 안 넣음)
SHORTS_AD_NOTE=...       설명란 맨 앞에 붙는 광고·수수료 고지 문구
배경음악은 넣지 않는다(사용자 요청 2026-12-02). 원본 영상 소리만 작게 깐다.
자막·제목은 인스타 릴스·페이스북·틱톡 화면의 버튼·글씨(아래쪽 약 25%, 오른쪽 아이콘 줄, 맨 위 메뉴)를 피한 안전 영역에 둔다.
SHORTS_MAX_MB=20         받을 수 있는 영상 크기(텔레그램 봇 기본 한도 20MB)
"""
from __future__ import annotations

import json
import random
import re
import subprocess
import wave
from pathlib import Path

import httpx
import numpy as np

from . import db, llm, telegram, voice
from .config import DATA_DIR, env

CHANNEL = "shopping"
SHORTS_DIR = DATA_DIR / "images"  # maintenance.cleanup 이 오래된 폴더를 지운다(shopping-<번호>)
W, H, FPS = 1080, 1920, 30
SR = voice.SR
NARRATOR = "내레이터"
GAP = 0.15        # 줄과 줄 사이 최소 쉬는 시간(초)
CHARS_PER_SEC = 7  # 말 빠르기 어림(1.12배속 한국어, 띄어쓰기 뺀 글자 수)
FONT = "Noto Sans CJK KR"
# 안전 영역: 세 앱 모두 아래쪽 약 480px(설명·버튼), 오른쪽 약 170px(좋아요·댓글 아이콘), 위쪽 약 220px(메뉴)를 가린다.
SUB_V = 640   # 자막 아랫단이 화면 아래에서 640px 위(= 화면 높이의 2/3 지점 근처)
TOP_V = 300   # 위쪽 고정 제목 윗단


def work_dir(post_id: int) -> Path:
    d = SHORTS_DIR / f"{CHANNEL}-{post_id}"
    d.mkdir(parents=True, exist_ok=True)
    return d


# ---------- 영상 받기 ----------

def video_in(msg: dict) -> dict | None:
    """텔레그램 메시지에 담긴 영상 정보(file_id, file_size). 영상이 아니면 None."""
    if msg.get("video"):
        return msg["video"]
    doc = msg.get("document") or {}
    if str(doc.get("mime_type", "")).startswith("video/"):
        return doc
    return None


def too_big(info: dict) -> bool:
    return int(info.get("file_size") or 0) > float(env("SHORTS_MAX_MB", "20")) * 1024 * 1024


def accept(info: dict, text: str) -> int:
    """영상 + 물품명 접수. 새 번호를 돌려준다(영상 내려받기·대본은 prepare 에서)."""
    product, _, notes = text.strip().partition("\n")
    source = {"product": product.strip(), "notes": notes.strip(), "file_id": info["file_id"],
              "file_size": info.get("file_size")}
    key = f"{info.get('file_unique_id') or info['file_id']}:{product.strip()}:{random.randrange(1 << 30)}"
    return db.insert_post(CHANNEL, key, source)  # type: ignore[return-value]


def download(file_id: str, out: Path) -> Path:
    f = telegram.call("getFile", file_id=file_id)
    url = f"https://api.telegram.org/file/bot{telegram._token()}/{f['file_path']}"
    with httpx.stream("GET", url, timeout=300) as r:
        r.raise_for_status()
        with open(out, "wb") as fh:
            for chunk in r.iter_bytes():
                fh.write(chunk)
    return out


def source_video(post_id: int) -> Path:
    path = work_dir(post_id) / "source.mp4"
    if not path.exists() or path.stat().st_size == 0:
        src = json.loads(db.get(post_id)["source"])
        download(src["file_id"], path)
    return path


# ---------- 영상 살펴보기 ----------

def probe(video: Path) -> dict:
    out = subprocess.run(["ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(video)],
                         check=True, capture_output=True, text=True).stdout
    data = json.loads(out)
    v = next((s for s in data["streams"] if s.get("codec_type") == "video"), None)
    if not v:
        raise RuntimeError("영상 화면을 찾지 못했어요(소리만 있는 파일인가요?)")
    w, h = int(v["width"]), int(v["height"])
    rot = int((v.get("tags") or {}).get("rotate", 0) or 0)
    for sd in v.get("side_data_list") or []:
        rot = int(sd.get("rotation", rot) or rot)
    if abs(rot) in (90, 270):
        w, h = h, w
    dur = float(data["format"].get("duration") or v.get("duration") or 0)
    if dur <= 0.3:
        raise RuntimeError("영상 길이를 알 수 없어요")
    return {"duration": dur, "width": w, "height": h,
            "audio": any(s.get("codec_type") == "audio" for s in data["streams"])}


def frames(video: Path, duration: float, out_dir: Path, max_n: int = 40) -> tuple[list[tuple[float, Path]], float]:
    """약 1초 간격(길면 최대 max_n장) 장면 사진 [(시각, 사진)] 과 간격(초).
    AI가 장면을 보고 대본 타이밍을 정하고, 글자(자막)가 박힌 장면을 고르는 데 쓴다."""
    out_dir.mkdir(parents=True, exist_ok=True)
    n = max(4, min(max_n, int(round(duration))))
    step = duration / n
    shots = []
    for i in range(n):
        t = round(step * (i + 0.5), 2)
        p = out_dir / f"f{i:02d}.jpg"
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-ss", f"{t}", "-i", str(video), "-frames:v", "1",
                        "-vf", "scale=384:384:force_original_aspect_ratio=decrease", "-q:v", "5", str(p)], check=True)
        if p.exists():
            shots.append((t, p))
    if not shots:
        raise RuntimeError("영상에서 장면을 뽑지 못했어요")
    return shots, step


def text_cuts(text_frames: list[float], step: float, duration: float) -> list[tuple[float, float]]:
    """글자가 박힌 장면 시각들 → 잘라낼 구간(앞뒤 반 간격씩, 붙어 있으면 합침)."""
    ranges: list[list[float]] = []
    for t in sorted(text_frames):
        a, b = max(0.0, t - step / 2), min(duration, t + step / 2)
        if ranges and a <= ranges[-1][1] + 0.05:
            ranges[-1][1] = max(ranges[-1][1], b)
        else:
            ranges.append([a, b])
    return [(round(a, 2), round(b, 2)) for a, b in ranges if b - a > 0.05]


def kept_length(duration: float, cuts: list) -> float:
    return duration - sum(b - a for a, b in cuts)


def to_kept(t: float, cuts: list) -> float:
    """원본 시각 → 글자 구간을 뺀 뒤의 시각(잘린 구간 안이면 그 구간 끝으로)."""
    out = t
    for a, b in cuts:
        if t >= b:
            out -= b - a
        elif t > a:
            out -= t - a
    return max(0.0, out)


# ---------- 대본 ----------

SYSTEM = """너는 한국 유튜브 쇼츠·인스타 릴스에서 조회수 잘 나오는 '쇼핑쇼츠' 작가다.
광고처럼 들리면 실패다. 친구가 "야 이거 봐봐" 하고 보여주는 느낌, 재미·공감·호기심으로 끝까지 보게 만든다.
영상은 받은 그대로(순서·길이 그대로) 쓰고, 그 위에 내레이터 한 명의 내레이션과 자막만 얹는다. 다른 인물 목소리는 없다.

[구성: 6~10줄]
1. 후킹(첫 줄, 영상 0초에 바로, 2초 안): 스크롤을 멈추게 하는 한마디. 공감 질문·반전·의외의 상황·짧은 감탄.
   (예: "이거 쓰고 남편이 청소 담당 됐어요", "아직도 이렇게 해요?") '대박', '꿀템', '필수템', '역대급' 같은 닳은 말로 시작하지 않는다.
2. 불편 상황: 이 물건이 없을 때 겪는 짜증나는 순간을 내레이터가 위트있게 그려준다. 누구나 "아 나도" 할 장면.
   (남의 말을 흉내 낼 땐 "~라고 하죠" 처럼 내레이터 말로 녹인다)
3. 해결: 영상 속 물건이 그 불편을 어떻게 없애는지. 영상에 실제로 보이는 동작·기능만 말한다.
4. 마무리: 피식 웃게 하는 한마디 + 가벼운 참여 유도(예: "이거 필요한 사람 태그", "써본 사람 후기 좀"). "지금 구매하세요" 같은 판매 멘트 금지.

[길이와 타이밍]
- 내레이션 전체 길이는 '글자 박힌 장면을 뺀 영상 길이'에 맞춘다. 말 빠르기는 초당 약 7글자(띄어쓰기 제외).
  영상보다 말이 길면 안 된다. 영상이 길면 줄 사이에 여유를 두고, 짧으면 줄 수를 줄인다.
- at: 그 줄을 말하기 시작할 원본 영상 시각(초). 장면 사진의 시각을 보고 말과 맞는 장면에 맞춘다. 첫 줄은 0. 줄 순서대로 커져야 한다.

[대사 규칙]
- 한 줄은 한 번에 말할 길이(대략 8~30자). 입으로 말하는 구어체, 짧게 끊어 리듬감 있게.
- 숫자·영어는 읽는 대로 한글로 쓴다(예: "3초" → "삼 초", "USB" → "유에스비"). 괄호·이모지·특수기호 넣지 않는다.
- 영상에 안 보이는 성능·가격·수치·효과는 지어내지 않는다. 의학적·과장 효능 금지.
- emphasis: 그 줄에서 자막에 노란색으로 강조할 핵심 단어 하나(그 줄 text 안에 그대로 있는 말, 없으면 빈 문자열).

[글자 박힌 장면]
- text_frames: 장면 사진 중 화면에 자막·설명 글씨·광고 문구 같은 '덧입힌 글자'가 보이는 사진의 시각 목록.
  이 장면들은 영상에서 잘라낸다(우리 자막과 겹치지 않게). 제품 자체에 인쇄된 로고·상표·버튼 글씨는 덧입힌 글자가 아니다. 없으면 빈 목록.
  이 장면 시각에는 at 을 두지 않는다.

[그 밖]
- top_title: 영상 내내 위쪽에 떠 있는 제목. 궁금증을 남기는 짧은 문구(최대 2줄, 줄바꿈은 \\n, 한 줄 12자 이하).
- shorts_title: 영상 제목(40자 이하, 궁금증. 페이스북 릴스·유튜브 제목에 씀).
- 플랫폼별 설명(광고 고지는 프로그램이 따로 붙이니 쓰지 마라, 판매 멘트 없이):
  instagram: 공감 가는 2~3문장 + 댓글 유도 한 줄, 해시태그 5~8개.
  facebook: 친구에게 얘기하듯 조금 더 이야기체 2~4문장, 해시태그 2~3개.
  tiktok: 짧고 톡 쏘는 한두 줄(밈 말투 가능), 해시태그 3~5개(#추천 같은 큰 태그 1개 포함 가능).
"""

SCHEMA = {
    "type": "object",
    "properties": {
        "top_title": {"type": "string"},
        "text_frames": {"type": "array", "items": {"type": "number"}},
        "lines": {"type": "array", "items": {"type": "object", "properties": {
            "text": {"type": "string"},
            "emphasis": {"type": "string"},
            "at": {"type": "number"}},
            "required": ["text", "emphasis", "at"], "additionalProperties": False}},
        "shorts_title": {"type": "string"},
        "posts": {"type": "object", "properties": {p: {"type": "object", "properties": {
            "caption": {"type": "string"}, "hashtags": {"type": "array", "items": {"type": "string"}}},
            "required": ["caption", "hashtags"], "additionalProperties": False} for p in ("instagram", "facebook", "tiktok")},
            "required": ["instagram", "facebook", "tiktok"], "additionalProperties": False},
    },
    "required": ["top_title", "text_frames", "lines", "shorts_title", "posts"],
    "additionalProperties": False,
}


def write_script(product: str, notes: str, shots: list[tuple[float, Path]], step: float, duration: float,
                 feedback: str | None = None, previous: dict | None = None, avoid: dict | None = None) -> dict:
    images = [(f"[장면 {t:.1f}초]", p.read_bytes()) for t, p in shots]
    prompt = (f"물품명: {product}\n" + (f"강조하고 싶은 점·메모: {notes}\n" if notes else "")
              + f"원본 영상 길이: {duration:.1f}초. 위 사진들은 약 {step:.1f}초 간격으로 뽑은 해당 시각 장면이다. "
              f"at 은 0~{max(0.0, duration - 1):.1f} 사이.\n")
    if previous and feedback:
        prompt += ("\n[지난 대본]\n" + script_text(previous)
                   + f"\n\n[고칠 점] {feedback}\n고칠 점을 반영해 대본 전체를 다시 써라. 지적 안 한 좋은 부분은 살린다.")
    elif avoid:
        prompt += ("\n[이미 보여준 대본: 이것과 다른 후킹·다른 상황으로 새로 써라]\n" + script_text(avoid))
    else:
        prompt += "\n이 물품을 소개하는 쇼핑쇼츠 대본을 써라."
    script = llm.ask_json(prompt, SCHEMA, system=SYSTEM, effort="medium", max_tokens=6000, images=images)
    return normalize(script, duration, step)


def normalize(script: dict, duration: float, step: float = 1.0) -> dict:
    cuts = text_cuts([float(t) for t in script.get("text_frames", [])], step, duration)
    cut_note = ""
    if cuts and (kept_length(duration, cuts) < 3 or kept_length(duration, cuts) < duration * 0.3):
        cuts, cut_note = [], "영상 대부분에 글자가 있어서 자르지 않고 그대로 썼어요"
    lines = []
    for ln in script["lines"]:
        text = re.sub(r"\([^)]*\)|\[[^\]]*\]|（[^）]*）", " ", ln["text"])  # (웃음) 같은 지문은 읽지 않는다
        text = re.sub(r"\s+", " ", re.sub(r"[(){}\[\]*\"“”]", "", text)).strip()
        if not text:
            continue
        emph = ln.get("emphasis", "").strip()
        lines.append({"speaker": NARRATOR, "text": text, "emphasis": emph if emph and emph in text else "",
                      "at": max(0.0, min(float(ln.get("at") or 0), duration - 1))})
    if not lines:
        raise RuntimeError("대본이 비어 있어요")
    lines.sort(key=lambda ln: ln["at"])
    posts = {}
    for name, post in (script.get("posts") or {}).items():
        tags = [(t if t.startswith("#") else f"#{t}").replace(" ", "") for t in post.get("hashtags", []) if t.strip()]
        posts[name] = {"caption": post.get("caption", "").strip(), "hashtags": tags[:10]}
    return {**script, "lines": lines, "cast": [{"speaker": NARRATOR}], "posts": posts, "duration": duration,
            "cuts": cuts, "cut_note": cut_note, "kept": round(kept_length(duration, cuts), 2)}


def _spoken_sec(script: dict) -> float:
    chars = sum(len(ln["text"].replace(" ", "")) for ln in script["lines"])
    return chars / CHARS_PER_SEC + GAP * len(script["lines"])


def script_text(script: dict) -> str:
    out = [f"📌 위쪽 제목: {script['top_title'].replace(chr(10), ' / ')}", ""]
    for ln in script["lines"]:
        out.append(f"🎙 {ln['text']}  ({ln['at']:.0f}초~)")
    out.append("")
    cuts = script.get("cuts") or []
    if cuts:
        out.append("✂️ 원본 글자 있는 구간 빼기: " + ", ".join(f"{a:.1f}~{b:.1f}초" for a, b in cuts))
    elif script.get("cut_note"):
        out.append("✂️ " + script["cut_note"])
    else:
        out.append("✂️ 원본 영상 그대로 (자르는 곳 없음)")
    kept, spoken = script.get("kept", script.get("duration", 0)), _spoken_sec(script)
    out.append(f"⏱ 영상 {kept:.0f}초 · 내레이션 약 {spoken:.0f}초"
               + (" (말이 더 길어서 끝 장면을 잠깐 멈춰요)" if spoken > kept + 0.5 else ""))
    return "\n".join(out)


PLATFORMS = {"instagram": "인스타그램 릴스", "facebook": "페이스북 릴스", "tiktok": "틱톡"}
AD_NOTE = "광고 | 이 영상은 제휴 마케팅 활동의 일환으로, 구매 시 일정액의 수수료를 받을 수 있습니다."


def ad_label() -> str:
    return (env("SHORTS_AD_LABEL", "광고") or "").strip()


def caption_text(script: dict, platform: str = "instagram") -> str:
    """플랫폼별 복사용 설명: 광고 고지(맨 앞) + 설명 + 해시태그."""
    post = (script.get("posts") or {}).get(platform) or {}
    note = (env("SHORTS_AD_NOTE", AD_NOTE) or "").strip()
    body = f"{post.get('caption', '')}\n\n{' '.join(post.get('hashtags', []))}".strip()
    return f"{note}\n\n{body}".strip() if note else body


# ---------- 목소리(타입캐스트) ----------

def cast_voices(script: dict) -> dict[str, tuple[str, str]]:
    """speaker → (voice_id, 이름). 내레이터는 처음 고른 목소리를 계속 쓴다(SHORTS_NARRATOR 또는 /narrator 로 바꿈)."""
    voices = voice.tc_voices()
    if not voices:
        raise RuntimeError("타입캐스트 목소리 목록이 비어 있어요")
    by_id = {v["voice_id"]: v for v in voices}
    by_name = {voice._tc_name(v): v["voice_id"] for v in voices}
    fixed: dict[str, tuple[str, str]] = {}
    pinned = env("SHORTS_NARRATOR") or db.kv_get("shorts_narrator") or ""
    vid = pinned if pinned in by_id else by_name.get(pinned, "")
    if vid:
        fixed[NARRATOR] = (vid, voice._tc_name(by_id[vid]))
    need = [c for c in script["cast"] if c["speaker"] not in fixed]
    if need:
        catalog = "\n".join(
            f"{v['voice_id']} | {voice._tc_name(v)} | {v.get('gender', '')} | {v.get('age', '')} | {','.join(v.get('use_cases') or [])}"
            for v in voices)[:60000]
        schema = {"type": "object", "properties": {"cast": {"type": "array", "items": {
            "type": "object", "properties": {"speaker": {"type": "string"}, "voice_id": {"type": "string"}},
            "required": ["speaker", "voice_id"], "additionalProperties": False}}},
            "required": ["cast"], "additionalProperties": False}
        who = "\n".join(f"- {c['speaker']}" for c in need)
        lines = "\n".join(ln["text"] for ln in script["lines"])
        avoid = [by_id[v] for v in (db.kv_get("shorts_narrator_avoid") or "").split(",") if v in by_id]
        prompt = ("한국어 쇼핑 쇼츠의 내레이터 목소리를 타입캐스트 목록에서 하나 골라라(speaker 는 '내레이터').\n"
                  "- 쇼핑쇼츠·유튜브 진행에 어울리는 밝고 또렷하고 리듬감 있는, 실제 사람처럼 자연스러운 목소리.\n"
                  "- 너무 홈쇼핑·뉴스 같거나 느린 낭독체, 과장된 캐릭터 목소리는 피한다.\n"
                  "- 한국어 이름의 목소리를 우선. voice_id 는 목록에 있는 것만.\n"
                  + (f"- 내레이터로 이 목소리들은 쓰지 마라(사용자가 바꿔 달라고 함): {', '.join(voice._tc_name(v) for v in avoid)}\n"
                     if avoid and NARRATOR not in fixed else "")
                  + f"\n[고를 사람]\n{who}\n\n[대본]\n{lines}\n\n[목소리 목록: voice_id | 이름 | 성별 | 나이 | 용도]\n{catalog}")
        got = llm.ask_json(prompt, schema, max_tokens=2000)["cast"]
        for c in got:
            if c["voice_id"] in by_id and c["speaker"] not in fixed:
                fixed[c["speaker"]] = (c["voice_id"], voice._tc_name(by_id[c["voice_id"]]))
    missing = [c["speaker"] for c in script["cast"] if c["speaker"] not in fixed]
    if missing:
        raise RuntimeError(f"목소리를 못 정한 사람: {', '.join(missing)}")
    if NARRATOR in fixed and not pinned:
        db.kv_set("shorts_narrator", fixed[NARRATOR][0])  # 채널 목소리로 고정
    return fixed


def tts(text: str, voice_id: str, prev: str, nxt: str) -> np.ndarray:
    return voice.tc_tts(text, voice_id, prev, nxt, tempo=float(env("SHORTS_TEMPO", "1.12")))


def _trim_silence(x: np.ndarray, thresh: float = 0.01) -> np.ndarray:
    idx = np.where(np.abs(x) > thresh)[0]
    if not len(idx):
        return x
    a, b = max(0, idx[0] - int(SR * 0.03)), min(len(x), idx[-1] + int(SR * 0.08))
    return x[a:b]


def voice_clips(script: dict) -> tuple[list[np.ndarray], str]:
    table = cast_voices(script)
    texts = [ln["text"] for ln in script["lines"]]
    clips = []
    for i, ln in enumerate(script["lines"]):
        prev, nxt = " ".join(texts[max(0, i - 2):i]), " ".join(texts[i + 1:i + 3])
        clips.append(_trim_silence(tts(ln["text"], table[ln["speaker"]][0], prev, nxt)))
    script["voice_cast"] = {sp: name for sp, (_, name) in table.items()}
    note = ", ".join(f"{sp}: {name}" for sp, (_, name) in table.items())
    return clips, note


# ---------- 자막(ASS) ----------

def _ass_time(t: float) -> str:
    t = max(0.0, t)
    return f"{int(t // 3600)}:{int(t % 3600 // 60):02d}:{t % 60:05.2f}"


def _esc(s: str) -> str:
    return s.replace("\\", "").replace("{", "(").replace("}", ")")


def chunks(text: str, limit: int = 15) -> list[str]:
    """자막을 화면에 한 번에 보일 만큼(최대 2줄)씩 자른다. 끊는 곳은 문장부호 → 띄어쓰기."""
    parts = [p.strip() for p in re.split(r"(?<=[.!?,~…])\s+", text) if p.strip()]
    out = []
    for p in parts:
        words, cur = p.split(" "), ""
        for w in words:
            if cur and len(cur) + 1 + len(w) > limit * 2:
                out.append(cur)
                cur = w
            else:
                cur = f"{cur} {w}".strip()
        if cur:
            out.append(cur)
    return out


def _wrap(s: str, limit: int = 15) -> str:
    if len(s) <= limit:
        return s
    words, best = s.split(" "), None
    for i in range(1, len(words)):  # 두 줄 길이가 가장 비슷한 곳에서 줄바꿈
        a, b = " ".join(words[:i]), " ".join(words[i:])
        if best is None or abs(len(a) - len(b)) < abs(len(best[0]) - len(best[1])):
            best = (a, b)
    return f"{best[0]}\\N{best[1]}" if best else s


def build_ass(script: dict, timings: list[tuple[float, float]], total: float, out: Path) -> Path:
    """자막: 아래쪽 큰 글씨(강조 단어 노란색, 인물 대사는 하늘색 테두리) + 위쪽 고정 제목(노란 상자)."""
    head = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {W}
PlayResY: {H}
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Sub,{FONT},80,&H00FFFFFF,&H00FFFFFF,&H00000000,&H64000000,-1,0,0,0,100,100,0,0,1,7,3,2,90,190,{SUB_V},1
Style: Talk,{FONT},80,&H00FFFFFF,&H00FFFFFF,&H00B46A1E,&H64000000,-1,0,0,0,100,100,0,0,1,7,3,2,90,190,{SUB_V},1
Style: Who,{FONT},44,&H00FFFFFF,&H00FFFFFF,&H00B46A1E,&H00000000,-1,0,0,0,100,100,0,0,3,10,0,2,90,190,{SUB_V + 200},1
Style: Top,{FONT},76,&H00111111,&H00111111,&H0000E1FF,&H00000000,-1,0,0,0,100,100,0,0,3,18,0,8,90,190,{TOP_V},1
Style: Ad,{FONT},34,&H40FFFFFF,&H40FFFFFF,&H80000000,&H00000000,0,0,0,0,100,100,0,0,1,1.5,0,7,70,70,{TOP_V - 70},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    ev = []
    if ad := ad_label():
        ev.append(f"Dialogue: 0,{_ass_time(0)},{_ass_time(total)},Ad,,0,0,0,,{_esc(ad)}")
    top = _esc(script.get("top_title", "")).replace("\n", "\\N").replace("\\n", "\\N")
    if top:
        ev.append(f"Dialogue: 1,{_ass_time(0)},{_ass_time(total)},Top,,0,0,0,,{top}")
    for ln, (start, end) in zip(script["lines"], timings):
        talk = ln["speaker"] != NARRATOR
        style = "Talk" if talk else "Sub"
        if talk:
            ev.append(f"Dialogue: 2,{_ass_time(start)},{_ass_time(end)},Who,,0,0,0,,{_esc(ln['speaker'])}")
        parts = chunks(ln["text"])
        weights = [max(1, len(p.replace(" ", ""))) for p in parts]
        t = start
        for p, w in zip(parts, weights):
            d = (end - start) * w / sum(weights)
            txt = _wrap(_esc(p))
            if ln["emphasis"] and ln["emphasis"] in txt:
                txt = txt.replace(ln["emphasis"], "{\\c&H00F0FF&}" + _esc(ln["emphasis"]) + "{\\c&HFFFFFF&}", 1)
            # 살짝 튀어나오는 효과
            ev.append(f"Dialogue: 3,{_ass_time(t)},{_ass_time(t + d)},{style},,0,0,0,,"
                      "{\\fscx88\\fscy88\\t(0,90,\\fscx100\\fscy100)}" + txt)
            t += d
    out.write_text(head + "\n".join(ev) + "\n", encoding="utf-8")
    return out


# ---------- 영상 합치기 ----------

def _layout(info: dict) -> str:
    """원본을 1080×1920 세로 화면에 맞춘다. 세로 영상은 꽉 채우고, 가로·정사각 영상은 흐린 배경 위에 크게."""
    if info["width"] / info["height"] <= 0.62:
        return f"scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},setsar=1"
    return (f"split[a][b];[a]scale={W // 4}:{H // 4}:force_original_aspect_ratio=increase,crop={W // 4}:{H // 4},"
            f"boxblur=12:2,scale={W}:{H},eq=brightness=-0.08[bg];"
            f"[b]scale={W}:{int(H * 0.62)}:force_original_aspect_ratio=decrease[fg];"
            f"[bg][fg]overlay=(W-w)/2:(H-h)/2-60,setsar=1")


def plan_timeline(script: dict, clips: list[np.ndarray]) -> tuple[list[float], list[tuple[float, float]], float]:
    """줄마다 말 시작 시각(잘라낸 뒤 영상 기준), 자막 (시작, 끝), 전체 길이.
    줄은 at 에 맞춰 시작하되 앞 줄과 겹치지 않게 밀린다. 말이 영상보다 길면 전체 길이가 늘어난다(끝 장면 멈춤)."""
    cuts = script.get("cuts") or []
    kept = script.get("kept") or script.get("duration") or 0
    starts, timings, prev_end = [], [], 0.0
    for i, (ln, c) in enumerate(zip(script["lines"], clips)):
        start = 0.05 if i == 0 else max(to_kept(ln.get("at", 0.0), cuts), prev_end + GAP)
        end = start + len(c) / SR
        starts.append(start)
        timings.append((start, end + 0.05))
        prev_end = end
    return starts, timings, max(float(kept), prev_end + 0.5)


def voice_track(clips: list[np.ndarray], starts: list[float], total: float, out: Path) -> Path:
    track = np.zeros(int(SR * (total + 0.5)), dtype=np.float32)
    for t, c in zip(starts, clips):
        i = int(SR * t)
        track[i:i + len(c)] += c[: max(0, len(track) - i)]
    peak = float(np.abs(track).max()) or 1.0
    track = track / peak * 0.95
    with wave.open(str(out), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes((track * 32767).astype(np.int16).tobytes())
    return out


def _keep_expr(cuts: list) -> str:
    return "not(" + "+".join(f"between(t,{a:.3f},{b:.3f})" for a, b in cuts) + ")"


def render(post_id: int, script: dict, clips: list[np.ndarray], src: Path) -> Path:
    """원본 영상을 받은 그대로(글자 구간만 빼고) 세로 화면에 맞추고 자막·내레이션을 얹는다."""
    d = work_dir(post_id)
    info = probe(src)
    cuts = [tuple(c) for c in script.get("cuts") or []]
    kept = kept_length(info["duration"], cuts)
    script = {**script, "kept": kept}
    starts, timings, total = plan_timeline(script, clips)
    vwav = voice_track(clips, starts, total, d / "voice.wav")
    ass = build_ass(script, timings, total, d / "subs.ass")
    orig_vol = float(env("SHORTS_ORIG_VOLUME", "0.15"))
    pad = max(0.0, total - kept) + 0.5
    out = d / f"shorts-{post_id}.mp4"
    cmd = ["ffmpeg", "-y", "-loglevel", "error", "-i", str(src)]
    if not info["audio"]:
        cmd += ["-f", "lavfi", "-t", f"{info['duration']:.2f}", "-i", "anullsrc=r=48000:cl=stereo"]
    cmd += ["-i", str(vwav)]
    a_in, v_in = ("0:a", 1) if info["audio"] else ("1:a", 2)
    sel = f"select='{_keep_expr(cuts)}',setpts=N/{FPS}/TB," if cuts else ""
    asel = f"aselect='{_keep_expr(cuts)}',asetpts=N/SR/TB," if cuts else ""
    ass_path = str(ass).replace("\\", "/").replace(":", "\\:").replace("'", "\\'")
    parts = [f"[0:v]fps={FPS},{sel}{_layout(info)},tpad=stop_mode=clone:stop_duration={pad:.2f},"
             f"subtitles='{ass_path}',format=yuv420p[v]",
             f"[{a_in}]{asel}aresample=48000,aformat=channel_layouts=stereo,volume={orig_vol},apad[o]",
             f"[{v_in}:a]aresample=48000,aformat=channel_layouts=stereo,volume=1.6[vo]",
             "[vo][o]amix=inputs=2:duration=first:normalize=0,alimiter=limit=0.95[a]"]
    cmd += ["-filter_complex", ";".join(parts), "-map", "[v]", "-map", "[a]",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "21", "-pix_fmt", "yuv420p", "-r", str(FPS),
            "-c:a", "aac", "-b:a", "160k", "-ar", "48000", "-movflags", "+faststart", "-t", f"{total:.2f}", str(out)]
    subprocess.run(cmd, check=True)
    return out


# ---------- 텔레그램 흐름 ----------

def _buttons(*rows):
    return telegram._buttons(*rows)


def send_script(post_id: int, script: dict, product: str) -> None:
    telegram.send_text(f"📝 #{post_id} [{product}] 쇼츠 대본이에요. 괜찮으면 ✅ 를 눌러 주세요(그때 목소리·영상을 만들어요).")
    telegram.send_text(script_text(script))
    telegram.send_text(f"#{post_id} 대본 어때요?\n고칠 곳은 ✏️ 를 누르고 답장으로 보내 주세요. (예: '후킹 더 세게', '마지막 멘트 바꿔줘')",
                       reply_markup=_buttons([("✅ 영상 만들기", f"smake:{post_id}")],
                                             [("✏️ 고치기", f"sfix:{post_id}"), ("🔄 다른 버전", f"sredo:{post_id}")],
                                             [("🗑 버리기", f"discard:{post_id}")]))


def prepare(post_id: int, feedback: str | None = None, other: bool = False) -> None:
    """영상 내려받기 → 장면 사진 → 대본 → 텔레그램으로 대본 확인 요청."""
    row = db.get(post_id)
    src_info = json.loads(row["source"])
    try:
        video = source_video(post_id)
        info = probe(video)
        shots, step = frames(video, info["duration"], work_dir(post_id) / "frames")
        old = json.loads(row["script"]) if row["script"] else None
        script = write_script(src_info["product"], src_info.get("notes", ""), shots, step, info["duration"],
                              feedback=feedback, previous=old if feedback else None, avoid=old if other else None)
    except Exception as e:
        db.update(post_id, status="failed", error=str(e)[:500])
        raise
    db.update(post_id, script=script, status="script_review", error=None)
    send_script(post_id, script, src_info["product"])


def produce(post_id: int) -> None:
    """확정된 대본으로 목소리 → 영상 → 완성본 전달."""
    if not voice.available():
        telegram.send_text("⚠️ 목소리를 만들려면 서버 .env 에 TYPECAST_API_KEY 가 있어야 해요. 넣은 뒤 다시 ✅ 를 눌러 주세요.")
        db.update(post_id, status="script_review")
        return
    row = db.get(post_id)
    script = json.loads(row["script"])
    product = json.loads(row["source"])["product"]
    db.update(post_id, status="rendering")
    try:
        src = source_video(post_id)
        clips, cast_note = voice_clips(script)
        out = render(post_id, script, clips, src)
    except Exception as e:
        db.update(post_id, status="script_review", error=str(e)[:500])
        raise
    db.update(post_id, script=script, video=str(out), status="delivered")
    deliver(post_id, product, script, out, cast_note)


def deliver(post_id: int, product: str, script: dict, video: Path, cast_note: str = "") -> None:
    size = video.stat().st_size / 1024 / 1024
    caption = f"🎬 #{post_id} [{product}] 쇼핑쇼츠 완성!" + (f"\n🎙 {cast_note}" if cast_note else "")
    if size < 49:
        telegram.send_video(video, caption, name=f"shorts-{post_id}.mp4")
    else:
        telegram.send_text(caption + f"\n⚠️ 영상이 {size:.0f}MB 라 텔레그램으로 못 보내요. 서버 {video} 에 있어요.")
    telegram.send_text("📋 영상 제목 (길게 눌러 복사)\n\n" + script["shorts_title"])
    for key, name in PLATFORMS.items():
        telegram.send_text(f"📋 {name} 설명·해시태그 (길게 눌러 복사)\n\n" + caption_text(script, key))
    telegram.send_text(f"#{post_id} 고치고 싶으면 ✏️ 를 누르고 답장으로 알려 주세요(대본부터 다시 와요).",
                       reply_markup=_buttons([("✏️ 고쳐서 다시", f"sfix:{post_id}"), ("🔄 다른 버전", f"sredo:{post_id}")],
                                             [("🎙 내레이터 목소리 바꾸기", f"snarr:{post_id}")]))


def reset_narrator() -> None:
    """지금 내레이터 목소리를 빼고 다음 영상에서 새로 고른다."""
    cur = db.kv_get("shorts_narrator") or ""
    avoid = [v for v in (db.kv_get("shorts_narrator_avoid") or "").split(",") if v]
    if cur and cur not in avoid:
        avoid.append(cur)
    db.kv_set("shorts_narrator_avoid", ",".join(avoid[-8:]))
    db.kv_set("shorts_narrator", "")


def new_narrator(post_id: int) -> None:
    reset_narrator()
    produce(post_id)
