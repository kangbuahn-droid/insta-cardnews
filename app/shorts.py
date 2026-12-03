"""쇼핑쇼츠: 영상 1~3개 + 물품명 → 재미있게 소개하는 9:16 쇼츠(자막 + 내레이션) + 플랫폼별 설명글.

흐름(텔레그램):
1. 영상을 보내면서 설명란에 물품명(둘째 줄부터 강조할 점·메모, 숫자만 쓴 줄 = 프로필 링크 번호)
2. accept → prepare: 영상에서 장면 사진을 뽑아 AI가 보고 대본·첫 화면 문구·설명글을 쓴다 → 대본 먼저 확인
   [✅ 영상 만들기] [✏️ 고치기(답장)] [🔄 다른 버전] [🗑 버리기]
3. produce: 타입캐스트로 줄마다 내레이션 → 영상을 세로 화면에 맞추고
   자막(ASS) + 내레이션 + 원본 소리(작게) → 완성본·커버·복사용 제목·설명을 텔레그램으로

사용자와 정한 규칙(2026-12-02):
- 완성 25~35초. 컷 편집은 자유(2026-12-03): AI가 구간(segments)을 골라 자르고 순서를 바꿔도 되고, 흐름은 자연스럽게.
  구간 사이는 XFADE 초 부드러운 화면·소리 전환(xfade/acrossfade).
- 자막은 테두리만(배경 상자 X). 첫 화면 큰 후킹 문구는 내레이터가 0초에 먼저 읽고, 다 읽으면 사라진다(2026-12-03).
- 대본은 광고보다 위트 있는 콘텐츠 + 상품 필요성.
- 원본 속 작은 자막은 그대로 둔다(흐림은 SHORTS_BLUR_TEXT=1 일 때만). 화면 30% 넘게 덮는 큰 글자 구간만 뺀다.
- 완성 길이 = 영상 길이(끝 장면 멈춤 없음). 내레이션은 영상 끝 END_MARGIN 초 전에 끝낸다(fit_clips: 빠르게 → 줄 빼기).
- 대본 한 줄 = 내레이터 한 마디 + 말을 시작할 원본 위치(video, at). 내레이터 한 명만, 처음 고른 목소리 고정.
- 마지막 줄은 언제나 "제품 링크가 궁금하시다면 댓글에 ○○ 남겨주세요"(○○ = comment_word).
- 배경음악은 직접 작곡(music_gen, AI가 분위기 선택), 내레이션 때 덕킹, 끝 페이드아웃(2026-12-02 다시 켬). 자막·제목은 인스타·페이스북·틱톡 버튼을 피한 안전 영역. 왼쪽 위 작은 "광고" 글자.
- 설명글: 쿠팡 파트너스 고지 맨 위, 인스타·페북·틱톡·유튜브별. 유튜브는 #shorts 제목과 고정 댓글 문구 따로.

설정(.env, 모두 선택): SHORTS_TEMPO(말 빠르기), SHORTS_ORIG_VOLUME(원본 소리), SHORTS_BLUR_TEXT,
SHORTS_MUSIC, SHORTS_MUSIC_VOLUME, SHORTS_AD_LABEL, SHORTS_AD_NOTE, SHORTS_NARRATOR, SHORTS_HANDLE, SHORTS_MAX_MB(받을 영상 크기, 기본 20MB).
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

from . import db, links, llm, music_gen, telegram, voice
from .config import DATA_DIR, env

CHANNEL = "shopping"
SHORTS_DIR = DATA_DIR / "images"  # maintenance.cleanup 이 오래된 폴더를 지운다(shopping-<번호>)
W, H, FPS = 1080, 1920, 30
SR = voice.SR
NARRATOR = "내레이터"
GAP = 0.15        # 줄과 줄 사이 최소 쉬는 시간(초)
XFADE = 0.25     # 구간과 구간 사이 부드러운 화면 전환(초). 앞뒤 구간이 이만큼 겹친다
END_MARGIN = 0.8  # 내레이션이 영상 끝보다 이만큼 먼저 끝나게(초). 영상 끝 장면을 멈춰 늘리지 않는다(사용자 요청)
MAX_SPEEDUP = 1.25  # 말이 길 때 이만큼까지 빠르게 읽힌다
CHARS_PER_SEC = 7  # 말 빠르기 어림(1.12배속 한국어, 띄어쓰기 뺀 글자 수)
MIN_SEC, MAX_SEC = 25, 35  # 완성 영상 목표 길이
MAX_VIDEOS = 3
CTA = "제품 링크가 궁금하시다면 댓글에 {word} 남겨주세요"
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


def accept(infos: list[dict], text: str) -> int:
    """영상(1~3개) + 물품명 접수. 새 번호를 돌려준다(영상 내려받기·대본은 prepare 에서)."""
    product, _, notes = text.strip().partition("\n")
    notes, link_no = split_notes(notes)
    infos = infos[:MAX_VIDEOS]
    source = {"product": product.strip(), "notes": notes, "link_no": link_no,
              "videos": [{"url": i["url"]} if i.get("url") else {"file_id": i["file_id"], "file_size": i.get("file_size")}
                         for i in infos]}
    first = infos[0]
    key = f"{first.get('url') or first.get('file_unique_id') or first['file_id']}:{product.strip()}:{random.randrange(1 << 30)}"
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


def source_videos(post_id: int) -> list[Path]:
    src = json.loads(db.get(post_id)["source"])
    videos = src.get("videos") or [{"file_id": src["file_id"]}]  # 예전 글(영상 1개)
    paths = []
    for i, v in enumerate(videos):
        path = work_dir(post_id) / f"source{i}.mp4"
        if not path.exists() or path.stat().st_size == 0:
            if v.get("url"):  # 더우인·샤오홍슈 등 영상 링크
                links.fetch(v["url"], path)
            else:
                download(v["file_id"], path)
        paths.append(path)
    return paths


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


def frames(video: Path, duration: float, out_dir: Path, n: int, tag: str = "") -> tuple[list[tuple[float, Path]], float]:
    """영상에서 고르게 n장(최소 1초 간격) 장면 사진 [(시각, 사진)] 과 간격(초).
    AI가 장면을 보고 구간·대본 타이밍을 정하고, 글자(자막)가 박힌 장면을 고르는 데 쓴다."""
    out_dir.mkdir(parents=True, exist_ok=True)
    n = max(3, min(n, int(round(duration))))
    step = duration / n
    shots = []
    for i in range(n):
        t = round(step * (i + 0.5), 2)
        p = out_dir / f"{tag}f{i:02d}.jpg"
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-ss", f"{t}", "-i", str(video), "-frames:v", "1",
                        "-vf", "scale=384:384:force_original_aspect_ratio=decrease", "-q:v", "5", str(p)], check=True)
        if p.exists():
            shots.append((t, p))
    if not shots:
        raise RuntimeError("영상에서 장면을 뽑지 못했어요")
    return shots, step




BIG_TEXT = 0.3   # 글자 상자가 화면의 30% 넘게 덮으면 그 구간을 뺀다


def blur_on() -> bool:
    """원본 자막 흐리게 가리기. 2026-12-02 사용자 요청으로 기본은 끔(영상이 더 이상해짐). SHORTS_BLUR_TEXT=1 로 켬."""
    return (env("SHORTS_BLUR_TEXT", "0") or "0").strip().lower() in ("1", "true", "yes", "on")
BOX_PAD = 0.02   # 글자 상자 둘레 여유(화면 비율)


def text_regions(frames: list[dict], step: float, duration: float) -> list[list[float]]:
    """글자 박힌 장면들 [{t, x, y, w, h}] → [시작, 끝, x, y, w, h] 구간(이어진 장면은 합치고 상자는 합집합).
    x·y·w·h 는 화면 비율(0~1). 상자가 없으면 화면 전체로 본다."""
    out: list[list[float]] = []
    for f in sorted(frames, key=lambda f: f["t"]):
        t = float(f["t"])
        a, b = max(0.0, t - step / 2 - 0.15), min(duration, t + step / 2 + 0.15)
        x, y = float(f.get("x", 0)), float(f.get("y", 0))
        w, h = float(f.get("w", 1) or 1), float(f.get("h", 1) or 1)
        x0, y0 = max(0.0, x - BOX_PAD), max(0.0, y - BOX_PAD)
        x1, y1 = min(1.0, x + w + BOX_PAD), min(1.0, y + h + BOX_PAD)
        if out and a <= out[-1][1] + 0.05:
            r = out[-1]
            rx1, ry1 = r[2] + r[4], r[3] + r[5]
            r[1] = max(r[1], b)
            r[2], r[3] = min(r[2], x0), min(r[3], y0)
            r[4], r[5] = max(rx1, x1) - r[2], max(ry1, y1) - r[3]
        else:
            out.append([a, b, x0, y0, x1 - x0, y1 - y0])
    return [[round(v, 3) for v in r] for r in out if r[1] - r[0] > 0.05]


def _blur_filter(regions: list, info: dict, k: int) -> tuple[str, str]:
    """구간 동안 글자 상자 부분만 강하게 흐리게(원본 화면 크기 기준). 원본 프레임 시각 t 기준."""
    chain, last = [], f"bin{k}"
    for i, (a, b, x, y, w, h) in enumerate(regions):
        W0, H0 = info["width"], info["height"]
        bw, bh = max(16, int(w * W0) // 2 * 2), max(16, int(h * H0) // 2 * 2)
        bx, by = min(int(x * W0), W0 - bw), min(int(y * H0), H0 - bh)
        chain.append(f"[{last}]split[m{k}_{i}][c{k}_{i}];[c{k}_{i}]crop={bw}:{bh}:{bx}:{by},"
                     f"gblur=sigma=28:steps=3,eq=brightness=-0.03[bl{k}_{i}];"
                     f"[m{k}_{i}][bl{k}_{i}]overlay={bx}:{by}:enable='between(t,{a:.3f},{b:.3f})'[o{k}_{i}]")
        last = f"o{k}_{i}"
    return ";".join(chain), last


def subtract(a: float, b: float, cuts: list) -> list[tuple[float, float]]:
    """[a, b] 구간에서 cuts 를 뺀 조각들(0.4초 미만 조각은 버림)."""
    pieces, cur = [], a
    for c0, c1 in sorted(cuts):
        if c1 <= cur or c0 >= b:
            continue
        if c0 > cur:
            pieces.append((cur, c0))
        cur = max(cur, c1)
    if cur < b:
        pieces.append((cur, b))
    return [(round(x, 2), round(y, 2)) for x, y in pieces if y - x >= 0.4]


def _merge_touching(segs: list[dict]) -> list[dict]:
    """같은 영상에서 바로 이어지는 구간은 하나로(쓸데없는 화면 전환 방지)."""
    out: list[dict] = []
    for sg in segs:
        if out and out[-1]["video"] == sg["video"] and abs(out[-1]["end"] - sg["start"]) < 0.05:
            out[-1] = {**out[-1], "end": sg["end"]}
        else:
            out.append(dict(sg))
    return out


def seg_total(segs: list[dict]) -> float:
    """구간들을 화면 전환(XFADE 초씩 겹침)으로 이었을 때 완성 길이."""
    return sum(s["end"] - s["start"] for s in segs) - XFADE * max(0, len(segs) - 1)


def kept_length(duration: float, cuts: list) -> float:
    return duration - sum(b - a for a, b in cuts)


def to_out(video: int, t: float, segments: list[dict]) -> float | None:
    """원본 위치(영상 번호, 시각) → 완성 영상 시각. 잘려 나간 곳이면 그 뒤 첫 구간 시작. 없으면 None."""
    off, after = 0.0, None
    for sg in segments:
        if sg["video"] == video:
            if sg["start"] <= t < sg["end"]:
                return off + t - sg["start"]
            if after is None and sg["start"] >= t:
                after = off
        off += sg["end"] - sg["start"] - XFADE  # 다음 구간은 화면 전환만큼 겹쳐 시작
    return after


# ---------- 대본 ----------

SYSTEM = """너는 한국 유튜브 쇼츠·인스타 릴스에서 조회수 잘 나오는 '쇼핑쇼츠' 작가 겸 편집자다.
광고처럼 들리면 실패다. 보는 사람이 '재미있는 콘텐츠'로 즐기다가 자연스럽게 "어 이거 필요하다" 싶어지게 만든다.
재미만 있고 왜 필요한지가 없으면 안 되고, 설명만 있고 재미가 없어도 안 된다. 둘 다 꽉 채운다.
완성 영상은 25~35초. 원본 영상 위에 내레이터 한 명의 내레이션과 자막만 얹는다. 다른 인물 목소리는 없다.

