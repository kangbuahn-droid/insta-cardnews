"""릴스 배경음악을 프로그램이 직접 작곡·합성한다(저작권 걱정 없는 자체 제작 음원).

music/<분위기>/ 폴더에 곡이 없을 때 쓰인다. 같은 분위기라도 매번 코드 진행·템포·악기 배치가 조금씩 달라진다.
- upbeat : 밝은 팝 (메이저, 플럭 아르페지오 + 킥·스네어·하이햇)
- calm   : 로파이 (메이저7 코드, 부드러운 일렉피아노 + 느린 비트)
- serious: 시네마틱 (마이너, 패드 + 낮은 펄스, 드럼 거의 없음)
- tense  : 긴장감 (마이너, 8분음 베이스 펄스 + 하이햇)
"""
from __future__ import annotations

import random
import wave
from pathlib import Path

import numpy as np

SR = 44100
NOTE = {"C": 0, "C#": 1, "D": 2, "D#": 3, "E": 4, "F": 5, "F#": 6, "G": 7, "G#": 8, "A": 9, "A#": 10, "B": 11}

# 코드: (근음, 구성음 반음 간격)
MAJ, MIN, MAJ7, MIN7, DOM7, SUS2 = (0, 4, 7), (0, 3, 7), (0, 4, 7, 11), (0, 3, 7, 10), (0, 4, 7, 10), (0, 2, 7)

STYLES = {
    "upbeat": {"bpm": (108, 122), "keys": ["C", "D", "F", "G"], "progs": [
        [(0, MAJ), (7, MAJ), (9, MIN), (5, MAJ)], [(0, MAJ), (5, MAJ), (9, MIN), (7, MAJ)],
        [(5, MAJ), (7, MAJ), (4, MIN), (9, MIN)]]},
    "calm": {"bpm": (76, 88), "keys": ["F", "D", "E", "A#"], "progs": [
        [(0, MAJ7), (9, MIN7), (5, MAJ7), (7, DOM7)], [(5, MAJ7), (4, MIN7), (2, MIN7), (0, MAJ7)],
        [(0, MAJ7), (2, MIN7), (4, MIN7), (5, MAJ7)]]},
    "serious": {"bpm": (68, 80), "keys": ["A", "D", "E", "C"], "progs": [
        [(0, MIN), (8, MAJ), (3, MAJ), (10, MAJ)], [(0, MIN), (5, MIN), (8, MAJ), (7, MAJ)],
        [(0, MIN), (10, MAJ), (8, MAJ), (10, SUS2)]]},
    "tense": {"bpm": (92, 104), "keys": ["D", "E", "C", "F"], "progs": [
        [(0, MIN), (0, MIN), (8, MAJ), (7, MAJ)], [(0, MIN), (1, MAJ), (0, MIN), (10, MAJ)],
        [(0, MIN), (3, MAJ), (8, MAJ), (7, MAJ)]]},
}


def _freq(midi: float) -> float:
    return 440.0 * 2 ** ((midi - 69) / 12)


def _env(n: int, attack: float, release: float, decay: float | None = None) -> np.ndarray:
    t = np.arange(n) / SR
    e = np.minimum(1.0, t / max(attack, 1e-4))
    if decay:
        e *= np.exp(-t / decay)
    rel = int(release * SR)
    if 0 < rel < n:
        e[-rel:] *= np.linspace(1, 0, rel)
    return e


def _lowpass(x: np.ndarray, cutoff: float) -> np.ndarray:
    """FFT 로 부드럽게 고음을 깎는다."""
    spec = np.fft.rfft(x)
    f = np.fft.rfftfreq(len(x), 1 / SR)
    spec *= 1 / np.sqrt(1 + (f / cutoff) ** 4)
    return np.fft.irfft(spec, len(x))


