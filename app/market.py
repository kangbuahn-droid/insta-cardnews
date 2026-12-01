"""주식 시황: stockzone.co.kr 의 '마감 시황' 최신 글을 가져와 카드뉴스 재료로 DB 에 넣는다.

- 목록(/briefing/list?cat=S) 첫 글 → 본문(/briefing/<번호>)에서 날짜·제목·지수 등락률·소제목별 내용을 뽑는다.
- 지수 숫자는 AI 가 쓰지 않고 원문 숫자를 그대로 카드에 넣는다(writer 가 script['indices'] 로 옮김).
- 원문 문장은 그대로 쓰지 않고 AI 가 키워드 중심으로 다시 쓴다. 캡션에 출처를 붙인다.
"""
from __future__ import annotations

import re

import httpx
from lxml import html as lxml_html

from . import db, ingest
from .config import Channel

BASE = "https://www.stockzone.co.kr"
LIST_URL = BASE + "/briefing/list?cat=S"
UA = "Mozilla/5.0 (compatible; insta-cardnews/1.0; daily market summary reader)"
SOURCE_NAME = "stockzone 마감 시황"


def _get(url: str) -> str:
    r = httpx.get(url, headers={"User-Agent": UA}, timeout=25, follow_redirects=True)
    r.raise_for_status()
    return r.text


def latest_url(list_html: str) -> str | None:
    """목록 페이지에서 가장 위(최신) 시황 글 주소."""
    m = re.search(r'href="(/briefing/\d+)"', list_html)
    return BASE + m.group(1) if m else None


def _text(el) -> str:
    return re.sub(r"\s+", " ", el.text_content()).strip()


def parse_briefing(page_html: str) -> dict:
    """시황 글 페이지 → {date, title, indices:[{name, pct, dir}], sections:[{head, lines}]}"""
    doc = lxml_html.fromstring(page_html)
    h1 = doc.xpath("//h1")
    if not h1:
        raise ValueError("시황 글 제목을 찾지 못했어요(사이트 구조가 바뀌었을 수 있어요)")
    head = h1[0].getparent()
    date_el = head.xpath("./p")
    date = _text(date_el[0]) if date_el else ""
    indices = []
    for span in head.xpath(".//span"):
        t = _text(span)
        m = re.match(r"^(.+?)\s+([+-]?\d[\d.,]*%)$", t)
        if not m:
            continue  # "SOX —" 처럼 값이 없는 지수는 뺀다
        pct = m.group(2)
        indices.append({"name": m.group(1), "pct": pct, "dir": "down" if pct.startswith("-") else "up"})
    body = doc.xpath('//div[contains(@class,"leading-relaxed")]')
    if not body:
        raise ValueError("시황 본문을 찾지 못했어요(회원 전용이거나 사이트 구조가 바뀌었을 수 있어요)")
    sections: list[dict] = []
    for el in body[0]:
        t = _text(el)
        if not t:
            continue
        if el.tag == "div":
            sections.append({"head": t.lstrip("※ ").strip(), "lines": []})
        else:
            if not sections:
                sections.append({"head": "", "lines": []})
            sections[-1]["lines"].append(t.lstrip("＊*· ").strip())
    sections = [s for s in sections if s["lines"] or s["head"]]
    return {"date": date, "title": _text(h1[0]), "indices": indices, "sections": sections}


def to_source(data: dict, url: str) -> dict:
    """DB 에 넣을 재료. body 는 AI 가 읽을 정리본."""
    lines = []
    for s in data["sections"]:
        if s["head"]:
            lines.append(f"\n[{s['head']}]")
        lines += [f"- {x}" for x in s["lines"]]
    idx = ", ".join(f"{i['name']} {i['pct']}" for i in data["indices"])
    return {
        "title": data["title"],
        "body": (f"[날짜] {data['date']}\n[지수 마감] {idx}\n" + "\n".join(lines)).strip()[:9000],
        "comments": [],
        "url": url,
        "source_name": SOURCE_NAME,
        "date": data["date"],
        "indices": data["indices"],
    }


def collect(channel: Channel, k: int | None = None) -> tuple[list[int], list[str]]:
    """최신 시황 글 1개를 DB 에 넣는다. 이미 만든 글이면 ([], ['새 시황 없음'])."""
    url = latest_url(_get(LIST_URL))
    if not url:
        return [], ["시황 목록에서 글을 찾지 못했어요(사이트 구조가 바뀌었을 수 있어요)"]
    if db.exists(channel.name, ingest.source_key({"url": url})):
        return [], ["아직 새 시황 글이 없어요(가장 최근 글은 이미 만들었어요)"]
    source = to_source(parse_briefing(_get(url)), url)
    if not source["indices"] and len(source["body"]) < 300:
        return [], ["시황 본문이 너무 짧아요(회원 전용 글일 수 있어요)"]
    post_id = db.insert_post(channel.name, ingest.source_key(source), source)
    return ([post_id] if post_id else []), []


def is_market(channel: Channel) -> bool:
    return channel.extra.get("market_source") == "stockzone"
