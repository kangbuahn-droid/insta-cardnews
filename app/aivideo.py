"""AI 애니메이션(시험용): 그림 한 장을 AI 영상 모델로 실제로 움직이게 만든다.

구글 Gemini API 의 Gemini Omni Flash(image → video). 서버 .env 의 GEMINI_API_KEY 가 필요하다(결제 등록된 키).
모델은 AI_VIDEO_MODEL(기본 gemini-omni-1.1-flash). 컷마다 몇 초짜리 영상이 나오고, 여러 컷은 ffmpeg 로 이어 붙인다.
"""
from __future__ import annotations

import base64
import subprocess
import time
from pathlib import Path

import httpx

from .config import env

BASE = "https://generativelanguage.googleapis.com/v1beta"


def available() -> bool:
    return bool(env("GEMINI_API_KEY"))


def _model() -> str:
    return env("AI_VIDEO_MODEL", "gemini-omni-1.1-flash")


def _find_video(obj) -> dict | None:
    """응답 어디에 있든 type=video 인 조각을 찾는다."""
    if isinstance(obj, dict):
        if obj.get("type") == "video" and (obj.get("data") or obj.get("uri")):
            return obj
        for v in obj.values():
            found = _find_video(v)
            if found:
                return found
    elif isinstance(obj, list):
        for v in obj:
            found = _find_video(v)
            if found:
                return found
    return None


def animate(image: Path, prompt: str, out: Path, aspect: str = "9:16", wait: int = 600) -> Path:
    key = env("GEMINI_API_KEY")
    if not key:
        raise RuntimeError("서버 .env 에 GEMINI_API_KEY 가 없어요")
    mime = "image/png" if image.suffix.lower() == ".png" else "image/jpeg"
    body = {
        "model": _model(),
        "input": [
            {"type": "image", "data": base64.b64encode(image.read_bytes()).decode(), "mime_type": mime},
            {"type": "text", "text": prompt},
        ],
        "response_format": {"type": "video", "aspect_ratio": aspect, "resolution": "720p"},
    }
    with httpx.Client(timeout=wait) as c:
        r = c.post(f"{BASE}/interactions", params={"key": key}, json=body)
        if r.status_code >= 400:
            hint = {400: " (요청 형식·그림 문제)", 403: " (키 권한·결제 등록 확인)", 429: " (호출 한도·크레딧)"}.get(r.status_code, "")
            raise RuntimeError(f"AI 영상 오류({r.status_code}){hint}: {r.text[:300]}")
        data = r.json()
        deadline = time.time() + wait
        # 바로 영상이 안 오고 작업 번호만 오면, 끝날 때까지 기다린다
        while not _find_video(data) and data.get("id") and time.time() < deadline:
            if str(data.get("status", "")).lower() in ("failed", "cancelled", "error"):
                raise RuntimeError(f"AI 영상 실패: {str(data)[:300]}")
            time.sleep(10)
            data = c.get(f"{BASE}/interactions/{data['id']}", params={"key": key}).json()
        video = _find_video(data)
        if not video:
            raise RuntimeError(f"AI 영상이 오지 않았어요: {str(data)[:300]}")
        if video.get("data"):
            out.write_bytes(base64.b64decode(video["data"]))
        else:
            r = c.get(video["uri"], params={"key": key, "alt": "media"}, follow_redirects=True)
            r.raise_for_status()
            out.write_bytes(r.content)
    return out


def join(clips: list[Path], out: Path, w: int = 1280, h: int = 720) -> Path:
    """여러 컷을 이어 붙인다(크기가 달라도 w×h 로 맞춤)."""
    cmd = ["ffmpeg", "-y", "-loglevel", "error"]
    for c in clips:
        cmd += ["-i", str(c)]
    parts = [f"[{i}:v]scale={w}:{h}:force_original_aspect_ratio=decrease,pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,"
             f"setsar=1,fps=30,format=yuv420p[v{i}]" for i in range(len(clips))]
    parts.append("".join(f"[v{i}]" for i in range(len(clips))) + f"concat=n={len(clips)}:v=1:a=0[v]")
    cmd += ["-filter_complex", ";".join(parts), "-map", "[v]", "-c:v", "libx264", "-preset", "veryfast",
            "-crf", "20", "-movflags", "+faststart", str(out)]
    subprocess.run(cmd, check=True)
    return out
