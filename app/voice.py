"""릴스 목소리: 서술과 대사를 등장인물마다 다른 목소리로 읽어 준다(OpenAI TTS).

- 등장인물마다 어울리는 목소리와 말투를 AI(Claude)가 이야기를 보고 정한다(이야기마다 엄마가 30대일 수도, 할머니일 수도 있어서).
- 서술(대사가 아닌 줄)은 이야기를 들려주는 '나' 목소리로 읽는다.
- 장마다 음성 길이에 맞춰 영상 장 길이를 늘린다(reels.make_video 의 durations).
설정: VOICE_MODEL(기본 gpt-4o-mini-tts). 채널 extra.voice: true 면 릴스에 기본 적용(기본은 꺼짐).
비용: gpt-4o-mini-tts 는 음성 1분에 약 $0.015(약 20원). 릴스 1편 40초 안팎이면 약 15원.
"""
from __future__ import annotations

import io
import json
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


def _slide_lines(slide: dict) -> list[tuple[str, str]]:
    """(말한 사람, 문장) 목록. 서술은 '나'."""
    if slide["type"] == "cover":
        return [(NARRATOR, slide["title"].replace("*", ""))]
    if slide["type"] == "outro":
        return [(NARRATOR, slide["title"])]
    return [(ln["who"] or NARRATOR, ln["text"]) for ln in _story_lines(slide.get("body", ""))]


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


def available() -> bool:
    return bool(env("OPENAI_API_KEY"))