[영상 편집: segments] 컷 편집은 자유롭게 한다(사용자 요청).
- 완성 영상에 쓸 원본 구간 목록(완성 영상에 나오는 순서대로). video 는 영상 번호(1부터), start·end 는 그 영상의 초.
- 영상이 1개여도 지루하거나 같은 장면이 반복되는 부분은 빼고, 재미있고 제품이 잘 보이는 장면 위주로 골라 이어 붙인다.
  순서도 이야기(후킹 → 불편 → 해결 → 펀치라인)에 맞으면 바꿔도 된다. 단, 흐름이 자연스러워야 한다:
  · 한 구간은 2초 이상(너무 잘게 자르지 않기), 동작이 중간에 뚝 끊기지 않게 동작 단위로 자른다.
  · 다음 구간은 앞 구간과 이어지는 느낌(같은 동작의 다음 단계, 전→후, 문제→해결)으로 놓는다.
  · 구간 사이는 프로그램이 짧은 화면 전환(0.25초)으로 부드럽게 잇는다.
- 총 길이 25~35초. 원본이 그보다 짧으면 쓸 만한 장면을 거의 다 쓴다.
- 글자(자막)가 박힌 장면은 가능하면 고르지 않는다.

[구성: 6~10줄] 위트가 핵심이다(사용자 요청). 줄마다 하나씩은 피식할 거리를 넣는다:
과장된 상황극, 찰진 비유("이건 거의 집안일 자동 결재 도장"), 의외의 반전, 셀프 디스, 리액션("아니 이게 된다고?"), 말장난, 엉뚱한 상상.
뻔한 설명조("~해서 편리합니다")는 금지. 친구한테 수다 떨듯 능청스럽게. 다만 억지 개그·비하·19금은 피한다.
1. 후킹: 영상 0초에는 프로그램이 hook 두 줄을 내레이터 목소리로 먼저 읽는다. lines 의 첫 줄은 그 바로 뒤에 이어지는 말이다.
   hook 을 그대로 되풀이하지 말고 받아치듯 이어간다(예: hook "아직도 손으로 닦아요? / 이거 하나면 끝" → 첫 줄 "제가 그랬거든요. 팔이 두 배 굵어질 때까지요").
   '대박', '꿀템', '필수템', '역대급' 같은 닳은 말은 쓰지 않는다.
2. 불편 상황(필요성): 이 물건이 없을 때 겪는 짜증나는 순간을 구체적으로, 과장해서 웃기게 그려준다. 누구나 "아 나도" 할 장면.
   (남의 말을 흉내 낼 땐 "~라고 하죠" 처럼 내레이터 말로 녹인다)
