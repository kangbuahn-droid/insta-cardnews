"""샤오홍슈(小红书) 검색어 도우미.

텔레그램에 상품 제목(한국어, 쿠팡 상품명 등)을 붙여넣으면
샤오홍슈에서 그 상품 영상이 잘 나오는 중국어 검색어를 알려준다.
"""
from __future__ import annotations

import threading
import traceback

from . import llm, telegram

SYSTEM = """너는 중국 샤오홍슈(小红书)·타오바오에서 생활용품을 찾아 온 한국 쇼핑쇼츠 제작자를 돕는다.
사용자가 붙여넣은 한국어 상품 제목(쿠팡 상품명처럼 브랜드·수량·색상·광고 문구가 섞여 길 수 있음)을 보고,
샤오홍슈 검색창에 넣었을 때 그 상품의 리뷰·사용 영상이 가장 잘 나오는 중국어(간체) 검색어를 만든다.

규칙:
- 여러 줄이 각각 다른 상품이면 상품별로 나눈다(최대 5개). 한 상품 제목이 여러 줄로 끊긴 것이면 하나로 본다.
- 브랜드명(한국 브랜드)·수량·용량·색상·'1+1'·'국내배송' 같은 말은 버리고, 물건이 무엇이고 무엇을 하는지만 남긴다.
- 중국 사람들이 실제로 부르는 짧은 이름을 쓴다(직역 금지). 예: 무선 미니 청소기 → 无线小吸尘器 / 桌面吸尘器.
- main: 가장 잘 나올 검색어 1개(2~8자 정도). alternatives: 다른 표현 2~3개(더 넓은 말, 별명, 쓰임새+물건 등).
- 각 검색어에 짧은 한국어 뜻을 붙인다.
- 상품 이름이 아닌 글(인사·질문 등)이면 items 를 빈 목록으로.
- tip: 결과가 안 나오면 어떻게 바꿔 보면 좋은지 한 줄(한국어). 필요 없으면 빈 칸.
"""

SCHEMA = {
    "type": "object",
    "properties": {"items": {"type": "array", "items": {"type": "object", "properties": {
        "product_ko": {"type": "string"},
        "main": {"type": "object", "properties": {"zh": {"type": "string"}, "ko": {"type": "string"}},
                 "required": ["zh", "ko"], "additionalProperties": False},
        "alternatives": {"type": "array", "items": {"type": "object", "properties": {
            "zh": {"type": "string"}, "ko": {"type": "string"}}, "required": ["zh", "ko"], "additionalProperties": False}},
        "tip": {"type": "string"}},
        "required": ["product_ko", "main", "alternatives", "tip"], "additionalProperties": False}}},
    "required": ["items"], "additionalProperties": False,
}


def search_terms(text: str) -> list[dict]:
    got = llm.ask_json("상품 제목:\n" + text.strip()[:3000], SCHEMA, system=SYSTEM, effort="low", max_tokens=3000)
    return got.get("items", [])[:5]


def format_reply(items: list[dict]) -> str:
    if not items:
        return ("상품 이름을 알아보지 못했어요. 샤오홍슈 검색어가 필요하면 상품 제목을 그대로 붙여넣어 주세요.\n"
                "쇼핑쇼츠를 만들려면 영상을 보내면서 설명란에 물품명을 적어 주세요. (/help)")
    out = ["🇨🇳 샤오홍슈 검색어 (중국어 글자를 길게 눌러 복사)"]
    for it in items:
        out += ["", f"🛍 {it.get('product_ko', '').strip()}",
                f"⭐ {it['main']['zh'].strip()}  ({it['main']['ko'].strip()})"]
        out += [f"· {a['zh'].strip()}  ({a['ko'].strip()})" for a in it.get("alternatives", []) if a.get("zh")]
        if (tip := (it.get("tip") or "").strip()):
            out.append(f"💡 {tip}")
    return "\n".join(out)


def reply(text: str) -> None:
    telegram.send_text(format_reply(search_terms(text)))


def reply_in_background(text: str) -> None:
    """영상 작업 중이어도 바로 답하도록 따로 돌린다."""
    def run():
        try:
            reply(text)
        except Exception as e:
            traceback.print_exc()
            telegram.send_text(f"중국어 검색어 만들기 중 오류가 났어요: {e}")
    threading.Thread(target=run, daemon=True).start()