def _tone(freq: float, n: int, harmonics: list[float], detune: float = 0.0) -> np.ndarray:
    t = np.arange(n) / SR
    out = np.zeros(n)
    for k, amp in enumerate(harmonics, start=1):
        out += amp * np.sin(2 * np.pi * freq * k * t + k)
        if detune:
            out += amp * 0.7 * np.sin(2 * np.pi * freq * k * (1 + detune) * t)
    return out


def _add(buf: np.ndarray, start: int, sig: np.ndarray, gain: float) -> None:
    end = min(len(buf), start + len(sig))
    if start < end:
        buf[start:end] += sig[: end - start] * gain


def _kick(rng) -> np.ndarray:
    n = int(0.35 * SR)
    t = np.arange(n) / SR
    f = 45 + 90 * np.exp(-t * 28)
    return np.sin(2 * np.pi * np.cumsum(f) / SR) * np.exp(-t * 9)


def _snare(rng) -> np.ndarray:
    n = int(0.22 * SR)
    t = np.arange(n) / SR
    noise = rng.standard_normal(n)
    noise = noise - _lowpass(noise, 1500)  # 고음 위주
    return (0.7 * noise + 0.5 * np.sin(2 * np.pi * 190 * t)) * np.exp(-t * 20)


def _hat(rng, length: float = 0.05) -> np.ndarray:
    n = int(length * SR)
    noise = rng.standard_normal(n)
    noise = noise - _lowpass(noise, 7000)
    return noise * np.exp(-np.arange(n) / SR * 60)


def _reverb(x: np.ndarray, rng, seconds: float = 1.6, mix: float = 0.25) -> np.ndarray:
    n = int(seconds * SR)
    ir = rng.standard_normal(n) * np.exp(-np.arange(n) / SR * (5 / seconds))
    ir = _lowpass(ir, 5000)
    size = 1 << int(np.ceil(np.log2(len(x) + n)))
    wet = np.fft.irfft(np.fft.rfft(x, size) * np.fft.rfft(ir, size), size)[: len(x)]
    wet *= np.max(np.abs(x)) / (np.max(np.abs(wet)) + 1e-9)
    return x * (1 - mix) + wet * mix


def _piano(freq: float, n: int, rng) -> np.ndarray:
    """부드러운 피아노 느낌: 배음마다 빨리 사라지는 감쇠 + 망치 소리 살짝."""
    t = np.arange(n) / SR
    out = np.zeros(n)
    for k, amp in enumerate([1, 0.45, 0.22, 0.12, 0.06], start=1):
        f = freq * k * (1 + 0.0004 * k * k)  # 피아노 특유의 살짝 어긋난 배음
        out += amp * np.sin(2 * np.pi * f * t) * np.exp(-t * (1.1 + 0.9 * k))
    hammer = rng.standard_normal(min(n, int(0.01 * SR))) * 0.04
    out[: len(hammer)] += hammer
    att = min(n, int(0.004 * SR))
    out[:att] *= np.linspace(0, 1, att)
    return out


def _strings(freq: float, n: int, swell: float) -> np.ndarray:
    """현악 패드: 여러 줄을 살짝 어긋나게 겹치고 천천히 차오르게."""
    t = np.arange(n) / SR
    out = np.zeros(n)
    for det in (-0.006, -0.002, 0.003, 0.007):
        vib = 1 + 0.003 * np.sin(2 * np.pi * 5.2 * t + det * 900)
        ph = 2 * np.pi * np.cumsum(freq * (1 + det) * vib) / SR
        out += np.sin(ph) + 0.35 * np.sin(2 * ph) + 0.15 * np.sin(3 * ph)
    env = np.minimum(1, t / swell)
    rel = min(n, int(1.2 * SR))
    env[-rel:] *= np.linspace(1, 0, rel)
    return out * env / 4