3. 해결: 영상 속 물건이 그 불편을 어떻게 없애는지 + 왜 좋은지 한두 가지. 영상에 실제로 보이는 동작·기능만 말하되 리액션·비유로 재미있게.
4. 마무리: 피식 웃게 하는 펀치라인. "지금 구매하세요" 같은 판매 멘트 금지.
   그 뒤 맨 마지막 줄은 프로그램이 "제품 링크가 궁금하시다면 댓글에 ○○ 남겨주세요" 를 자동으로 붙인다. lines 에는 이 멘트를 쓰지 마라.
- comment_word: ○○ 에 들어갈 말. 이 제품과 관련된 쉬운 단어 하나(2~4글자 한글, 예: 청소기 → "먼지", 텀블러 → "보온").

[길이와 타이밍]
- 내레이션은 영상이 끝나기 약 1초 전에 끝나야 한다(영상보다 길면 절대 안 된다). 말 빠르기는 초당 약 7글자(띄어쓰기 제외).
  lines 글자 수 합(띄어쓰기 제외, 처음에 읽는 hook 두 줄 포함, 마지막 댓글 멘트 제외)은 (완성 영상 길이 − 6초) × 6 글자 이하로. 짧고 굵게.
- video·at: 그 줄을 말하기 시작할 원본 위치(영상 번호, 그 영상의 초). 고른 segments 안의 장면 중 말과 맞는 곳. 첫 줄은 hook 을 읽은 직후(약 2~3초)쯤.
  줄 순서는 완성 영상에서 나오는 순서와 같아야 한다.

[대사 규칙]
- 한 줄은 한 번에 말할 길이(대략 8~30자). 입으로 말하는 구어체, 짧게 끊어 리듬감 있게.
- 숫자·영어는 읽는 대로 한글로 쓴다(예: "3초" → "삼 초", "USB" → "유에스비"). 괄호·이모지·특수기호 넣지 않는다.
- 영상에 안 보이는 성능·가격·수치·효과는 지어내지 않는다. 의학적·과장 효능 금지.
- emphasis: 그 줄에서 자막에 노란색으로 강조할 핵심 단어 하나(그 줄 text 안에 그대로 있는 말, 없으면 빈 문자열).

[글자 박힌 장면]
- text_frames: 장면 사진 중 화면에 자막·설명 글씨·광고 문구·워터마크 같은 '덧입힌 글자'가 보이는 사진들(영상 번호, 시각)과
  그 글자들을 모두 감싸는 상자 x, y, w, h(사진 크기 대비 비율 0~1, 왼쪽 위가 0,0). 상자는 글자에 딱 맞게.
  글자가 화면 대부분이면 프로그램이 그 장면을 뺀다.
  제품 자체에 인쇄된 로고·상표·버튼 글씨는 덧입힌 글자가 아니다. 없으면 빈 목록.
  이 장면에는 at 을 두지 않는다.

[그 밖]
- hook: 첫 화면 위쪽에 크게 뜨는 두 줄 후킹 문구(커버 이미지에도 씀). 내레이터가 영상 0초에 이 두 줄을 이어서 먼저 읽고, 다 읽으면 사라진다.
  그러니 소리 내 읽어도 자연스럽고 위트 있게, 짧고 궁금하게. 이모지·기호 없이.
  line1: 흰 글씨. 상황·질문으로 시선 끌기, 8자 안팎 (예: "아직도 손으로 긁어요?", "이게 의자야?", "냥이 급수기인데")
  line2: 빨간 글씨. 반전·펀치라인, 8자 안팎 (예: "이젠 버튼 하나로 끝!", "책상도 된다고??", "집사의 힐링템")
- cover: 커버 이미지로 쓸 장면(영상 번호, 시각). 제품이 가장 잘, 크게, 매력적으로 보이고 글자가 박히지 않은 장면.
- music: 배경음악 분위기. upbeat(밝고 경쾌, 대부분의 생활용품·주방·청소), bouncy(통통 튀고 신나는, 재미있는 아이디어템·아이·반려동물),
  calm(편안한 로파이, 침구·인테리어·힐링·뷰티). 애매하면 upbeat.
