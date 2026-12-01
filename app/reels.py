"""카드 이미지 + 분위기에 맞는 배경음악 → 릴스용 세로 영상(1080×1920 MP4).

음악은 music/<분위기>/ 폴더의 mp3·m4a·wav 중 하나를 무작위로 고른다.
분위기: upbeat(밝음) · calm(차분) · serious(진지) · tense(긴장)
해당 분위기 폴더가 비어 있으면 프로그램이 분위기에 맞는 곡을 직접 작곡해서 깐다(music_gen).
MUSIC_SOURCE=folder 로 두면 예전처럼 music/ 아래 아무 곡이나 쓴다. MUSIC_SOURCE=none 이면 무음.
저작권 문제가 없는 곡(YouTube 오디오 보관함, Pixabay Music 등)만 넣을 것.
"""
from __future__ import annotations

import random
import subprocess
from pathlib import Path

from . import music_gen
from .config import ROOT, Channel, env

MUSIC_DIR = ROOT / "music"
MOODS = ["upbeat", "calm", "serious", "tense"]
AUDIO_EXT = {".mp3", ".m4a", ".wav", ".aac", ".ogg"}

W, H, FPS = 1080, 1920, 30
COVER_SEC, SLIDE_SEC, FADE = 3.5, 3.0, 0.4


def pick_music(mood: str, work_dir: Path | None = None, seconds: float = 40) -> Path | None:
    def tracks(folder: Path) -> list[Path]:
        return [p for p in folder.rglob("*") if p.suffix.lower() in AUDIO_EXT] if folder.exists() else []

    source = (env("MUSIC_SOURCE") or "auto").lower()
    if source == "none":
        return None
    if own := tracks(MUSIC_DIR / mood):
        return random.choice(own)
    if source == "folder" or work_dir is None:
        return random.choice(tracks(MUSIC_DIR) or [None])
    # 분위기에 맞는 곡을 새로 작곡(게시물마다 다른 곡)
    return music_gen.generate(mood, work_dir / f"music-{mood}.wav", seconds=seconds, seed=random.randrange(1 << 30))


def make_video(channel: Channel, images: list[Path], mood: str, out: Path, bg: str | None = None,
               voice_clips: list | None = None) -> tuple[Path, Path | None]:
    """(영상 경로, 사용한 음악 경로) 반환. voice_clips(장마다 목소리)가 있으면 목소리 길이에 맞춰 장 길이를 늘리고 음악은 낮게 깐다."""
    bg = bg or channel.extra.get("reels_bg", "0x0E1426")
    # 채널별 장당 시간(글이 많은 썰 채널은 길게), 분위기→음악 스타일 바꾸기
    cover_sec = float(channel.extra.get("cover_sec", COVER_SEC))
    slide_sec = float(channel.extra.get("slide_sec", SLIDE_SEC))
    durations = [cover_sec] + [slide_sec] * (len(images) - 1)
    voice_wav = None
    if voice_clips:
        from . import voice
        voice_wav = out.parent / "voice.wav"
        durations = voice.build_track(voice_clips, durations, FADE, voice_wav)
    mood = (channel.extra.get("music_moods") or {}).get(mood, mood)
    total = sum(durations) - FADE * (len(images) - 1)
    music = pick_music(mood, out.parent, seconds=total + 2)

    cmd = ["ffmpeg", "-y", "-loglevel", "error"]
    for img, d in zip(images, durations):
        if channel.extra.get("zoom", True):
            cmd += ["-i", str(img)]  # 확대 효과는 그림 한 장에서 프레임을 만들어 낸다(가볍고 빠름)
        else:
            cmd += ["-loop", "1", "-t", f"{d}", "-framerate", str(FPS), "-i", str(img)]
    if music:
        cmd += ["-stream_loop", "-1", "-i", str(music)]
    if voice_wav:
        cmd += ["-i", str(voice_wav)]

    # 카드를 9:16 화면에 맞추고(이미 1080×1920 이면 그대로), 천천히 확대(표지는 조금 더 크게)
    zoom = channel.extra.get("zoom", True)
    parts = []
    for i, d in enumerate(durations):
        f = f"[{i}:v]scale={W}:-2,pad={W}:{H}:0:(oh-ih)/2:color={bg},setsar=1"
        if zoom:
            end = 1.10 if i == 0 else 1.04
            frames = max(1, int(d * FPS))
            # 흔들림 없이 확대하려고 1.5배로 키운 뒤 확대·축소
            f += (f",scale={W * 3 // 2}:{H * 3 // 2},zoompan=z='1+{end - 1:.3f}*on/{frames}':"
                  f"x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={frames}:s={W}x{H}:fps={FPS}")
        parts.append(f + f",format=yuv420p[v{i}]")
    last, offset = "v0", 0.0
    for i in range(1, len(images)):
        offset += durations[i - 1] - FADE
        parts.append(f"[{last}][v{i}]xfade=transition=slideleft:duration={FADE}:offset={offset:.2f}[x{i}]")
        last = f"x{i}"
    a = len(images)
    if music:
        vol = 0.22 if voice_wav else 0.8  # 목소리가 있으면 음악은 낮게
        parts.append(f"[{a}:a]atrim=0:{total:.2f},afade=t=in:d=1,afade=t=out:st={total - 1.5:.2f}:d=1.5,volume={vol}"
                     + ("[mus]" if voice_wav else "[aout]"))
    if voice_wav:
        v = a + 1 if music else a
        parts.append(f"[{v}:a]atrim=0:{total:.2f},aresample=48000,volume=1.0" + ("[vox]" if music else "[aout]"))
        if music:
            parts.append("[mus]aresample=48000[mus2];[mus2][vox]amix=inputs=2:duration=first:normalize=0[aout]")
    cmd += ["-filter_complex", ";".join(parts), "-map", f"[{last}]"]
    if music or voice_wav:
        cmd += ["-map", "[aout]", "-c:a", "aac", "-b:a", "128k", "-ar", "48000"]
    cmd += ["-c:v", "libx264", "-preset", "veryfast", "-crf", "21", "-r", str(FPS),
            "-pix_fmt", "yuv420p", "-movflags", "+faststart", "-t", f"{total:.2f}", str(out)]
    subprocess.run(cmd, check=True)
    return out, music


