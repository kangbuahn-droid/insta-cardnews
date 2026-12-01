"""Claude 로 원본 글을 카드뉴스 슬라이드 JSON 으로 재구성한다."""
from __future__ import annotations

import json

from . import llm
from .config import Channel, env

SCRIPT_SCHEMA = {
    "type": "object",
    "properties": {
        "slides": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "type": {"type": "string", "enum": ["cover", "content", "reaction", "outro"]},
                    "title": {"type": "string"},
                    "body": {"type": "string"},
                    # 따라 입력해볼 프롬프트 예시(없으면 빈 문자열)
                    "prompt": {"type": "string"},
                    # 슬라이드에 넣을 그림: none / illustration(분위기 그림) / example(prompt 를 실제로 넣은 결과)
                    "image_mode": {"type": "string", "enum": ["none", "illustration", "example"]},
                    # 이미지 생성용 영어 설명(image_mode 가 none 이면 빈 문자열)
                    "image": {"type": "string"},
                },
                "required": ["type", "title", "body", "prompt", "image_mode", "image"],
                "additionalProperties": False,
            },
        },
        "caption": {"type": "string"},
        # 그림에 매번 똑같이 넣을 등장인물 생김새(영어). 쓰지 않는 채널은 ""
        "characters": {"type": "string"},
        "mood": {"type": "string", "enum": ["upbeat", "calm", "serious", "tense"]},
        "keyword": {"type": "string"},
        "emoji": {"type": "string"},
        # 릴스 첫 2초에 띄울 짧은 후킹 문구(쓰지 않는 채널은 "")
        "hook": {"type": "string"},
        "hashtags": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["slides", "caption", "characters", "mood", "keyword", "emoji", "hook", "hashtags"],
    "additionalProperties": False,
}

# 채널 yaml 에 write_rules 가 없을 때 쓰는 기본(사연형) 규칙
DEFAULT_WRITE_RULES = """
1. 원문을 그대로 옮기지 말고, 내용을 이해한 뒤 너의 문장으로 다시 써라. 원문 문장을 그대로 쓰는 것은 15자 이하의 짧은 인용만 허용한다.
2. 회사명, 실명, 부서·직급으로 특정 가능한 정보, 연락처 등 개인을 알아볼 수 있는 정보는 모두 지우거나 일반화한다(예: "A사", "한 대기업").
3. 욕설·비방·혐오 표현은 순화한다. 사실처럼 단정하지 말고 "~라는 사연", "~라고 해요"처럼 사연임을 드러낸다.
4. 댓글이 있으면 type=reaction 한 장: title 은 "사람들 반응" 같은 제목, body 는 댓글 의견 2~3개를 요약·재작성해 줄바꿈(\\n)으로 구분.
5. caption 마지막 줄에 "출처: 직장인 커뮤니티 사연 재구성"을 쓴다.
"""

LAYOUT_RULES = """
[슬라이드 구성]
- 첫 장은 type=cover. title 은 스크롤을 멈추게 하는 후킹 문구(25자 이내, 가장 눈에 띄어야 할 단어 하나를 *별표*로 감싸 강조), body 는 한 줄 부제(30자 이내).
- 중간은 type=content. title 은 소제목(18자 이내), body 는 2~4문장(110자 이내). 단, 채널 규칙에 다른 길이·형식이 있으면 채널 규칙을 따른다.
- type=reaction 은 채널 규칙에서 쓰라고 할 때만 쓴다.
- 마지막은 type=outro: title 은 독자에게 던지는 질문, body 는 행동 유도 문구.
- caption 은 인스타 본문용 3~5문장. 해시태그는 caption 에 넣지 말고 hashtags 에 5~10개.
- keyword 는 표지 배경에 크게 깔릴 영어 대문자 단어 하나(2~8자, 예: OPENAI, CHIP, ROBOT, LAW). 기사 핵심 대상.
- emoji 는 기사 주제를 나타내는 이모지 딱 1개(예: 🤖 💸 ⚖️ 🔥 📱).
- characters 는 채널 규칙에서 쓰라고 할 때만 채운다. 아니면 "".
- 각 슬라이드의 prompt, image_mode, image 는 채널 규칙에서 쓰라고 할 때만 채운다. 아니면 prompt="", image_mode="none", image="".
- mood 는 배경 색감과 릴스 배경음악 분위기: upbeat(신기하고 반가운 소식) · calm(정보·팁) · serious(규제·사회적 영향·논란) · tense(사고·위험·경쟁 격화).
"""


def _system(channel: Channel) -> str:
    return channel.persona + "\n[작성 규칙]\n" + (channel.write_rules or DEFAULT_WRITE_RULES) + LAYOUT_RULES