- shorts_title: 영상 제목(40자 이하, 궁금증. 페이스북 릴스·유튜브 쇼츠 제목에 씀. #shorts 는 프로그램이 붙임).
- 플랫폼별 설명(posts: platform 이 instagram / facebook / tiktok / youtube 인 항목 4개, 하나씩). 모두 아래 칸을 채운다. 광고 고지·구매 안내·계정 아이디는 프로그램이 붙이니 쓰지 마라.
  hook: 이모지 하나 + 공감 가는 질문 한 줄 (예: "❄️겨울철 자동차 성에, 아직도 손으로 긁으세요?")
  empathy: 그 불편한 상황을 그려주는 한 문장 (예: "추운 아침 출근하려는데 앞유리가 꽁꽁 얼어 있으면 정말 난감하죠?")
  solution: 짧은 해결 한 줄 (예: "이제 손 시리게 긁지 마세요!")
  product: 제품을 나타내는 이모지 하나 + 짧은 제품 이름 (예: "🚗 무선 전동 제설기")
  features: 특징 3~4개, 각 15자 안팎의 짧은 구 (예: "버튼 하나로 360도 회전 제설"). 영상에 보이거나 사용자가 메모로 알려준 것만. 수치(용량·무게 등)는 메모에 있을 때만.
  recommend: 이런 분께 추천하는 1~2줄 + 끝에 이모지 (예: "특히 야외 주차 자주 하시는 분들이라면\n올겨울 미리 챙겨두세요🙌")
  hashtags: instagram 5~8개, facebook 2~3개, tiktok 3~5개(#추천 같은 큰 태그 1개 포함 가능), youtube 3~4개(#shorts 는 빼고).
  플랫폼마다 말투만 살짝 다르게: instagram 기본, facebook 조금 더 이야기체, tiktok 더 짧고 톡 쏘게, youtube 검색에 걸리게 제품 종류 낱말을 넣어서.
"""

PLATFORM_KEYS = ("instagram", "facebook", "tiktok", "youtube")
# 배경음악 분위기(직접 작곡, music_gen). AI가 제품에 맞게 고른다
MUSIC_MOODS = {"upbeat": "밝고 경쾌한 팝", "bouncy": "통통 튀는 신나는 팝", "calm": "편안한 로파이"}

SCHEMA = {
    "type": "object",
    "properties": {
        "hook": {"type": "object", "properties": {"line1": {"type": "string"}, "line2": {"type": "string"}},
                 "required": ["line1", "line2"], "additionalProperties": False},
        "cover": {"type": "object", "properties": {"video": {"type": "integer"}, "t": {"type": "number"}},
                  "required": ["video", "t"], "additionalProperties": False},
        "text_frames": {"type": "array", "items": {"type": "object", "properties": {
            "video": {"type": "integer"}, "t": {"type": "number"},
            "x": {"type": "number"}, "y": {"type": "number"}, "w": {"type": "number"}, "h": {"type": "number"}},
            "required": ["video", "t", "x", "y", "w", "h"], "additionalProperties": False}},
        "segments": {"type": "array", "items": {"type": "object", "properties": {
            "video": {"type": "integer"}, "start": {"type": "number"}, "end": {"type": "number"}},
            "required": ["video", "start", "end"], "additionalProperties": False}},
        "lines": {"type": "array", "items": {"type": "object", "properties": {
            "text": {"type": "string"},
            "emphasis": {"type": "string"},
            "video": {"type": "integer"},
            "at": {"type": "number"}},
            "required": ["text", "emphasis", "video", "at"], "additionalProperties": False}},
        "comment_word": {"type": "string"},
        "music": {"type": "string", "enum": list(MUSIC_MOODS)},
        "shorts_title": {"type": "string"},
        # 플랫폼 4개를 각각 객체로 두면 구조화 출력 문법이 너무 커져 400 오류가 난다 → 같은 모양 하나를 목록으로
        "posts": {"type": "array", "items": {"type": "object", "properties": {
            "platform": {"type": "string", "enum": list(PLATFORM_KEYS)},
            "hook": {"type": "string"}, "empathy": {"type": "string"}, "solution": {"type": "string"},
            "product": {"type": "string"}, "features": {"type": "array", "items": {"type": "string"}},
            "recommend": {"type": "string"}, "hashtags": {"type": "array", "items": {"type": "string"}}},
            "required": ["platform", "hook", "empathy", "solution", "product", "features", "recommend", "hashtags"],
            "additionalProperties": False}},
    },
    "required": ["hook", "cover", "text_frames", "segments", "lines", "comment_word", "music", "shorts_title", "posts"],
    "additionalProperties": False,
}


def look(paths: list[Path], out_dir: Path, budget: int = 40) -> tuple[list[dict], list[tuple[str, bytes]]]:
    """영상들 길이·크기 정보 [{duration, step, ...}] 와 AI에게 보낼 장면 사진 [(설명, jpg)]."""
    infos = [probe(p) for p in paths]
    total = sum(i["duration"] for i in infos)
    images = []
    for k, (p, info) in enumerate(zip(paths, infos)):
        n = max(3, round(budget * info["duration"] / total))
        shots, step = frames(p, info["duration"], out_dir, n, tag=f"v{k}")
        info["step"] = step
        images += [(f"[영상{k + 1} {t:.1f}초]", f.read_bytes()) for t, f in shots]
    return infos, images


def write_script(product: str, notes: str, videos: list[dict], images: list[tuple[str, bytes]],
                 feedback: str | None = None, previous: dict | None = None, avoid: dict | None = None) -> dict:
    vids = "\n".join(f"- 영상{k + 1}: {v['duration']:.1f}초 (사진 약 {v['step']:.1f}초 간격)" for k, v in enumerate(videos))
    prompt = (f"물품명: {product}\n" + (f"강조하고 싶은 점·메모: {notes}\n" if notes else "")
              + f"원본 영상 {len(videos)}개:\n{vids}\n위 사진들은 [영상번호 시각] 의 장면이다. 완성 영상은 {MIN_SEC}~{MAX_SEC}초.\n")
    if previous and feedback:
        prompt += ("\n[지난 대본]\n" + script_text(previous)
                   + f"\n\n[고칠 점] {feedback}\n고칠 점을 반영해 대본 전체를 다시 써라. 지적 안 한 좋은 부분은 살린다.")
    elif avoid:
        prompt += ("\n[이미 보여준 대본: 이것과 다른 후킹·다른 상황으로 새로 써라]\n" + script_text(avoid))
    else:
        prompt += "\n이 물품을 소개하는 쇼핑쇼츠 대본을 써라."
    script = normalize(llm.ask_json(prompt, SCHEMA, system=SYSTEM, effort="medium", max_tokens=8000, images=images), videos)
    over = _spoken_sec(script) - (script["kept"] - END_MARGIN)
    if over > 0.5:  # 내레이션이 영상보다 길면 한 번 줄여 달라고 한다
        limit = int((script["kept"] - 6) * 6)
        prompt += (f"\n\n[중요] 방금 쓴 대본은 내레이션이 약 {_spoken_sec(script):.0f}초로, 완성 영상 {script['kept']:.0f}초보다 길다. "
                   f"lines 글자 수(띄어쓰기 제외)를 {max(limit, 30)}자 이하로 줄여 다시 써라. 줄 수를 줄이고 한 줄을 짧게.")
        script = normalize(llm.ask_json(prompt, SCHEMA, system=SYSTEM, effort="medium", max_tokens=8000, images=images),
                           videos)
    return script


def _clean(text: str) -> str:
    text = re.sub(r"\([^)]*\)|\[[^\]]*\]|（[^）]*）", " ", text)  # (웃음) 같은 지문은 읽지 않는다
    return re.sub(r"\s+", " ", re.sub(r"[(){}\[\]*\"“”]", "", text)).strip()


def _say(text: str) -> str:
    """후킹 문구를 소리 내 읽을 글로: 이모지·기호를 빼고 물음표·느낌표는 하나만."""
    text = re.sub(r"[^\w\s가-힣?!.,~]", " ", _clean(text))
    text = re.sub(r"([?!.~])[?!.~]+", r"\1", text)
    return re.sub(r"\s+", " ", text).strip()


def plan_segments(script: dict, videos: list[dict]) -> tuple[list[dict], dict, list[str], dict]:
    """AI가 고른 구간 + 글자 구간 → 최종 구간 [{video, start, end}] (0부터 센 영상 번호), 영상별 글자 구간, 알림."""
    notes = []
    cuts: dict[int, list] = {}
    blurs: dict[int, list] = {}
    for k, v in enumerate(videos):
        fs = [f for f in script.get("text_frames", []) if int(f.get("video", 1)) - 1 == k]
        regions = text_regions(fs, v.get("step", 1.0), v["duration"])
        # 작은 글자: 기본은 그대로 둠(켜면 그 부분만 흐리게)
        blurs[k] = [r for r in regions if r[4] * r[5] <= BIG_TEXT] if blur_on() else []
        c = [(r[0], r[1]) for r in regions if r[4] * r[5] > BIG_TEXT]  # 큰 글자: 구간 빼기
        if c and kept_length(v["duration"], c) < max(1.5, v["duration"] * 0.3):
            c = []
            notes.append(f"영상{k + 1}은 대부분에 글자가 있어서 글자 구간을 자르지 않았어요")
        cuts[k] = c
    # 컷 편집은 AI가 자유롭게(2026-12-03 사용자 요청). 너무 짧게 골랐거나 못 골랐으면 영상 순서대로 전부
    whole = [{"video": k, "start": 0.0, "end": v["duration"]} for k, v in enumerate(videos)]
    avail = sum(kept_length(v["duration"], cuts[k]) for k, v in enumerate(videos))
    raw = []
    for sg in script.get("segments", []):
        k = int(sg.get("video", 1)) - 1
        if 0 <= k < len(videos):
            a = max(0.0, float(sg["start"]))
            b = min(videos[k]["duration"], float(sg["end"]))
            if b - a >= 0.8:
                raw.append({"video": k, "start": a, "end": b})
    if sum(r["end"] - r["start"] for r in raw) < min(MIN_SEC * 0.5, avail * 0.3):  # AI가 너무 적게 고르면 전부
        raw = whole
    segs, total = [], 0.0
    for sg in raw:
        for a, b in subtract(sg["start"], sg["end"], cuts[sg["video"]]):
            if total >= MAX_SEC + 3:
                break
            b = min(b, a + (MAX_SEC + 3 - total))  # 너무 길면 뒤를 자른다(+3초 여유: 마지막 멘트)
            if b - a >= 0.8:
                segs.append({"video": sg["video"], "start": round(a, 2), "end": round(b, 2)})
                total += b - a
    if not segs:
        raise RuntimeError("쓸 수 있는 영상 구간이 없어요")
    segs = _merge_touching(segs)
    return segs, {k: c for k, c in cuts.items() if c}, notes, {str(k): b for k, b in blurs.items() if b}


def normalize(script: dict, videos: list[dict]) -> dict:
    segs, cuts, notes, blurs = plan_segments(script, videos)
    kept = seg_total(segs)
    lines = []
    for ln in script["lines"]:
        text = _clean(ln["text"])
        if not text or "댓글에" in text and "남겨" in text:  # 마지막 댓글 멘트는 아래에서 직접 붙인다
            continue
        emph = ln.get("emphasis", "").strip()
        k = min(max(int(ln.get("video", 1)) - 1, 0), len(videos) - 1)
        at = to_out(k, float(ln.get("at") or 0), segs)
        lines.append({"speaker": NARRATOR, "text": text, "emphasis": emph if emph and emph in text else "",
                      "video": k, "at": float(ln.get("at") or 0), "out_at": round(at if at is not None else kept, 2)})
    if not lines:
        raise RuntimeError("대본이 비어 있어요")
    hook = script.get("hook") or {}
    said = _say(f"{hook.get('line1', '')} {hook.get('line2', '')}")
    if said:  # 첫 화면 후킹 문구를 내레이터가 먼저 읽는다(사용자 요청 2026-12-03)
        lines = [ln for ln in lines if _say(ln["text"]) != said] or lines  # AI가 같은 말을 또 쓴 줄은 뺀다
        lines.insert(0, {"speaker": NARRATOR, "text": said, "emphasis": "", "video": lines[0]["video"],
                         "at": 0.0, "out_at": 0.0, "hook": True})
    word = _clean(script.get("comment_word", "")).replace(" ", "")[:8] or "링크"
    lines.append({"speaker": NARRATOR, "text": CTA.format(word=word), "emphasis": word, "video": -1, "at": 0.0,
                  "out_at": kept, "cta": True})
    posts = {}
    raw = script.get("posts") or {}
    if isinstance(raw, list):
        raw = {p.get("platform", ""): p for p in raw if isinstance(p, dict)}
    for name, post in raw.items():
        if name not in PLATFORM_KEYS:
            continue
        tags = [(t if t.startswith("#") else f"#{t}").replace(" ", "") for t in post.get("hashtags", []) if t.strip()]
        posts[name] = {**{k: str(post.get(k, "")).strip() for k in ("hook", "empathy", "solution", "product", "recommend")},
                       "features": [f.strip().lstrip("✓✔-• ").strip() for f in post.get("features", []) if f.strip()][:4],
                       "hashtags": tags[:10]}
    return {**script, "lines": lines, "cast": [{"speaker": NARRATOR}], "posts": posts, "comment_word": word,
            "videos": [{"duration": v["duration"], "step": v.get("step", 1.0)} for v in videos],
            "segments": segs, "text_cuts": {str(k): c for k, c in cuts.items()}, "cut_notes": notes,
            "text_blurs": blurs,
            "kept": round(kept, 2)}


def _spoken_sec(script: dict) -> float:
    chars = sum(len(ln["text"].replace(" ", "")) for ln in script["lines"])
    return chars / CHARS_PER_SEC + GAP * len(script["lines"])


def script_text(script: dict) -> str:
    many = len(script.get("videos") or [1]) > 1
    hook = script.get("hook") or {}
    out = ([f"🔥 첫 화면 문구: {hook.get('line1', '')} / 🔴 {hook.get('line2', '')}"] if hook
           else [f"📌 위쪽 제목: {script.get('top_title', '').replace(chr(10), ' / ')}"]) + [""]
    for ln in script["lines"]:
        where = "마지막" if ln.get("cta") else "첫 화면 문구 읽기" if ln.get("hook") else (f"영상{ln['video'] + 1} " if many else "") + f"{ln['at']:.0f}초~"
        out.append(f"🎙 {ln['text']}  ({where})")
    out.append("")
    if music_on():
        out.append(f"🎵 배경음악: {MUSIC_MOODS.get(script.get('music') or 'upbeat', MUSIC_MOODS['upbeat'])} (직접 작곡)")
    segs = script.get("segments") or []
    vids = script.get("videos") or []
    whole = (len(vids) == 1 and len(segs) == 1 and segs[0]["start"] < 0.1
             and segs[0]["end"] > vids[0]["duration"] - 0.1)
    if whole:
        out.append("🎞 원본 영상 그대로 (자르는 곳 없음)")
    else:
        out.append("🎞 편집: " + " → ".join(
            (f"영상{s['video'] + 1} " if many else "") + f"{s['start']:.1f}~{s['end']:.1f}초" for s in segs))
    for k, b in (script.get("text_blurs") or {}).items():
        out.append("🌫 " + (f"영상{int(k) + 1} " if many else "") + "원본 자막 흐리게 가리기: "
                   + ", ".join(f"{r[0]:.1f}~{r[1]:.1f}초" for r in b))
    for k, c in (script.get("text_cuts") or {}).items():
        out.append("✂️ " + (f"영상{int(k) + 1} " if many else "") + "글자 있는 구간 빼기: "
                   + ", ".join(f"{a:.1f}~{b:.1f}초" for a, b in c))
    out += ["✂️ " + n for n in script.get("cut_notes") or []]
    kept, spoken = script.get("kept", 0), _spoken_sec(script)
    out.append(f"⏱ 완성 영상 {kept:.0f}초 · 내레이션 약 {spoken:.0f}초"
               + (" (말이 길어서 조금 빠르게 읽거나 중간 한 줄을 빼서 영상 끝 1초 전에 맞춰요)" if spoken > kept - END_MARGIN else ""))
    if kept < MIN_SEC - 1:
        out.append(f"⚠️ 영상이 {MIN_SEC}초보다 짧아요. 영상을 더 보내 주시면 길게 만들 수 있어요.")
    return "\n".join(out)


PLATFORMS = {"instagram": "인스타그램 릴스", "facebook": "페이스북 릴스", "tiktok": "틱톡", "youtube": "유튜브 쇼츠"}
# 쿠팡 파트너스 지정 고지 문구(2026-12-02 사용자 승인). SHORTS_AD_NOTE 로 바꿀 수 있다
AD_NOTE = "이 포스팅은 쿠팡 파트너스 활동의 일환으로, 이에 따른 일정액의 수수료를 제공받습니다."


def ad_label() -> str:
    return (env("SHORTS_AD_LABEL", "광고") or "").strip()


DEFAULT_HANDLE = "monbang_gu"  # 사용자 계정(2026-12-02). /handle 로 바꿀 수 있다


def handle() -> str:
    """설명 맨 끝에 붙는 계정 아이디(/handle 로 정함)."""
    h = (db.kv_get("shorts_handle") or env("SHORTS_HANDLE") or DEFAULT_HANDLE).strip()
    return f"@{h.lstrip('@')}" if h else ""


LINK_NO = re.compile(r"^\s*(?:링크\s*)?(?:번호\s*)?[:：]?\s*(\d{1,6})\s*번?\s*$")


def split_notes(notes: str) -> tuple[str, str]:
    """메모에서 '430' / '430번' / '번호 430' 같은 줄을 프로필 링크 번호로 빼낸다. (메모, 번호)"""
    keep, no = [], ""
    for line in notes.splitlines():
        m = LINK_NO.match(line)
        if m and not no:
            no = m.group(1)
        else:
            keep.append(line)
    return "\n".join(keep).strip(), no


def ad_note() -> str:
    return (env("SHORTS_AD_NOTE", AD_NOTE) or "").strip()


def youtube_title(script: dict) -> str:
    """유튜브 쇼츠 제목: AI 제목 + #shorts (100자 제한)."""
    t = (script.get("shorts_title") or "").strip()
    if "#shorts" not in t.lower():
        t = (t + " #shorts").strip()
    return t[:100]


def pinned_comment(script: dict, product: str = "") -> str:
    """유튜브 고정 댓글용 문구. 쿠팡 링크 자리는 사용자가 붙여 넣는다."""
    name = ((script.get("posts") or {}).get("youtube") or {}).get("product") or product or "제품"
    return "\n\n".join(b for b in [
        ad_note(),
        f"🛒 {name} 구매 링크 👇\n(여기에 쿠팡 파트너스 링크 붙여넣기)",
        "링크 눌러서 자세히 보시고, 궁금한 점은 댓글로 남겨주세요 😊"] if b)


def caption_text(script: dict, platform: str = "instagram") -> str:
    """플랫폼별 복사용 설명(사용자가 준 예시 형식):
    광고 고지 → 후킹 → 공감 → 해결 → 제품명 → ✓ 특징 → 추천 → 구매 안내(댓글 단어·링크 번호) → 계정 → 해시태그."""
    posts = script.get("posts") or {}
    post = posts.get(platform) or posts.get("instagram") or {}  # 예전 대본엔 youtube 칸이 없다
    note = ad_note()
    word = script.get("comment_word") or "링크"
    no = script.get("link_no") or ""
    blocks = [note, post.get("hook", ""), post.get("empathy", ""), post.get("solution", ""),
              "\n".join([post.get("product", "")] + [f"✓ {f}" for f in post.get("features", [])]).strip(),
              post.get("recommend", "")]
    if post.get("caption"):  # 예전 형식 대본
        blocks = [note, post["caption"]]
    tags = list(post.get("hashtags", []))
    if platform == "youtube":  # 쇼츠 설명란 링크는 잘 안 눌려서 고정 댓글·채널 링크로 안내
        buy = ["🛒 구매 정보가 궁금하다면?", "📌 고정 댓글의 링크를 확인해 주세요!",
               f"📌 또는 채널 프로필 링크 👉 {no}번 검색!" if no else "📌 또는 채널 프로필 링크 👉 (번호)번 검색!",
               "🔔 구독하시면 생활 꿀템 소식을 먼저 받아보실 수 있어요!"]
        tags = ["#shorts"] + [t for t in tags if t.lower() != "#shorts"]
    else:
        buy = ["🛒 구매 정보가 궁금하다면?", f"📌 팔로우 후, 댓글에 '{word}' 남겨주세요!",
               f"📌 또는 프로필 링크 클릭 👉 {no}번 검색!" if no else "📌 또는 프로필 링크 클릭 👉 (번호)번 검색!",
               "📩 팔로우하셔야 누락없이 메세지 도착해요!"]
    if h := handle():
        buy.append(h)
    blocks += ["\n".join(buy), " ".join(tags)]
    return "\n\n".join(b.strip() for b in blocks if b and b.strip())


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
Style: Hook1,{FONT},142,&H00FFFFFF,&H00FFFFFF,&H00000000,&H96000000,-1,0,0,0,100,100,-3,0,1,12,6,8,40,40,{TOP_V - 30},1
Style: Hook2,{FONT},156,&H002B23F0,&H002B23F0,&H00FFFFFF,&HA0000000,-1,0,0,0,100,100,-3,0,1,11,8,8,40,40,{TOP_V + 150},1
Style: Ad,{FONT},34,&H40FFFFFF,&H40FFFFFF,&H80000000,&H00000000,0,0,0,0,100,100,0,0,1,1.5,0,7,70,70,{TOP_V - 70},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    ev = []
    if ad := ad_label():
        ev.append(f"Dialogue: 0,{_ass_time(0)},{_ass_time(total)},Ad,,0,0,0,,{_esc(ad)}")
    top = _esc(script.get("top_title", "")).replace("\n", "\\N").replace("\\n", "\\N")
    hook_end = next((e for ln, (_, e) in zip(script["lines"], timings) if ln.get("hook")), total)
    ev += hook_events(script, 0, min(total, hook_end + 0.15))  # 후킹 문구는 내레이션이 읽고 나면 사라진다
    if top and not script.get("hook"):
        ev.append(f"Dialogue: 1,{_ass_time(0)},{_ass_time(total)},Top,,0,0,0,,{top}")
    for ln, (start, end) in zip(script["lines"], timings):
        if ln.get("hook"):  # 위에 크게 떠 있으니 아래 자막은 안 띄운다
            continue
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


def _fit(text: str, size: int, width: int = 980) -> str:
    """한 줄에 들어가게 글자 폭을 줄인다(한글 한 글자 ≈ 글자 크기, 띄어쓰기·기호는 절반)."""
    est = sum(size * (0.5 if ch in " ?!.,~" else 1.0) for ch in text)
    scale = min(100, int(100 * width / est)) if est else 100
    return ("{\\fscx%d}" % scale if scale < 100 else "") + _esc(text)


def hook_events(script: dict, start: float, end: float) -> list[str]:
    """위쪽 두 줄 후킹 문구: 흰 글씨(검은 테두리) + 빨간 글씨(흰 테두리)."""
    hook = script.get("hook") or {}
    ev = []
    if hook.get("line1"):
        ev.append(f"Dialogue: 4,{_ass_time(start)},{_ass_time(end)},Hook1,,0,0,0,,{_fit(hook['line1'], 142, 1000)}")
    if hook.get("line2"):
        ev.append(f"Dialogue: 4,{_ass_time(start)},{_ass_time(end)},Hook2,,0,0,0,,{_fit(hook['line2'], 156, 1000)}")
    return ev


# ---------- 영상 합치기 ----------

def _layout(info: dict, k: int = 0) -> str:
    """원본을 1080×1920 세로 화면에 맞춘다. 세로 영상은 꽉 채우고, 가로·정사각 영상은 흐린 배경 위에 크게."""
    if info["width"] / info["height"] <= 0.62:
        return f"scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},setsar=1"
    return (f"split[a{k}][b{k}];[a{k}]scale={W // 4}:{H // 4}:force_original_aspect_ratio=increase,crop={W // 4}:{H // 4},"
            f"boxblur=12:2,scale={W}:{H},eq=brightness=-0.08[bg{k}];"
            f"[b{k}]scale={W}:{int(H * 0.62)}:force_original_aspect_ratio=decrease[fg{k}];"
            f"[bg{k}][fg{k}]overlay=(W-w)/2:(H-h)/2-60,setsar=1")


def make_cover(post_id: int, script: dict, srcs: list[Path]) -> Path | None:
    """커버 이미지: AI가 고른 장면(없으면 첫 구간 가운데) + 두 줄 후킹 문구. 인스타·틱톡 커버로 올리면 된다."""
    if not script.get("hook"):
        return None
    d = work_dir(post_id)
    cov = script.get("cover") or {}
    k = int(cov.get("video", 1)) - 1
    if not 0 <= k < len(srcs):
        k = script["segments"][0]["video"]
    t = float(cov.get("t", -1))
    info = probe(srcs[k])
    if not 0 <= t < info["duration"]:
        sg = script["segments"][0]
        k, t = sg["video"], (sg["start"] + sg["end"]) / 2
        info = probe(srcs[k])
    ass = build_ass({**script, "lines": []}, [], 5.0, d / "cover.ass")
    ass_path = str(ass).replace("\\", "/").replace(":", "\\:").replace("'", "\\'")
    out = d / f"cover-{post_id}.jpg"
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-ss", f"{t:.2f}", "-i", str(srcs[k]),
                    "-filter_complex", f"[0:v]{_layout(info)},subtitles='{ass_path}'[v]", "-map", "[v]",
                    "-frames:v", "1", "-q:v", "2", str(out)], check=True)
    return out if out.exists() else None


