"""영상 링크(더우인·샤오홍슈 등) → mp4 내려받기.

1) yt-dlp 로 시도(샤오홍슈·틱톡·유튜브 등 대부분)
2) 더우인은 yt-dlp 가 쿠키를 요구하는 경우가 많아, 공유 페이지(iesdouyin.com/share/video/…)에서
   영상 주소를 직접 찾아 내려받는다(워터마크 없는 주소 우선).
서버가 해외(시드니)라 막힐 수 있다 → LinkError 에 쉬운 안내 문구를 담는다.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import httpx

URL = re.compile(r"https?://[^\s<>\"'，。！？]+")
SITES = ("douyin.com", "iesdouyin.com", "xiaohongshu.com", "xhslink.com", "tiktok.com", "youtube.com",
         "youtu.be", "instagram.com", "bilibili.com", "b23.tv", "kuaishou.com")
MOBILE_UA = ("Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) AppleWebKit/605.1.15 "
             "(KHTML, like Gecko) Version/17.5 Mobile/15E148 Safari/604.1")
HELP = ("영상 링크에서 영상을 내려받지 못했어요. (서버가 해외에 있어서 중국 사이트가 막힐 때가 있어요)\n"
        "→ 더우인/샤오홍슈 앱에서 영상을 '저장'(다운로드)한 뒤, 그 영상 파일을 텔레그램으로 직접 보내 주세요.")


class LinkError(RuntimeError):
    pass


def find_links(text: str) -> list[str]:
    """글 속 영상 링크(지원 사이트만). 더우인 공유 문구처럼 중국어가 섞여 있어도 주소만 뽑는다."""
    out = []
    for u in URL.findall(text or ""):
        u = u.rstrip(".,)")
        if any(s in u.lower() for s in SITES) and u not in out:
            out.append(u)
    return out


def split_text(text: str) -> tuple[list[str], str]:
    """(링크 목록, 링크가 없는 나머지 줄 = 물품명·메모)."""
    links = find_links(text)
    rest = [ln for ln in (text or "").splitlines() if ln.strip() and not find_links(ln)]
    return links, "\n".join(rest).strip()


def fetch(url: str, out: Path) -> Path:
    errors = []
    for fn in (_ytdlp, _douyin_share):
        if fn is _douyin_share and "douyin" not in url:
            continue
        try:
            fn(url, out)
            if out.exists() and out.stat().st_size > 10_000:
                return out
            errors.append(f"{fn.__name__}: 빈 파일")
        except Exception as e:  # 다음 방법으로
            errors.append(f"{fn.__name__}: {str(e)[:150]}")
    print(f"[links] {url} 실패: {errors}", flush=True)
    raise LinkError(HELP)


def _ytdlp(url: str, out: Path) -> None:
    import yt_dlp  # 무거워서 필요할 때만

    opts = {"outtmpl": str(out.with_suffix(".%(ext)s")), "format": "bv*[height<=1920]+ba/b[height<=1920]/b",
            "merge_output_format": "mp4", "quiet": True, "no_warnings": True, "noplaylist": True,
            "socket_timeout": 30, "retries": 2, "http_headers": {"User-Agent": MOBILE_UA}}
    with yt_dlp.YoutubeDL(opts) as y:
        y.download([url])
    if not out.exists():  # 확장자가 mp4 가 아니면 이름만 맞춘다(ffmpeg 가 읽는다)
        got = sorted(out.parent.glob(out.stem + ".*"), key=lambda p: p.stat().st_size, reverse=True)
        if got:
            got[0].rename(out)


def _douyin_share(url: str, out: Path) -> None:
    h = {"User-Agent": MOBILE_UA, "Referer": "https://www.douyin.com/"}
    with httpx.Client(headers=h, follow_redirects=True, timeout=30) as c:
        final = str(c.get(url).url)
        m = re.search(r"/(?:video|note)/(\d{8,})", final) or re.search(r"(\d{15,})", final)
        if not m:
            raise LinkError("영상 번호를 찾지 못함")
        page = c.get(f"https://www.iesdouyin.com/share/video/{m.group(1)}/").text
        m = re.search(r"window\._ROUTER_DATA\s*=\s*(\{.*?\})\s*</script>", page, re.S)
        if not m:
            raise LinkError("공유 페이지에 영상 정보가 없음")
        play = _find_play_urls(json.loads(m.group(1)))
        if not play:
            raise LinkError("영상 주소가 없음")
        video_url = play[0].replace("playwm", "play")
        with c.stream("GET", video_url) as r:
            r.raise_for_status()
            with open(out, "wb") as fh:
                for chunk in r.iter_bytes():
                    fh.write(chunk)


def _find_play_urls(node) -> list[str]:
    if isinstance(node, dict):
        pa = node.get("play_addr")
        if isinstance(pa, dict) and pa.get("url_list"):
            return list(pa["url_list"])
        for v in node.values():
            if got := _find_play_urls(v):
                return got
    elif isinstance(node, list):
        for v in node:
            if got := _find_play_urls(v):
                return got
    return []