def write_script(channel: Channel, source: dict, feedback: str | None = None) -> dict:
    comments = "\n".join(f"- {c}" for c in source.get("comments", [])[:15]) or "(없음)"
    user = (
        f"슬라이드 수: {channel.min_slides}~{channel.max_slides}장\n"
        f"마무리 행동 유도 문구 참고: {channel.cta}\n\n"
        + (f"[출처] {source.get('source_name', '')} {source.get('url', '')}\n\n" if source.get("url") else "")
        + f"[원본 제목]\n{source.get('title', '')}\n\n"
        + f"[원본 본문]\n{source['body']}\n\n"
        + f"[댓글]\n{comments}\n"
    )
    if feedback:
        user += f"\n[이전 결과에 대한 수정 요청]\n{feedback}\n"

    try:
        script = llm.ask_json(user, SCRIPT_SCHEMA, system=_system(channel),
                              effort=env("WRITER_EFFORT", "high"), max_tokens=8000)
    except llm.Stopped as e:
        if e.reason == "refusal":
            raise RuntimeError("모델이 이 글의 작성을 거절했습니다(민감한 내용일 수 있음).") from None
        raise RuntimeError("응답이 길이 제한에 걸려 잘렸습니다.") from None
    if (env("SCRIPT_REVIEW") or "on").lower() != "off":
        script = review_script(channel, script)
    _normalize(script, channel)
    script["keyword"] = "".join(ch for ch in script.get("keyword", "").upper() if ch.isalnum())[:8]
    script["emoji"] = script.get("emoji", "")[:4]
    if source.get("source_name") and "출처" not in script["caption"]:
        script["caption"] = script["caption"].rstrip() + f"\n\n출처: {source['source_name']}"
    return script


def _precheck(channel: Channel, script: dict) -> list[str]:
    """규칙으로 바로 찾을 수 있는 문제(말풍선 수, 줄 길이, 말한 사람 형식)."""
    from .renderer import KIDS, PARENTS, _story_lines
    issues = []
    if channel.template != "story":
        return issues
    for i, sl in enumerate(script.get("slides", []), start=1):
        if sl.get("type") != "content":
            continue
        raw = [l.strip() for l in (sl.get("body") or "").split("\n") if l.strip()]
        talk = [ln for ln in _story_lines(sl.get("body", "")) if ln["who"]]
        limit = int(channel.extra.get("max_bubbles", 2))
        if len(talk) > limit:
            issues.append(f"{i}번 장: 대사(말풍선) {len(talk)}개 → 최대 {limit}개로 줄이고 나머지는 서술로")
        for l in raw:
            if len(l) > 40:
                issues.append(f"{i}번 장: 너무 긴 줄({len(l)}자) → 30자 안팎으로: {l[:20]}…")
            who, sep, _ = l.partition(":")
            w = who.strip()
            if sep and len(w) <= 8 and w not in PARENTS | KIDS and not w.isdigit():
                issues.append(f"{i}번 장: '{w}' 는 말한 사람 형식이 아님(괄호·수식어 없이 엄마/아빠/아들/딸… 중 하나로): {l[:20]}…")
    return issues


REVIEW_SCHEMA = {"type": "object", "properties": {"fixes": {"type": "array", "items": {"type": "string"}},
                                                  "script": SCRIPT_SCHEMA},
                 "required": ["fixes", "script"], "additionalProperties": False}


def review_script(channel: Channel, script: dict) -> dict:
    """완성된 대본을 한 번 더 검토해 고친다. 실패하면 원래 대본 그대로."""
    issues = _precheck(channel, script)
    try:
        prompt = (
            "아래 카드뉴스 대본을 게시 전에 꼼꼼히 검토하고, 문제가 있는 곳만 고친 최종 대본을 돌려줘라.\n"
            "검토 항목: 맞춤법·띄어쓰기, 어색한 문장, 등장인물 호칭·나이·관계가 앞뒤로 같은지, 이야기 앞뒤 모순, "
            "작성 규칙(장 수, 줄 수, 대사 형식 '말한 사람: 대사', 장면당 말풍선 개수, 한 줄 길이) 위반, "
            "대사 속 행동 지문(괄호로 쓰거나 서술 줄로 뺄 것), 그림 설명(image)과 장면 내용이 맞는지, caption 마지막 줄 규칙.\n"
            "그다음 편집자처럼 이야기 품질을 냉정하게 평가해라: 첫 장 궁금증, 장면마다 이야기가 나아가는지, 감정이 쌓이는지, "
            "마지막 한 마디의 힘, 문장이 자연스러운 한국어인지, 채팅 줄임말·뜬금없는 문장이 없는지. "
            "10점 만점에 8점이 안 되는 부분은 등장인물·줄거리 뼈대는 유지한 채 더 구체적이고 생생하게 다시 써라.\n"
            "문제가 없는 부분은 그대로 두고 이야기의 재미·감동은 해치지 마라. fixes 에는 고친 내용을 한국어로 짧게(없으면 빈 목록).\n"
            + ("\n[자동 점검에서 찾은 문제]\n" + "\n".join(f"- {x}" for x in issues) + "\n" if issues else "")
            + "\n[대본 JSON]\n" + json.dumps(script, ensure_ascii=False))
        data = llm.ask_json(prompt, REVIEW_SCHEMA, system=_system(channel), effort="high", max_tokens=10000)
        fixed = data["script"]
        if not fixed.get("slides") or fixed["slides"][0]["type"] != "cover":
            return script
        fixed["review_fixes"] = data["fixes"][:10]
        return fixed
    except Exception as e:
        print(f"[writer] 대본 검토 실패(원래 대본 사용): {e}", flush=True)
        return script