def fit_clips(script: dict, clips: list[np.ndarray]) -> tuple[dict, list[np.ndarray], str]:
    """내레이션이 영상 끝 END_MARGIN 초 전에 끝나게 맞춘다(영상은 늘리지 않는다).
    길면 먼저 조금 빠르게(최대 MAX_SPEEDUP 배), 그래도 길면 첫 줄·마지막 멘트를 뺀 뒤쪽 줄부터 하나씩 뺀다."""
    kept = float(script.get("kept") or 0)
    budget = kept - END_MARGIN - 0.05
    lines, clips = list(script["lines"]), list(clips)
    note = ""

    def need(cs):
        return sum(len(c) for c in cs) / SR + GAP * (len(cs) - 1)

    if need(clips) > budget:
        speech = sum(len(c) for c in clips) / SR
        room = budget - GAP * (len(clips) - 1)
        factor = min(MAX_SPEEDUP, speech / room) if room > 0 else MAX_SPEEDUP
        if factor > 1.01:
            clips = [_atempo(c, factor) for c in clips]
            note = f"말 {factor:.2f}배 빠르게"
    dropped = []
    first = 2 if lines and lines[0].get("hook") else 1  # 후킹 문구·첫 줄은 남긴다
    while need(clips) > budget and len(lines) > first + 1:
        i = len(lines) - 2  # 마지막 댓글 멘트 바로 앞 줄부터
        if i < first:
            break
        dropped.append(lines[i]["text"])
        del lines[i], clips[i]
    if dropped:
        note = (note + " · " if note else "") + "영상에 맞추느라 뺀 줄: " + " / ".join(reversed(dropped))
    return {**script, "lines": lines}, clips, note