EMO_PROGS = [  # 사랑스럽고 포근한 장조 진행 (근음 반음, 화음)
    [(0, MAJ7), (5, MAJ7), (0, MAJ7), (5, MAJ7)],     # Imaj7 - IVmaj7 반복: 포근함
    [(0, MAJ), (4, MIN), (5, MAJ), (0, MAJ)],         # I - iii - IV - I
    [(5, MAJ7), (0, MAJ), (7, SUS2), (0, MAJ)],       # IV - I - Vsus - I
    [(0, MAJ), (7, MAJ), (5, MAJ7), (0, MAJ)],        # I - V - IV - I
]


def _soft_piano(freq: float, n: int) -> np.ndarray:
    """잔잔한 피아노: 부드럽게 시작해서 길게 울리고, 고음 배음은 적게."""
    t = np.arange(n) / SR
    out = np.zeros(n)
    for k, amp in enumerate([1, 0.3, 0.1, 0.04], start=1):
        out += amp * np.sin(2 * np.pi * freq * k * (1 + 0.0003 * k * k) * t) * np.exp(-t * (0.35 + 0.35 * k))
    att = min(n, int(0.045 * SR))
    out[:att] *= np.linspace(0, 1, att) ** 2
    rel = min(n, int(0.8 * SR))
    out[-rel:] *= np.linspace(1, 0, rel)
    return out


def compose_emotional(seconds: float = 40, seed: int | None = None) -> np.ndarray:
    """잔잔하고 포근한 사랑 테마(장조): 느린 피아노(4분음 이하로 천천히) + 처음부터 깔리는 현악 패드 + 길게 끄는 멜로디."""
    rng = np.random.default_rng(seed)
    pick = random.Random(seed)
    bpm = pick.randint(54, 62)
    root = 48 + NOTE[pick.choice(["C", "D", "E", "F", "G"])]
    prog = pick.choice(EMO_PROGS)
    beat = 60 / bpm
    bar = 4 * beat
    n = int(seconds * SR)
    L, R = np.zeros(n), np.zeros(n)
    bars = int(seconds / bar) + 1
    scale = [0, 2, 4, 5, 7, 9, 11]
    mel_prev = root + 24 + 4

    for b in range(bars):
        start = int(b * bar * SR)
        deg, chord = prog[b % len(prog)]
        notes = [root + deg + iv for iv in chord]
        span = int(bar * SR)
        # 피아노: 마디 첫 박에 낮은 근음, 그 뒤 화음을 4분음표로 천천히 하나씩(튀지 않게 작고 부드럽게)
        _add(L, start, _soft_piano(_freq(notes[0] - 12), span + int(1.5 * SR)), 0.16)
        _add(R, start, _soft_piano(_freq(notes[0] - 12), span + int(1.5 * SR)), 0.16)
        for i, m in enumerate([notes[1], notes[2], notes[0] + 12]):
            sig = _soft_piano(_freq(m), int(bar * SR))
            t0 = start + int((i + 1) * beat * SR)
            _add(L, t0, sig, 0.085 if i != 1 else 0.075)
            _add(R, t0 + int(0.01 * SR), sig, 0.085 if i != 1 else 0.075)
        # 현악 패드: 처음부터 아주 작게 깔리고 천천히 커짐
        grow = min(1.0, 0.35 + b / 6)
        for i, m in enumerate(notes):
            sig = _strings(_freq(m + 12), span + int(1.2 * SR), swell=bar * 0.8)
            pan = 0.3 + 0.4 * i / max(1, len(notes) - 1)
            _add(L, start, sig, 0.065 * grow * (1 - pan) * 2)
            _add(R, start, sig, 0.065 * grow * pan * 2)
        cello = _strings(_freq(notes[0] - 12), span + int(1.2 * SR), swell=bar * 0.7)
        _add(L, start, cello, 0.08 * grow); _add(R, start, cello, 0.08 * grow)
        # 멜로디: 4마디째부터, 마디마다 온음표 하나(가끔 2분음표 둘)로 길게
        if b >= 3:
            parts = [(0, bar)] if pick.random() < 0.6 else [(0, bar / 2), (bar / 2, bar / 2)]
            for off, dur in parts:
                target = notes[pick.randrange(len(notes))] + 24
                cands = [root + 24 + o + 12 * k for k in (0, 1) for o in scale]
                cands = [c for c in cands if abs(c - mel_prev) <= 4] or cands
                m = min(cands, key=lambda c: abs(c - target) + 0.5 * abs(c - mel_prev))
                mel_prev = m
                ln = int((dur + 1.2) * SR)
                sig = _soft_piano(_freq(m), ln) + 0.35 * _strings(_freq(m), ln, swell=0.6)
                _add(L, start + int(off * SR), sig, 0.11); _add(R, start + int(off * SR), sig, 0.11)

    mix = np.stack([L, R], axis=1)
    mix[:, 0] = _lowpass(mix[:, 0], 4500)
    mix[:, 1] = _lowpass(mix[:, 1], 4500)
    mix[:, 0] = _reverb(mix[:, 0], rng, seconds=3.8, mix=0.45)
    mix[:, 1] = _reverb(mix[:, 1], rng, seconds=3.8, mix=0.45)
    fade_in, fade_out = int(2.0 * SR), int(3.5 * SR)
    mix[:fade_in] *= np.linspace(0, 1, fade_in)[:, None]
    mix[-fade_out:] *= np.linspace(1, 0, fade_out)[:, None]
    peak = np.max(np.abs(mix)) + 1e-9
    return np.tanh(mix / peak * 1.05) / np.tanh(1.05) * 0.8


