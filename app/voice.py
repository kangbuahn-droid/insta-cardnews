"""릴스 목소리: 대사를 등장인물마다 다른 목소리로 읽어 준다.

VOICE_PROVIDER = typecast | openai (비우면 TYPECAST_API_KEY 가 있으면 타입캐스트)
- typecast: TYPECAST_API_KEY, 모델 TYPECAST_MODEL(기본 ssfm-v30). 타입캐스트 목소리 목록에서 AI가 배역을 고른다.
  감정은 앞뒤 문장을 보고 자동으로 넣는다(SmartPrompt).
VOICE_LINES = all(기본: 서술까지 전부) | dialogue(표지 제목 + 대사만, 30초대)

- 등장인물마다 어울리는 목소리와 말투를 AI(Claude)가 이야기를 보고 정한다(이야기마다 엄마가 30대일 수도, 할머니일 수도 있어서).
- 서술(대사가 아닌 줄)은 이야기를 들려주는 '나' 목소리로 읽는다.
- 장마다 음성 길이에 맞춰 영상 장 길이를 늘린다(reels.make_video 의 durations).
설정: VOICE_MODEL(기본 gpt-4o-mini-tts). 채널 extra.voice: true 면 릴스에 기본 적용(기본은 꺼짐).
비용: gpt-4o-mini-tts 는 음성 1분에 약 $0.015(약 20원). 릴스 1편 40초 안팎이면 약 15원.
"""
from __future__ import annotations

import io
import json
import re
import wave
from pathlib import Path

import httpx
import numpy as np

from .config import env
from .renderer import _story_lines

SR = 24000  # OpenAI TTS wav 샘플레이트
VOICES = ["alloy", "ash", "ballad", "coral", "echo", "fable", "nova", "onyx", "sage", "shimmer", "verse"]
NARRATOR = "나"

CAST_SCHEMA = {
    "type": "object",
    "properties": {"cast": {"type": "array", "items": {
        "type": "object",
        "properties": {"speaker": {"type": "string"}, "voice": {"type": "string", "enum": VOICES},
                       "instructions": {"type": "string"}},
        "required": ["speaker", "voice", "instructions"], "additionalProperties": False}}},
    "required": ["cast"], "additionalProperties": False,
}

# AI 배역이 실패했을 때 쓰는 기본 목소리
DEFAULT_CAST = {
    "나": ("coral", "30대 한국 여성. 친구에게 옛날 이야기를 들려주듯 차분하고 따뜻하게, 감정을 살짝 담아서."),
    "엄마": ("sage", "한국 엄마. 다정하고 포근한 말투."),
    "아빠": ("ash", "30~40대 한국 아빠. 다정하고 약간 장난스러운 말투."),
    "할머니": ("ballad", "70대 한국 할머니. 느리고 정감 있는 말투."),
    "할아버지": ("onyx", "70대 한국 할아버지. 낮고 느긋한 말투."),
}
KID = ("shimmer", "4~7살 한국 아이. 높은 목소리로 신나고 천진난만하게, 아이처럼 또박또박하지 않게.")


def provider() -> str:
    p = (env("VOICE_PROVIDER") or "").strip().lower()
    if p:
        return p
    # OpenAI 목소리는 부자연스러워서 자동으로는 쓰지 않는다(VOICE_PROVIDER=openai 로 직접 지정할 때만)
    return "typecast" if env("TYPECAST_API_KEY") else "none"


def _slide_lines(slide: dict) -> list[tuple[str, str]]:
    """(말한 사람, 문장) 목록. 서술은 '나'. 기본은 대사만 읽어 영상을 짧게 유지."""
    everything = (env("VOICE_LINES") or "all").lower() == "all"
    if slide["type"] == "cover":
        return [(NARRATOR, _spoken(slide["title"]))]
    if slide["type"] == "outro":
        return [(NARRATOR, slide["title"])] if everything else []
    out = []
    for ln in _story_lines(slide.get("body", "")):
        if not (everything or ln["who"]):
            continue
        text = _spoken(ln["text"])
        if text:
            out.append((ln["who"] or NARRATOR, text))
    return out


