"""Claude 호출 공통 함수. 모든 AI 작업(대본 작성·검토, 주제 기획, 기사 선별, 목소리 배역)이 이걸 쓴다."""
from __future__ import annotations

import base64
import json

import anthropic

from .config import env

MODEL = env("CLAUDE_MODEL", "claude-opus-5-5")


class Stopped(RuntimeError):
    """모델이 거절했거나(refusal) 길이 제한에 걸려(max_tokens) 답이 끝까지 오지 않음."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def client() -> anthropic.Anthropic:
    return anthropic.Anthropic(api_key=env("ANTHROPIC_API_KEY"))


def ask_json(prompt: str, schema: dict, *, system: str | None = None, effort: str = "low",
             max_tokens: int = 4000, images: list[tuple[str, bytes]] | None = None) -> dict:
    """프롬프트를 보내고 schema 모양의 JSON 을 받아 dict 로 돌려준다.
    images: [(설명, jpeg 바이트)] 를 주면 사진을 설명과 함께 앞에 붙여 보낸다(영상 장면 보기 등)."""
    kwargs = {"system": system} if system else {}
    content: str | list = prompt
    if images:
        content = []
        for label, data in images:
            content += [{"type": "text", "text": label},
                        {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                                     "data": base64.b64encode(data).decode()}}]
        content.append({"type": "text", "text": prompt})
    def call(fmt: dict | None, msg_content):
        out = {"effort": effort, **({"format": fmt} if fmt else {})}
        return client().beta.messages.create(
            model=MODEL,
            max_tokens=max_tokens,
            messages=[{"role": "user", "content": msg_content}],
            output_config=out,
            # 안전 분류기가 거절하면 서버가 다른 모델로 자동 재시도
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
            **kwargs,
        )

    try:
        response = call({"type": "json_schema", "schema": schema}, content)
        strict = True
    except anthropic.BadRequestError as e:
        if "grammar" not in str(e).lower():
            raise
        # 스키마가 너무 커서 구조화 출력이 거절되면, 스키마를 글로 주고 JSON 만 답하게 다시 묻는다
        tail = ("\n\n아래 JSON 스키마에 맞는 JSON 객체 하나만 답하라. 다른 글·코드블록 없이.\n"
                + json.dumps(schema, ensure_ascii=False))
        content = content + tail if isinstance(content, str) else content[:-1] + [
            {"type": "text", "text": content[-1]["text"] + tail}]
        response = call(None, content)
        strict = False
    if response.stop_reason in ("refusal", "max_tokens"):
        raise Stopped(response.stop_reason)
    text = "".join(b.text for b in response.content if b.type == "text")
    if not strict:
        text = text[text.find("{"): text.rfind("}") + 1]
    return json.loads(text)


def research(prompt: str, *, system: str | None = None, max_searches: int = 6,
             max_tokens: int = 8000) -> tuple[str, list[dict]]:
    """웹 검색을 써서 조사한 메모(글)와 참고한 페이지 목록 [{title, url}] 을 돌려준다."""
    kwargs = {"system": system} if system else {}
    messages = [{"role": "user", "content": prompt}]
    tools = [{"type": "web_search_20260209", "name": "web_search", "max_uses": max_searches,
              "user_location": {"type": "approximate", "country": "KR", "timezone": "Asia/Seoul"}}]
    pages: dict[str, str] = {}
    text = ""
    for _ in range(4):  # 검색이 길어지면 서버가 잠깐 멈추므로(pause_turn) 이어서 부른다
        response = client().beta.messages.create(
            model=MODEL, max_tokens=max_tokens, messages=messages, tools=tools,
            output_config={"effort": "medium"},
            betas=["server-side-fallback-2026-07-01"], fallbacks="default", **kwargs)
        for b in response.content:
            if b.type == "text":
                text += b.text
            elif b.type == "web_search_tool_result" and isinstance(b.content, list):
                for r in b.content:
                    url = getattr(r, "url", None)
                    if url:
                        pages.setdefault(url, getattr(r, "title", "") or "")
        if response.stop_reason == "pause_turn":
            messages.append({"role": "assistant", "content": response.content})
            continue
        if response.stop_reason == "refusal":
            raise Stopped("refusal")
        break
    return text.strip(), [{"title": t, "url": u} for u, t in pages.items()]