def _atempo(clip: np.ndarray, factor: float) -> np.ndarray:
    """음 높이는 그대로 두고 말만 빠르게(ffmpeg atempo)."""
    raw = (np.clip(clip, -1, 1) * 32767).astype("<i2").tobytes()
    r = subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "s16le", "-ar", str(SR), "-ac", "1", "-i", "pipe:0",
                        "-filter:a", f"atempo={factor:.3f}", "-f", "s16le", "-ar", str(SR), "-ac", "1", "pipe:1"],
                       input=raw, capture_output=True, check=True)
    return np.frombuffer(r.stdout, dtype="<i2").astype(np.float32) / 32768


def plan_timeline(script: dict, clips: list[np.ndarray]) -> tuple[list[float], list[tuple[float, float]], float]:
    """줄마다 말 시작 시각(완성 영상 기준), 자막 (시작, 끝), 전체 길이(= 영상 길이, 늘리지 않음).
    줄은 제 장면(out_at)에 맞춰 시작하되 앞 줄과 겹치지 않고, 뒤 줄들이 영상 끝 END_MARGIN 초 전까지
    들어갈 자리를 남긴다. 마지막 댓글 멘트는 영상 끝 END_MARGIN 초 전에 끝난다."""
    kept = float(script.get("kept") or 0)
    secs = [len(c) / SR for c in clips]
    n = len(secs)
    latest = [0.0] * n  # 뒤에서부터: 이 줄이 늦어도 시작해야 하는 시각
    nxt = kept - END_MARGIN + GAP
    for i in range(n - 1, -1, -1):
        latest[i] = nxt - GAP - secs[i]
        nxt = latest[i]
    starts, timings, prev_end = [], [], 0.0
    for i, (ln, sec) in enumerate(zip(script["lines"], secs)):
        if i == 0:
            want = 0.05
        elif ln.get("cta"):
            want = latest[i]  # 마지막 멘트는 영상 끝에 맞춘다
        else:
            want = float(ln.get("out_at", 0.0))
        start = max(min(want, latest[i]), prev_end + GAP if i else 0.05)
        starts.append(start)
        timings.append((start, start + sec + 0.05))
        prev_end = start + sec
    return starts, timings, max(kept, 1.0)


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


