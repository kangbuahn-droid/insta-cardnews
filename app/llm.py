"""Claude 호출 공통 함수. 모든 AI 작업(대본 작성·검토, 주제 기획, 기사 선별, 목소리 배역)이 이걸 쓴다."""
from __future__ import annotations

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
             max_tokens: int = 4000) -> dict:
    """프롬프트를 보내고 schema 모양의 JSON 을 받아 dict 로 돌려준다."""
    kwargs = {"system": system} if system else {}
    response = client().beta.messages.create(
        model=MODEL,
        max_tokens=max_tokens,
        messages=[{"role": "user", "content": prompt}],
        output_config={"effort": effort, "format": {"type": "json_schema", "schema": schema}},
        # 안전 분류기가 거절하면 서버가 다른 모델로 자동 재시도
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
        **kwargs,
    )
    if response.stop_reason in ("refusal", "max_tokens"):
        raise Stopped(response.stop_reason)
    return json.loads("".join(b.text for b in response.content if b.type == "text"))