def _spoken(text: str) -> str:
    """소리 내어 읽을 부분만: (입모양으로) 같은 괄호 속 지문과 *강조표시* 기호는 읽지 않는다."""
    text = re.sub(r"\([^)]*\)|\[[^\]]*\]|（[^）]*）", " ", text).replace("*", "")
    return re.sub(r"\s+", " ", text).strip()


def cast(script: dict) -> dict[str, tuple[str, str]]:
    """등장인물 → (목소리, 말투 지시). 이야기를 보고 AI가 배역을 정한다."""
    speakers = sorted({who for s in script["slides"] for who, _ in _slide_lines(s)})
    table = {w: DEFAULT_CAST.get(w, KID) for w in speakers}
    try:
        from .writer import MODEL, _client
        story = "\n".join(f"[{s['type']}] {s['title']}\n{s.get('body', '')}" for s in script["slides"])
        r = _client().beta.messages.create(
            model=MODEL, max_tokens=3000,
            messages=[{"role": "user", "content": (
                "아래 육아 썰을 오디오 웹툰처럼 읽을 성우 배역을 정해라. '나'는 서술자(이야기를 들려주는 사람)다.\n"
                f"말한 사람 목록: {', '.join(speakers)}\n"
                "이야기 속 관계를 보고 각자의 나이·성별을 판단해라(예: '엄마'가 서술자의 어머니면 할머니 나이).\n"
                "voice 는 OpenAI TTS 목소리. 여성: coral, nova, sage, shimmer / 남성: ash, echo, onyx, verse, ballad / 중성: alloy, fable.\n"
                "아이는 shimmer 나 nova 처럼 밝은 목소리, 한 이야기 안에서 사람마다 다른 목소리를 쓴다.\n"
                "instructions 는 한국어로: 나이, 성별, 말투, 감정(예: '5살 남자아이. 높고 신난 목소리, 아이처럼 천진하게').\n"
                "모든 줄은 자연스러운 한국어 억양으로 읽게 한다.\n\n" + story)}],
            output_config={"effort": "low", "format": {"type": "json_schema", "schema": CAST_SCHEMA}},
            betas=["server-side-fallback-2026-07-01"], fallbacks="default",
        )
        got = json.loads("".join(b.text for b in r.content if b.type == "text"))["cast"]
        for c in got:
            if c["speaker"] in table:
                table[c["speaker"]] = (c["voice"], c["instructions"])
    except Exception as e:
        print(f"[voice] 배역 자동 지정 실패, 기본 목소리 사용: {e}", flush=True)
    return table


def _tts(text: str, voice: str, instructions: str) -> np.ndarray:
    r = httpx.post("https://api.openai.com/v1/audio/speech",
                   headers={"Authorization": f"Bearer {env('OPENAI_API_KEY')}"},
                   json={"model": env("VOICE_MODEL", "gpt-4o-mini-tts"), "voice": voice, "input": text,
                         "instructions": instructions + " 한국어 원어민 발음으로.", "response_format": "wav"},
                   timeout=120)
    if r.status_code >= 400:
        raise RuntimeError(f"OpenAI 음성 오류: {r.text[:200]}")
    with wave.open(io.BytesIO(r.content)) as w:
        raw = w.readframes(w.getnframes())
    return np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768


def slide_audio(script: dict, table: dict, tts=_tts) -> list[np.ndarray]:
    """장마다 음성(무음 간격 포함)을 만든다."""
    gap = np.zeros(int(SR * 0.35), dtype=np.float32)
    out = []
    for s in script["slides"]:
        parts = []
        for who, text in _slide_lines(s):
            voice, how = table.get(who, KID)
            parts += [tts(text, voice, how), gap]
        out.append(np.concatenate(parts) if parts else np.zeros(0, dtype=np.float32))
    return out


