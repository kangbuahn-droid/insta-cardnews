"""슬라이드 JSON → 1080×1350 JPEG 이미지."""
from __future__ import annotations

import base64
import mimetypes
import os
import re
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape
from markupsafe import Markup, escape
from playwright.sync_api import sync_playwright

from .config import DATA_DIR, TEMPLATES_DIR, Channel

WIDTH, HEIGHT = 1080, 1350
REEL_HEIGHT = 1920  # 릴스·쇼츠 전용 꽉 찬 세로 화면

# 릴스 첫 화면 후킹 문구(글에 hook 이 없을 때 분위기별 기본값)
HOOKS = {"calm": "끝까지 보면 울컥해요 🥹", "serious": "마지막 장에서 눈물 주의", "upbeat": "마지막에 빵 터짐 주의 🤣",
         "tense": "마지막 반전 주의 😮"}


def _highlight(text: str) -> Markup:
    """*강조* 로 감싼 부분을 포인트 색으로 표시."""
    safe = str(escape(text))
    return Markup(re.sub(r"\*(.+?)\*", r"<em>\1</em>", safe))


def _data_uri(path: str | None) -> str:
    """로컬 그림 파일을 HTML 에 바로 넣을 수 있게 data: 주소로 바꾼다."""
    if not path or not Path(path).exists():
        return ""
    mime = mimetypes.guess_type(path)[0] or "image/png"
    return f"data:{mime};base64," + base64.b64encode(Path(path).read_bytes()).decode()


PARENTS = {"엄마", "아빠", "나", "할머니", "할아버지", "선생님", "남편", "아내"}
KIDS = {"아들", "딸", "아이", "언니", "오빠", "형", "누나", "동생", "첫째", "둘째", "막내"}


def _story_lines(body: str) -> list[dict]:
    """'엄마: 대사' 줄은 말풍선, 나머지는 서술. 어른은 왼쪽 흰 말풍선, 아이는 오른쪽 색 말풍선."""
    out = []
    for raw in (body or "").split("\n"):
        line = raw.strip()
        if not line:
            continue
        who, sep, text = line.partition(":")
        who = who.strip()
        if sep and 1 <= len(who) <= 4 and (who in PARENTS or who in KIDS):
            out.append({"kind": "kid" if who in KIDS else "adult", "who": who, "text": text.strip()})
        else:
            out.append({"kind": "narr", "who": "", "text": line})
    return out


def _env() -> Environment:
    env = Environment(loader=FileSystemLoader(str(TEMPLATES_DIR)), autoescape=select_autoescape(["html"]))
    env.filters["highlight"] = _highlight
    env.filters["data_uri"] = _data_uri
    env.filters["story_lines"] = _story_lines
    return env


def render_html(channel: Channel, script: dict, reel: bool = False) -> list[str]:
    template = _env().get_template(f"{channel.template}/card.html")
    slides = script["slides"]
    pages, content_no = [], 0
    for i, slide in enumerate(slides, start=1):
        if slide["type"] == "content":
            content_no += 1
        pages.append(
            template.render(
                slide=slide,
                index=i,
                total=len(slides),
                content_no=content_no,
                channel_name=channel.display_name,
                handle=channel.handle,
                cover_label=channel.cover_label,
                mood=script.get("mood", "calm"),
                keyword=script.get("keyword", ""),
                emoji=script.get("emoji", ""),
                reel=reel,
                hook=(script.get("hook") or "").strip() or HOOKS.get(script.get("mood", "calm"), ""),
                teaser=channel.extra.get("teaser", "다음 이야기도 곧 올라와요 · 팔로우하고 먼저 보기"),
                indices=script.get("indices") or [],
                date=script.get("date", ""),
                disclaimer=channel.extra.get("disclaimer", ""),
            )
        )
    return pages


def out_dir(channel: Channel, post_id: int | str) -> Path:
    return DATA_DIR / "images" / f"{channel.name}-{post_id}"


def supports_reel(channel: Channel) -> bool:
    return bool(channel.extra.get("reel_layout"))


def render(channel: Channel, script: dict, post_id: int | str, reel: bool = False) -> list[Path]:
    """reel=True 면 릴스·쇼츠용 1080×1920 화면(r01.jpg …)을 만든다."""
    out_dir_ = out_dir(channel, post_id)
    out_dir_.mkdir(parents=True, exist_ok=True)
    paths: list[Path] = []
    height = REEL_HEIGHT if reel else HEIGHT
    with sync_playwright() as p:
        # CHROMIUM_PATH 가 있으면 그 브라우저 사용(Docker 이미지에서는 비워둠)
        browser = p.chromium.launch(executable_path=os.getenv("CHROMIUM_PATH") or None)
        page = browser.new_page(viewport={"width": WIDTH, "height": height}, device_scale_factor=1)
        for i, html in enumerate(render_html(channel, script, reel), start=1):
            page.set_content(html, wait_until="networkidle")
            page.evaluate("document.fonts.ready")
            page.evaluate("window.fit && window.fit()")  # 글이 넘치면 그림을 줄이고 글자 크기를 맞춘다
            path = out_dir_ / (f"r{i:02d}.jpg" if reel else f"{i:02d}.jpg")
            page.screenshot(path=str(path), type="jpeg", quality=92, full_page=False)
            paths.append(path)
        browser.close()
    return paths