def music_on() -> bool:
    """배경음악(직접 작곡). 2026-12-02 사용자 요청으로 기본 켬. SHORTS_MUSIC=off 로 끔."""
    return (env("SHORTS_MUSIC", "on") or "on").strip().lower() not in ("0", "off", "false", "no")


def music_volume() -> float:
    return float(env("SHORTS_MUSIC_VOLUME", "0.4"))


def make_music(script: dict, total: float, d: Path) -> Path | None:
    """영상 길이에 맞춘 배경음악(끝 1.5초 페이드아웃). 같은 쇼츠는 같은 곡(다시 만들어도 그대로)."""
    if not music_on():
        return None
    mood = script.get("music") if script.get("music") in MUSIC_MOODS else "upbeat"
    seed = int(script.get("music_seed") or 0) or random.randrange(1, 1 << 30)
    script["music_seed"] = seed
    return music_gen.generate(mood, d / f"music-{mood}.wav", seconds=total + 0.3, seed=seed,
                              intro_bars=0, fade_in=0.3)


def _join_segments(lengths: list[float]) -> list[str]:
    """[v0][a0], [v1][a1] … 을 이어 [cv][ca] 로. 구간 사이는 XFADE 초 동안 화면·소리가 부드럽게 겹쳐 넘어간다."""
    if len(lengths) == 1:
        return ["[v0]null[cv]", "[a0]anull[ca]"]
    parts, v, a, off = [], "v0", "a0", 0.0
    for k in range(1, len(lengths)):
        off += lengths[k - 1] - XFADE
        nv, na = ("cv", "ca") if k == len(lengths) - 1 else (f"x{k}", f"y{k}")
        parts.append(f"[{v}][v{k}]xfade=transition=fade:duration={XFADE}:offset={off:.3f}[{nv}]")
        parts.append(f"[{a}][a{k}]acrossfade=d={XFADE}:c1=tri:c2=tri[{na}]")
        v, a = nv, na
    return parts


