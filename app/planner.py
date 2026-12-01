"""이야기 주제 기획.

- candidates: 인터넷의 실제 육아 경험담을 검색해 참고하고, 우리 말로 새로 쓴 후보 3개를 만든다(/collect, /tip).
- plan: 검색 없이 채널 topics 안에서 주제를 바로 기획한다(예전 방식, 후보 고르기를 끄면 사용).
지난 성과(performance.learning_hint)도 함께 넘겨 반응 좋은 성격의 주제를 늘린다.
"""
from __future__ import annotations

import json
from datetime import datetime

from . import db, ingest, llm, performance
from .config import Channel

PLAN_SCHEMA = {
    "type": "object",
    "properties": {
        "ideas": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "category": {"type": "string"},
                    "title": {"type": "string"},
                    "outline": {"type": "string"},
                },
                "required": ["category", "title", "outline"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["ideas"],
    "additionalProperties": False,
}


def _past_titles(channel: Channel, limit: int = 80) -> list[str]:
    with db.connect() as c:
        rows = c.execute("SELECT source FROM posts WHERE channel=? ORDER BY id DESC LIMIT ?",
                         (channel.name, limit)).fetchall()
    titles = []
    for r in rows:
        try:
            titles.append(json.loads(r["source"])["title"])
        except Exception:
            pass
    return titles


def plan(channel: Channel, k: int | None = None, idea: str | None = None) -> tuple[list[int], list[str]]:
    """주제 k개를 기획해 DB 에 넣는다. idea 를 주면 그 주제 하나를 구체화한다."""
    k = 1 if idea else (k or channel.per_collect)
    past = "\n".join(f"- {t}" for t in _past_titles(channel)) or "(없음)"
    if idea:
        ask = f"사용자가 요청한 주제로 콘텐츠 1개를 기획해라: {idea}"
    else:
        ask = (f"아래 분야에서 서로 다른 분야로 콘텐츠 {k}개를 기획해라.\n분야: {', '.join(channel.topics)}\n"
               f"오늘 날짜: {datetime.now():%Y-%m-%d}")
    try:
        data = llm.ask_json(
            f"{ask}\n\n이미 다룬 주제(겹치지 말 것):\n{past}\n\n"
            "title 은 저장하고 싶어지는 구체적인 제목. outline 은 기획 기준에 맞춰 단계·설정·예시·주의점을 10~15줄로 자세히.",
            PLAN_SCHEMA, system=channel.persona + "\n" + channel.pick_rules + performance.learning_hint(channel),
            effort="medium", max_tokens=8000)
    except llm.Stopped as e:
        return [], [f"주제 기획 실패({e.reason})"]
    ideas = data["ideas"][:k]
    ids, warnings = [], []
    for it in ideas:
        source = {"title": it["title"], "body": f"[분야] {it['category']}\n{it['outline']}", "comments": [],
                  "category": it["category"]}
        post_id = db.insert_post(channel.name, ingest.source_key(source), source)
        if post_id:
            ids.append(post_id)
        else:
            warnings.append(f"이미 있는 주제라 건너뜀: {it['title'][:30]}")
    return ids, warnings


# ---------- 실제 육아썰을 검색해서 이야기 후보 3개 ----------

CANDIDATE_SCHEMA = {
    "type": "object",
    "properties": {
        "candidates": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "category": {"type": "string"},
                    "title": {"type": "string"},
                    "pitch": {"type": "string"},      # 텔레그램에 보여 줄 2~3줄 줄거리
                    "outline": {"type": "string"},    # 대본 작가에게 넘길 자세한 기획
                    "inspired_by": {"type": "string"},  # 어떤 실제 경험담 유형에서 착안했는지(한 줄)
                },
                "required": ["category", "title", "pitch", "outline", "inspired_by"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["candidates"],
    "additionalProperties": False,
}

SEARCH_GUIDE = """한국 부모들이 인터넷에 직접 올린 '실제 육아 경험담'을 찾아라.
- 찾을 곳: 맘카페·육아 커뮤니티 글, 네이버·티스토리 육아 블로그, 커뮤니티 '썰' 글, 유튜브 육아썰 영상 제목·설명, 기사로 소개된 사연.
- 검색어 예: "아이가 한 말 감동 썰", "육아 웃긴 썰", "아들 어록", "엄마 울컥한 썰", "등원 전쟁 썰", "아빠 육아 에피소드".
- 반응(댓글·공감)이 많았던 이야기 위주로 6~10개를 모아라.
- 각 이야기마다: 상황(아이 나이·누가), 무슨 일이 있었는지, 사람들이 왜 공감·감동·웃음을 느꼈는지(핵심 포인트)를 짧게 정리하고 출처 사이트를 적어라.
- 실명·아이디·사진·연락처 같은 개인정보는 적지 마라."""


def _source_label(pages: list[dict]) -> str:
    from urllib.parse import urlparse
    hosts = []
    for p in pages:
        h = urlparse(p["url"]).netloc.removeprefix("www.").removeprefix("m.")
        if h and h not in hosts:
            hosts.append(h)
    return ", ".join(hosts[:6])


def candidates(channel: Channel, idea: str | None = None) -> tuple[list[dict], str]:
    """인터넷의 실제 육아썰을 검색해 참고하고, 우리 말로 새로 쓴 이야기 후보 3개를 만든다.
    (후보 목록, 참고한 사이트 설명) 반환. 검색이 안 되면 검색 없이 기획한다."""
    theme = f"주제: {idea}\n" if idea else f"오늘 날짜: {datetime.now():%Y-%m-%d}. 분야 참고: {', '.join(channel.topics)}\n"
    notes, where = "", ""
    try:
        notes, pages = llm.research(theme + SEARCH_GUIDE)
        where = _source_label(pages)
    except Exception as e:
        print(f"[planner] 검색 실패, 검색 없이 기획: {e}", flush=True)
    past = "\n".join(f"- {t}" for t in _past_titles(channel)) or "(없음)"
    prompt = (
        theme
        + "아래 [실제 경험담 조사 메모]를 참고해서, 우리 채널에 올릴 육아썰 이야기 후보 3개를 기획해라.\n"
        "중요(저작권·개인정보):\n"
        "- 조사한 글을 그대로 옮기지 마라. 문장·고유한 줄거리·대사를 베끼지 말고, '많은 부모가 겪는 상황'과 '공감 포인트'만 가져와라.\n"
        "- 등장인물·아이 나이·장소·물건·사건 순서·결말을 우리가 새로 만들어 완전히 새 이야기로 써라.\n"
        "- 실제 인물·연예인·특정 사건으로 보이게 쓰지 마라. 캡션 끝에는 '※ 창작 썰입니다'가 붙는다.\n"
        "후보 3개는 서로 다른 느낌으로(예: 감동 1, 유머 1, 뭉클·반전 1).\n"
        "title: 썰 제목(25자 이내). pitch: 텔레그램에서 고를 수 있게 줄거리 2~3줄(결말 포함). "
        "inspired_by: 어떤 유형의 실제 경험담에서 착안했는지 한 줄(예: '맘카페에 많은 첫 등원 날 엄마가 운 이야기'). "
        "outline: 기획 기준에 맞춰 등장인물·나이, 장면 5~6개, 핵심 대사, 숨겨진 진실과 복선, 마지막 한 마디를 10~15줄로.\n\n"
        f"이미 다룬 이야기(겹치지 말 것):\n{past}\n\n"
        f"[실제 경험담 조사 메모]\n{notes or '(검색 결과 없음: 네가 아는 흔한 육아 경험을 바탕으로)'}")
    data = llm.ask_json(prompt, CANDIDATE_SCHEMA,
                        system=channel.persona + "\n" + channel.pick_rules + performance.learning_hint(channel),
                        effort="high", max_tokens=10000)
    return data["candidates"][:3], where


def add_candidate(channel: Channel, cand: dict) -> int | None:
    """고른 후보를 새 글로 넣는다."""
    source = {"title": cand["title"], "body": f"[분야] {cand['category']}\n{cand['outline']}", "comments": [],
              "category": cand["category"]}
    return db.insert_post(channel.name, ingest.source_key(source), source)