def compose(mood: str, seconds: float = 40, seed: int | None = None) -> np.ndarray:
    """스테레오 float 배열(n, 2)을 돌려준다."""
    if mood == "emotional":
        return compose_emotional(seconds, seed)
    rng = np.random.default_rng(seed)
    pick = random.Random(seed)
    style = STYLES.get(mood, STYLES["calm"])
    bpm = pick.randint(*style["bpm"])
    root = 48 + NOTE[pick.choice(style["keys"])]  # C3 부근
    prog = pick.choice(style["progs"])
    beat = 60 / bpm
    bar = 4 * beat
    n = int(seconds * SR)
    L, R = np.zeros(n), np.zeros(n)
    bars = int(seconds / bar) + 1

    for b in range(bars):
        start = int(b * bar * SR)
        deg, chord = prog[b % len(prog)]
        notes = [root + deg + iv for iv in chord]
        span = int(bar * SR)
        intro = b < 2  # 처음 두 마디는 드럼 없이 조용히 시작

        # 패드 / 코드
        if mood in ("serious", "tense", "calm"):
            for i, m in enumerate(notes):
                sig = _tone(_freq(m + 12), span + int(0.5 * SR), [1, 0.35, 0.15, 0.06], detune=0.004)
                sig *= _env(len(sig), 0.4 if mood != "calm" else 0.02, 0.6, decay=None if mood != "calm" else 1.6)
                pan = 0.35 + 0.3 * (i / max(1, len(notes) - 1))
                g = 0.10 if mood != "calm" else 0.13
                _add(L, start, sig, g * (1 - pan) * 2)
                _add(R, start, sig, g * pan * 2)
            if mood == "calm":  # 일렉피아노 느낌으로 반 마디마다 다시 치기
                for m in notes:
                    sig = _tone(_freq(m + 12), int(bar / 2 * SR), [1, 0.4, 0.1]) * _env(int(bar / 2 * SR), 0.01, 0.2, decay=0.9)
                    _add(L, start + int(bar / 2 * SR) + int(0.012 * SR), sig, 0.08)
                    _add(R, start + int(bar / 2 * SR), sig, 0.08)
        else:  # upbeat: 부드러운 패드 + 플럭 아르페지오
            for m in notes:
                sig = _tone(_freq(m + 12), span, [1, 0.3, 0.1], detune=0.003) * _env(span, 0.15, 0.3)
                _add(L, start, sig, 0.06)
                _add(R, start, sig, 0.06)
            pattern = [0, 1, 2, 1, 2, 0, 1, 2]
            for s in range(8):
                m = notes[pattern[s] % len(notes)] + 24
                ln = int(beat / 2 * SR)
                sig = _tone(_freq(m), ln * 2, [1, 0.5, 0.25, 0.1]) * _env(ln * 2, 0.003, 0.1, decay=0.18)
                pan = 0.3 if s % 2 else 0.7
                _add(L, start + s * ln, sig, 0.11 * (1 - pan) * 2)
                _add(R, start + s * ln, sig, 0.11 * pan * 2)

        # 베이스
        bass_root = root - 12 + deg
        if mood == "tense":
            hits = [(i * beat / 2, beat / 2 * 0.9) for i in range(8)]
        elif mood == "serious":
            hits = [(0, bar * 0.95)]
        elif mood == "calm":
            hits = [(0, beat * 1.5), (beat * 2.5, beat * 1.4)]
        else:
            hits = [(0, beat * 0.9), (beat * 1.5, beat * 0.4), (beat * 2, beat * 0.9), (beat * 3, beat * 0.9)]
        for t0, d in hits:
            ln = int(d * SR)
            sig = _tone(_freq(bass_root), ln, [1, 0.25, 0.08]) * _env(ln, 0.01, 0.05)
            _add(L, start + int(t0 * SR), sig, 0.22)
            _add(R, start + int(t0 * SR), sig, 0.22)

        # 드럼
        if intro and mood != "tense":
            continue
        k, s_, h = _kick(rng), _snare(rng), _hat(rng)
        if mood == "upbeat":
            for i in range(4):
                _add(L, start + int(i * beat * SR), k, 0.45); _add(R, start + int(i * beat * SR), k, 0.45)
            for i in (1, 3):
                _add(L, start + int(i * beat * SR), s_, 0.18); _add(R, start + int(i * beat * SR), s_, 0.18)
            for i in range(8):
                _add(R, start + int(i * beat / 2 * SR), h, 0.06 if i % 2 else 0.035)
        elif mood == "calm":
            swing = beat / 2 * 1.16
            for t0 in (0, beat * 2.5):
                _add(L, start + int(t0 * SR), k, 0.32); _add(R, start + int(t0 * SR), k, 0.32)
            for i in (1, 3):
                _add(L, start + int(i * beat * SR), s_, 0.10); _add(R, start + int(i * beat * SR), s_, 0.10)
            for i in range(4):
                _add(L, start + int((i * beat + swing) * SR), h, 0.03)
                _add(L, start + int(i * beat * SR), h, 0.04)
        elif mood == "tense":
            if not intro:
                for i in (0, 2):
                    _add(L, start + int(i * beat * SR), k, 0.38); _add(R, start + int(i * beat * SR), k, 0.38)
            for i in range(16):
                _add(R if i % 2 else L, start + int(i * beat / 4 * SR), _hat(rng, 0.03), 0.04)
        else:  # serious: 마디 첫 박에 낮은 북만
            _add(L, start, k, 0.3); _add(R, start, k, 0.3)

    mix = np.stack([L, R], axis=1)
    mix[:, 0] = _reverb(mix[:, 0], rng)
    mix[:, 1] = _reverb(mix[:, 1], rng)
    fade = int(1.5 * SR)
    mix[:fade] *= np.linspace(0, 1, fade)[:, None]
    mix[-fade:] *= np.linspace(1, 0, fade)[:, None]
    peak = np.max(np.abs(mix)) + 1e-9
    mix = np.tanh(mix / peak * 1.2) / np.tanh(1.2) * 0.85  # 부드러운 리미터
    return mix


def generate(mood: str, out: Path, seconds: float = 40, seed: int | None = None) -> Path:
    data = compose(mood, seconds, seed)
    pcm = (np.clip(data, -1, 1) * 32767).astype("<i2")
    out.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(out), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(pcm.tobytes())
    return out