def render(post_id: int, script: dict, clips: list[np.ndarray], srcs: list[Path]) -> Path:
    """고른 구간들을 순서대로 세로 화면에 맞춰 이어 붙이고 자막·내레이션을 얹는다."""
    d = work_dir(post_id)
    infos = [probe(p) for p in srcs]
    segs = script["segments"]
    starts, timings, total = plan_timeline(script, clips)
    vwav = voice_track(clips, starts, total, d / "voice.wav")
    ass = build_ass(script, timings, total, d / "subs.ass")
    orig_vol = 0.0 if script.get("mute") else float(env("SHORTS_ORIG_VOLUME", "0.15"))  # 🔇 버튼이면 원본 소리 끔
    cmd, parts, n_in = ["ffmpeg", "-y", "-loglevel", "error"], [], 0
    for k, sg in enumerate(segs):
        info, length = infos[sg["video"]], sg["end"] - sg["start"]
        cmd += ["-ss", f"{sg['start']:.3f}", "-t", f"{length:.3f}", "-i", str(srcs[sg["video"]])]
        vi, ai = n_in, f"{n_in}:a"
        n_in += 1
        if not info["audio"]:
            cmd += ["-f", "lavfi", "-t", f"{length:.3f}", "-i", "anullsrc=r=48000:cl=stereo"]
            ai = f"{n_in}:a"
            n_in += 1
        # 원본 자막 흐리게: 이 구간과 겹치는 것만, 구간 안 시각으로 바꿔서
        regs = [[max(0.0, r[0] - sg["start"]), r[1] - sg["start"], *r[2:]]
                for r in (script.get("text_blurs") or {}).get(str(sg["video"]), [])
                if blur_on() and r[1] > sg["start"] and r[0] < sg["end"]]
        src = f"[{vi}:v]setpts=PTS-STARTPTS,fps={FPS}"
        if regs:
            chain, last = _blur_filter(regs, info, k)
            parts.append(f"{src}[bin{k}];{chain}")
            src = f"[{last}]null"
        parts.append(f"{src},{_layout(info, k)},trim=0:{length:.3f},setpts=PTS-STARTPTS,settb=AVTB,format=yuv420p[v{k}]")
        parts.append(f"[{ai}]asetpts=PTS-STARTPTS,aresample=48000,aformat=channel_layouts=stereo,"
                     f"apad,atrim=0:{length:.3f}[a{k}]")
    cmd += ["-i", str(vwav)]
    music = make_music(script, total, d)
    if music:
        cmd += ["-i", str(music)]
    ass_path = str(ass).replace("\\", "/").replace(":", "\\:").replace("'", "\\'")
    parts += _join_segments([sg["end"] - sg["start"] for sg in segs])
    parts += [
              f"[cv]subtitles='{ass_path}',format=yuv420p[v]",
              f"[ca]volume={orig_vol},apad[o]",
              f"[{n_in}:a]aresample=48000,aformat=channel_layouts=stereo,volume=1.6[vo]"]
    if music:  # 배경음악: 작게 깔고 내레이션이 나올 때 더 줄인다(사이드체인 덕킹)
        parts += ["[vo]asplit[vo1][vsc]",
                  f"[{n_in + 1}:a]aresample=48000,aformat=channel_layouts=stereo,volume={music_volume():.3f}[mu]",
                  "[mu][vsc]sidechaincompress=threshold=0.05:ratio=2:attack=30:release=350[md]",
                  "[vo1][o][md]amix=inputs=3:duration=first:normalize=0,alimiter=limit=0.95[a]"]
    else:
        parts.append("[vo][o]amix=inputs=2:duration=first:normalize=0,alimiter=limit=0.95[a]")
    out = d / f"shorts-{post_id}.mp4"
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
                       reply_markup=_buttons([("✅ 영상 만들기", f"smake:{post_id}"), ("🔇 원본 소리 없이 만들기", f"smute:{post_id}")],
                                             [("✏️ 고치기", f"sfix:{post_id}"), ("🔄 다른 버전", f"sredo:{post_id}")],
                                             [("🗑 버리기", f"discard:{post_id}")]))


def prepare(post_id: int, feedback: str | None = None, other: bool = False) -> None:
    """영상 내려받기 → 장면 사진 → 대본 → 텔레그램으로 대본 확인 요청."""
    row = db.get(post_id)
    src_info = json.loads(row["source"])
    try:
        videos, images = look(source_videos(post_id), work_dir(post_id) / "frames")
        old = json.loads(row["script"]) if row["script"] else None
        if old and "segments" not in old:
            old = None  # 예전 방식 대본은 참고하지 않는다
        script = write_script(src_info["product"], src_info.get("notes", ""), videos, images,
                              feedback=feedback, previous=old if feedback else None, avoid=old if other else None)
    except Exception as e:
        db.update(post_id, status="failed", error=str(e)[:500])
        raise
    script["link_no"] = src_info.get("link_no", "")
    db.update(post_id, script=script, status="script_review", error=None)
    send_script(post_id, script, src_info["product"])


def produce(post_id: int, mute: bool | None = None) -> None:
    """확정된 대본으로 목소리 → 영상 → 완성본 전달. mute: True 면 원본 소리를 빼고 내레이션만(None 이면 지난 설정 그대로)."""
    if not voice.available():
        telegram.send_text("⚠️ 목소리를 만들려면 서버 .env 에 TYPECAST_API_KEY 가 있어야 해요. 넣은 뒤 다시 ✅ 를 눌러 주세요.")
        db.update(post_id, status="script_review")
        return
    row = db.get(post_id)
    script = json.loads(row["script"])
    if mute is not None:
        script["mute"] = mute
    product = json.loads(row["source"])["product"]
    db.update(post_id, status="rendering")
    try:
        if "segments" not in script:
            raise RuntimeError("예전 방식 대본이에요. 🔄 다른 버전을 눌러 새 대본을 받아 주세요")
        srcs = source_videos(post_id)
        clips, cast_note = voice_clips(script)
        script, clips, fit_note = fit_clips(script, clips)
        if fit_note:
            cast_note = f"{cast_note}\n⏱ {fit_note}" if cast_note else f"⏱ {fit_note}"
        out = render(post_id, script, clips, srcs)
        try:
            cover = make_cover(post_id, script, srcs)
        except Exception as e:  # 커버가 안 돼도 영상은 보낸다
            print(f"[cover] {e}")
            cover = None
    except Exception as e:
        db.update(post_id, status="script_review", error=str(e)[:500])
        raise
    db.update(post_id, script=script, video=str(out), status="delivered")
    deliver(post_id, product, script, out, cast_note, cover)


def deliver(post_id: int, product: str, script: dict, video: Path, cast_note: str = "", cover: Path | None = None) -> None:
    size = video.stat().st_size / 1024 / 1024
    caption = (f"🎬 #{post_id} [{product}] 쇼핑쇼츠 완성!" + (" (🔇 원본 소리 없음)" if script.get("mute") else "")
               + (f"\n🎙 {cast_note}" if cast_note else ""))
    if size < 49:
        telegram.send_video(video, caption, name=f"shorts-{post_id}.mp4")
    else:
        telegram.send_text(caption + f"\n⚠️ 영상이 {size:.0f}MB 라 텔레그램으로 못 보내요. 서버 {video} 에 있어요.")
    if cover:
        telegram.send_file(cover, "🖼 커버 이미지 (올릴 때 '커버 편집'에서 이 사진을 고르면 첫 화면이 돼요)",
                           name=f"cover-{post_id}.jpg", mime="image/jpeg")
    telegram.send_text("📋 영상 제목 (길게 눌러 복사)\n\n" + script["shorts_title"])
    send_captions(script, product)
    telegram.send_text(f"#{post_id} 고치고 싶으면 ✏️ 를 누르고 답장으로 알려 주세요(대본부터 다시 와요).",
                       reply_markup=_buttons([("✏️ 고쳐서 다시", f"sfix:{post_id}"), ("🔄 다른 버전", f"sredo:{post_id}")],
                                             [("🎙 내레이터 목소리 바꾸기", f"snarr:{post_id}")],
                                             [("🔊 원본 소리 넣어 다시", f"sunmute:{post_id}") if script.get("mute")
                                              else ("🔇 원본 소리 빼고 다시", f"smute:{post_id}")]))


def set_link_no(post_id: int, no: str) -> bool:
    """만든 뒤에 프로필 링크 번호를 넣고 설명글을 다시 보낸다."""
    row = db.get(post_id)
    if not row or row["channel"] != CHANNEL or not row["script"]:
        return False
    script = json.loads(row["script"])
    script["link_no"] = no
    db.update(post_id, script=script)
    send_captions(script, json.loads(row["source"] or "{}").get("product", ""))
    return True


def send_captions(script: dict, product: str = "") -> None:
    """플랫폼별 설명글. 유튜브는 제목(#shorts)·설명·고정 댓글을 따로 보낸다."""
    for key, name in PLATFORMS.items():
        if key == "youtube":
            telegram.send_text("📋 유튜브 쇼츠 제목 (길게 눌러 복사)\n\n" + youtube_title(script))
        telegram.send_text(f"📋 {name} 설명·해시태그 (길게 눌러 복사)\n\n" + caption_text(script, key))
    telegram.send_text("📌 유튜브 고정 댓글 (올린 뒤 댓글로 달고 '고정' 하세요. 쿠팡 링크만 바꿔 넣으면 돼요)\n\n"
                       + pinned_comment(script, product))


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