# ---------- 움직이는 그림 영상(글자 없이 AI 그림만) ----------

ANIM_W, ANIM_H = 1080, 1350  # 인스타 피드·릴스 모두 잘 보이는 4:5


def make_animation(images: list[Path], mood: str, out: Path, channel: Channel | None = None,
                   sec: float = 3.5, fade: float = 0.8) -> Path:
    """그림 원본들을 천천히 확대·이동시키며 부드럽게 넘기는 짧은 영상. 가로 그림은 흐린 배경 위에 얹는다."""
    images = [p for p in images if p.exists()]
    if not images:
        raise RuntimeError("영상으로 만들 그림이 없어요")
    n = len(images)
    total = sec * n - fade * (n - 1)
    mood = ((channel.extra.get("music_moods") if channel else None) or {}).get(mood, mood)
    music = pick_music(mood, out.parent, seconds=total + 2)
    frames = int(sec * FPS)
    cmd = ["ffmpeg", "-y", "-loglevel", "error"]
    for img in images:
        cmd += ["-i", str(img)]
    if music:
        cmd += ["-stream_loop", "-1", "-i", str(music)]
    W2, H2 = ANIM_W * 3 // 2, ANIM_H * 3 // 2
    # 장마다 움직임을 바꾼다: 가운데로 확대 / 왼→오 이동 / 축소 / 오→왼 이동
    moves = [
        ("1+0.12*on/{f}", "iw/2-(iw/zoom/2)", "ih/2-(ih/zoom/2)"),
        ("1.10", "(iw-iw/zoom)*on/{f}", "ih/2-(ih/zoom/2)"),
        ("1.12-0.12*on/{f}", "iw/2-(iw/zoom/2)", "ih/2-(ih/zoom/2)"),
        ("1.10", "(iw-iw/zoom)*(1-on/{f})", "ih/2-(ih/zoom/2)"),
    ]
    parts = []
    for i in range(n):
        z, x, y = (m.format(f=frames) for m in moves[i % len(moves)])
        parts.append(
            f"[{i}:v]split[a{i}][b{i}];"
            f"[a{i}]scale={W2}:{H2}:force_original_aspect_ratio=increase,crop={W2}:{H2},boxblur=40:2,eq=brightness=-0.06[bg{i}];"
            f"[b{i}]scale={W2}:{H2}:force_original_aspect_ratio=decrease[fg{i}];"
            f"[bg{i}][fg{i}]overlay=(W-w)/2:(H-h)/2,setsar=1,"
            f"zoompan=z='{z}':x='{x}':y='{y}':d={frames}:s={ANIM_W}x{ANIM_H}:fps={FPS},format=yuv420p[v{i}]")
    last, offset = "v0", 0.0
    for i in range(1, n):
        offset += sec - fade
        parts.append(f"[{last}][v{i}]xfade=transition=fade:duration={fade}:offset={offset:.2f}[x{i}]")
        last = f"x{i}"
    if music:
        parts.append(f"[{n}:a]atrim=0:{total:.2f},afade=t=in:d=1,afade=t=out:st={total - 1.5:.2f}:d=1.5,volume=0.8[aout]")
    cmd += ["-filter_complex", ";".join(parts), "-map", f"[{last}]"]
    if music:
        cmd += ["-map", "[aout]", "-c:a", "aac", "-b:a", "128k", "-ar", "48000"]
    cmd += ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-r", str(FPS),
            "-pix_fmt", "yuv420p", "-movflags", "+faststart", "-t", f"{total:.2f}", str(out)]
    subprocess.run(cmd, check=True)
    return out