def _normalize(script: dict, channel: Channel) -> None:
    slides = script["slides"]
    if not slides or slides[0]["type"] != "cover":
        raise ValueError("첫 슬라이드가 표지가 아닙니다")
    # 인스타 캐러셀은 최대 10장
    script["slides"] = slides[:10]
    tags = []
    for t in script.get("hashtags", []) + channel.hashtags:
        t = "#" + t.lstrip("#").replace(" ", "")
        if t not in tags:
            tags.append(t)
    script["hashtags"] = tags[:20]


def full_caption(script: dict) -> str:
    return script["caption"].strip() + "\n\n" + " ".join(script["hashtags"])


def revise_script(channel: Channel, script: dict, request: str) -> dict:
    """사용자가 텔레그램으로 보낸 수정 요청(또는 직접 고친 대본 글)을 반영해 대본을 고친다."""
    prompt = (
        "아래 [대본 JSON]을 사용자의 [수정 내용]대로 고쳐서 최종 대본 JSON 을 돌려줘라.\n"
        "- [수정 내용]이 요청(예: '3번 장 더 웃기게', '아들을 딸로')이면 그 요청만 반영하고 나머지는 최대한 그대로 둔다.\n"
        "- [수정 내용]이 사용자가 직접 고친 대본 글이면, 사용자가 쓴 문장을 그대로 살려 해당 장의 title·body·caption 에 옮긴다.\n"
        "- 등장인물·장면이 바뀌면 characters 와 각 장의 image(그림 설명, 영어)도 내용에 맞게 고친다.\n"
        "- 작성 규칙(대사 형식, 말풍선 개수, 한 줄 길이)은 지킨다. 단 사용자가 직접 쓴 문장은 존중한다.\n\n"
        f"[수정 내용]\n{request}\n\n[대본 JSON]\n" + json.dumps(_plain(script), ensure_ascii=False))
    try:
        fixed = llm.ask_json(prompt, SCRIPT_SCHEMA, system=_system(channel),
                             effort=env("WRITER_EFFORT", "high"), max_tokens=10000)
    except llm.Stopped as e:
        raise RuntimeError(f"대본 고치기 실패({e.reason})") from None
    _normalize(fixed, channel)
    fixed["keyword"] = "".join(ch for ch in fixed.get("keyword", "").upper() if ch.isalnum())[:8]
    fixed["emoji"] = fixed.get("emoji", "")[:4]
    return fixed


def _plain(script: dict) -> dict:
    """AI 에게 다시 넘길 때 그림 경로·검토 기록 같은 내부 값은 뺀다."""
    keep = set(SCRIPT_SCHEMA["properties"])
    slide_keep = set(SCRIPT_SCHEMA["properties"]["slides"]["items"]["properties"])
    out = {k: v for k, v in script.items() if k in keep}
    out["slides"] = [{k: v for k, v in s.items() if k in slide_keep} for s in script.get("slides", [])]
    return out


def script_text(script: dict) -> str:
    """텔레그램에서 읽기 쉬운 대본(그림 그리기 전 확인용)."""
    lines = []
    n = 0
    for s in script["slides"]:
        if s["type"] == "cover":
            lines += [f"【표지】 {s['title'].replace('*', '')}", s.get("body", "")]
        elif s["type"] == "outro":
            lines += ["", f"【마무리】 {s['title']}", s.get("body", "")]
        else:
            n += 1
            lines += ["", f"【{n}장】 {s['title']}", s.get("body", "")]
    if script.get("hook"):
        lines += ["", f"🎬 릴스 첫 문구: {script['hook']}"]
    lines += ["", "📝 캡션", script.get("caption", "")]
    return "\n".join(l for l in lines if l is not None)
