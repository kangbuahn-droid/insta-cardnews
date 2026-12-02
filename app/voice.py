"""릴스 목소리(타입캐스트): 대사를 등장인물마다 다른 목소리로 읽어 준다.

지금은 꺼져 있다(채널 yaml 의 extra.voice: false). 켜려면 extra.voice: true 와 .env 의 TYPECAST_API_KEY.
텔레그램 /voice 글번호 로 게시물과 상관없이 샘플만 받아볼 수도 있다.

- TYPECAST_API_KEY, 모델 TYPECAST_MODEL(기본 ssfm-v30). 타입캐스트 목소리 목록에서 AI가 배역을 고른다.
  감정은 앞뒤 문장을 보고 자동으로 넣는다(SmartPrompt).
- VOICE_LINES = all(기본: 서술까지 전부) | dialogue(표지 제목 + 대사만, 30초대)
- 서술(대사가 아닌 줄)은 이야기를 들려주는 '나' 목소리로 읽는다.
- 고정 배역: 반응이 좋았던 목소리를 역할별로 고정해 둔다(/voicepin 글번호 로 바꿈).
- 장마다 음성 길이에 맞춰 영상 장 길이를 늘린다(build_track → reels.make_video).
"""
from __future__ import annotations

import io
import json
import re
import wave
from pathlib import Path

import httpx
import numpy as np

from . import llm
from .config import env
from .renderer import _story_lines

SR = 24000  # 음성 샘플레이트(타입캐스트 wav 를 이 값으로 맞춘다)
NARRATOR = "나"


def available() -> bool:
    return bool(env("TYPECAST_API_KEY"))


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
    story = "\n".join(f"[{s['type']}] {s['title']}\n{s.get('body', '')}" for s in script["slides"])
    roster = get_roster()
    by_name = {_tc_name(v): v["voice_id"] for v in voices}
    fixed = "\n".join(f"- {who}: {name} ({by_name[name]})" for who, name in roster.items() if name in by_name and who in speakers)
    prompt = ("아래 한국 육아 썰을 오디오 웹툰으로 만든다. 말한 사람마다 어울리는 타입캐스트 목소리를 목록에서 하나씩 골라라.\n"
        + (f"[채널 고정 배역: 반응이 좋았던 목소리. 이 사람들은 반드시 이 목소리를 그대로 쓴다. "
           f"단, 이번 이야기에서 나이·성별이 확연히 다르면(예: '엄마'가 할머니 나이) 그 사람만 바꾼다]\n{fixed}\n" if fixed else "")
        + "용도(use_cases)가 대화·오디오북·스토리텔링에 맞는 자연스러운 목소리를 고르고, 광고·뉴스·게임 캐릭터 같은 과장된 목소리는 피한다.\n"
        f"말한 사람: {', '.join(speakers)} ('나'는 이야기를 들려주는 사람)\n"
        "이야기 속 관계로 나이·성별을 판단해라(예: 서술자의 '엄마'면 할머니 나이). 아이는 child 목소리를 우선.\n"
        "한국어 이름의 목소리를 우선하고, 사람마다 다른 목소리를 써라. voice_id 는 목록에 있는 것만.\n\n"
        f"[목소리 목록: voice_id | 이름 | 성별 | 나이 | 용도]\n{catalog}\n\n[이야기]\n{story}")
    got = llm.ask_json(prompt, schema, max_tokens=3000)["cast"]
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


def tc_tts(text: str, voice_id: str, prev: str = "", nxt: str = "", tempo: float | None = None) -> np.ndarray:
    body = {"voice_id": voice_id, "text": text, "model": _tc_model(), "language": "kor",
            "prompt": {"emotion_type": "smart", "previous_text": prev[-500:], "next_text": nxt[:500]},
            "output": {"audio_format": "wav", "audio_tempo": tempo or float(env("VOICE_TEMPO", "1.05")), "volume": 100}}
    r = httpx.post(f"{TC_API}/v1/text-to-speech", headers=_tc_headers(), json=body, timeout=120)
    if r.status_code >= 400:
        hint = {401: " (API 키 확인)", 402: " (크레딧 부족)", 429: " (호출 한도, 잠시 뒤 다시)"}.get(r.status_code, "")
        raise RuntimeError(f"타입캐스트 음성 오류({r.status_code}){hint}: {r.text[:200]}")
    return _read_wav(r.content)


def make_clips(script: dict) -> tuple[list[np.ndarray], str]:
    """장마다 목소리 클립 + 배역 설명. 배역은 script["voice_cast"] 에도 기록한다(/voicepin 용)."""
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