def build_track(clips: list[np.ndarray], base: list[float], fade: float, out: Path,
                lead: float = 0.45, tail: float = 0.7) -> list[float]:
    """음성 길이에 맞춰 장 길이를 정하고, 장 시작에 맞춰 음성을 깐 wav 를 만든다. 새 장 길이 반환."""
    durations = [max(b, lead + len(c) / SR + tail) for b, c in zip(base, clips)]
    total = sum(durations) - fade * (len(durations) - 1)
    track = np.zeros(int(SR * (total + 1)), dtype=np.float32)
    start = 0.0
    for d, c in zip(durations, clips):
        i = int(SR * (start + lead))
        track[i:i + len(c)] += c[: len(track) - i]
        start += d - fade
    peak = float(np.abs(track).max()) or 1.0
    track = track / max(peak, 1.0) * 0.95
    with wave.open(str(out), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes((track * 32767).astype(np.int16).tobytes())
    return durations


# ---------- 타입캐스트 ----------
TC_API = "https://api.typecast.ai"


def _tc_headers() -> dict:
    return {"X-API-KEY": env("TYPECAST_API_KEY") or ""}


def _tc_model() -> str:
    return env("TYPECAST_MODEL", "ssfm-v30")


def tc_voices() -> list[dict]:
    r = httpx.get(f"{TC_API}/v3/voices", params={"model": _tc_model()}, headers=_tc_headers(), timeout=60)
    if r.status_code >= 400:
        raise RuntimeError(f"타입캐스트 목소리 목록 오류({r.status_code}): {r.text[:200]}")
    data = r.json()
    return data if isinstance(data, list) else data.get("voices") or data.get("items") or []


def _tc_name(v: dict) -> str:
    n = v.get("voice_name")
    return (n.get("kor") or n.get("eng") or "") if isinstance(n, dict) else str(n or "")


def tc_cast(script: dict) -> dict[str, tuple[str, str]]:
    """등장인물 → (타입캐스트 voice_id, 이름). 목록에서 AI가 나이·성별·분위기에 맞게 고른다."""
    speakers = sorted({who for s in script["slides"] for who, _ in _slide_lines(s)})
    voices = tc_voices()
    if not voices:
        raise RuntimeError("타입캐스트 목소리 목록이 비어 있어요")
    by_id = {v["voice_id"]: v for v in voices}
    catalog = "\n".join(
        f"{v['voice_id']} | {_tc_name(v)} | {v.get('gender', '')} | {v.get('age', '')} | {','.join(v.get('use_cases') or [])}"
        for v in voices)[:60000]
    schema = {"type": "object", "properties": {"cast": {"type": "array", "items": {
        "type": "object", "properties": {"speaker": {"type": "string"}, "voice_id": {"type": "string"}},
        "required": ["speaker", "voice_id"], "additionalProperties": False}}},
        "required": ["cast"], "additionalProperties": False}
    from .writer import MODEL, _client
    story = "\n".join(f"[{s['type']}] {s['title']}\n{s.get('body', '')}" for s in script["slides"])
    roster = get_roster()
    by_name = {_tc_name(v): v["voice_id"] for v in voices}
    fixed = "\n".join(f"- {who}: {name} ({by_name[name]})" for who, name in roster.items() if name in by_name and who in speakers)
    r = _client().beta.messages.create(
        model=MODEL, max_tokens=3000,
        messages=[{"role": "user", "content": (
            "아래 한국 육아 썰을 오디오 웹툰으로 만든다. 말한 사람마다 어울리는 타입캐스트 목소리를 목록에서 하나씩 골라라.\n"
            + (f"[채널 고정 배역: 반응이 좋았던 목소리. 이 사람들은 반드시 이 목소리를 그대로 쓴다. "
               f"단, 이번 이야기에서 나이·성별이 확연히 다르면(예: '엄마'가 할머니 나이) 그 사람만 바꾼다]\n{fixed}\n" if fixed else "")
            + "용도(use_cases)가 대화·오디오북·스토리텔링에 맞는 자연스러운 목소리를 고르고, 광고·뉴스·게임 캐릭터 같은 과장된 목소리는 피한다.\n"
            f"말한 사람: {', '.join(speakers)} ('나'는 이야기를 들려주는 사람)\n"
            "이야기 속 관계로 나이·성별을 판단해라(예: 서술자의 '엄마'면 할머니 나이). 아이는 child 목소리를 우선.\n"
            "한국어 이름의 목소리를 우선하고, 사람마다 다른 목소리를 써라. voice_id 는 목록에 있는 것만.\n\n"
            f"[목소리 목록: voice_id | 이름 | 성별 | 나이 | 용도]\n{catalog}\n\n[이야기]\n{story}")}],
        output_config={"effort": "low", "format": {"type": "json_schema", "schema": schema}},
        betas=["server-side-fallback-2026-07-01"], fallbacks="default",
    )
    got = json.loads("".join(b.text for b in r.content if b.type == "text"))["cast"]
    table = {c["speaker"]: (c["voice_id"], _tc_name(by_id[c["voice_id"]])) for c in got
             if c["speaker"] in speakers and c["voice_id"] in by_id}
    missing = [w for w in speakers if w not in table]
    if missing:
        raise RuntimeError(f"목소리를 못 정한 사람: {', '.join(missing)}")
    return table


# 반응이 좋았던 #39 릴스의 배역을 기본 고정 배역으로 쓴다. /voicepin 글번호 로 바꿀 수 있다.
DEFAULT_ROSTER = {"나": "대진", "아들": "시우", "아빠": "상현", "엄마": "혜진"}


def get_roster() -> dict[str, str]:
    from . import db
    try:
        return json.loads(db.kv_get("voice_roster") or "") or DEFAULT_ROSTER
    except Exception:
        return DEFAULT_ROSTER


def pin_roster(cast: dict[str, str]) -> dict[str, str]:
    """이 글의 배역을 채널 고정 배역에 더한다(같은 역할은 덮어씀)."""
    from . import db
    roster = {**get_roster(), **cast}
    db.kv_set("voice_roster", json.dumps(roster, ensure_ascii=False))
    return roster


def _read_wav(data: bytes) -> np.ndarray:
    with wave.open(io.BytesIO(data)) as w:
        rate, ch, width = w.getframerate(), w.getnchannels(), w.getsampwidth()
        raw = w.readframes(w.getnframes())
    x = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768 if width == 2 else \
        (np.frombuffer(raw, dtype=np.uint8).astype(np.float32) - 128) / 128
    if ch > 1:
        x = x.reshape(-1, ch).mean(axis=1)
    if rate != SR and len(x):  # 24kHz 로 맞춘다
        x = np.interp(np.arange(0, len(x) * SR / rate) * rate / SR, np.arange(len(x)), x).astype(np.float32)
    return x


def tc_tts(text: str, voice_id: str, prev: str = "", nxt: str = "") -> np.ndarray:
    body = {"voice_id": voice_id, "text": text, "model": _tc_model(), "language": "kor",
            "prompt": {"emotion_type": "smart", "previous_text": prev[-500:], "next_text": nxt[:500]},
            "output": {"audio_format": "wav", "audio_tempo": float(env("VOICE_TEMPO", "1.05")), "volume": 100}}
    r = httpx.post(f"{TC_API}/v1/text-to-speech", headers=_tc_headers(), json=body, timeout=120)
    if r.status_code >= 400:
        hint = {401: " (API 키 확인)", 402: " (크레딧 부족)", 429: " (호출 한도, 잠시 뒤 다시)"}.get(r.status_code, "")
        raise RuntimeError(f"타입캐스트 음성 오류({r.status_code}){hint}: {r.text[:200]}")
    return _read_wav(r.content)


def make_clips(script: dict) -> tuple[list[np.ndarray], str]:
    """장마다 목소리 클립 + 배역 설명. 설정된 회사(타입캐스트/OpenAI)를 쓴다."""
    if provider() == "typecast":
        table = tc_cast(script)
        flat = [(i, who, text) for i, s in enumerate(script["slides"]) for who, text in _slide_lines(s)]
        gap = np.zeros(int(SR * 0.3), dtype=np.float32)
        per = [[] for _ in script["slides"]]
        for k, (i, who, text) in enumerate(flat):
            prev = " ".join(t for _, _, t in flat[max(0, k - 2):k])
            nxt = " ".join(t for _, _, t in flat[k + 1:k + 3])
            per[i] += [tc_tts(text, table[who][0], prev, nxt), gap]
        clips = [np.concatenate(p) if p else np.zeros(0, dtype=np.float32) for p in per]
        script["voice_cast"] = {who: name for who, (_, name) in table.items()}
        note = "\n".join(f"· {who}: {name}" for who, (_, name) in table.items())
        return clips, f"타입캐스트 {_tc_model()}\n" + note
    table = cast(script)
    note = "\n".join(f"· {who}: {v}" for who, (v, _) in table.items())
    return slide_audio(script, table), "OpenAI\n" + note


def available() -> bool:
    return provider() in ("typecast", "openai")
