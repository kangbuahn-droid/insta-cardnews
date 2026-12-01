"""기본 동작 점검: 모든 파일을 불러올 수 있는지, 명령이 제대로 연결되는지, 완성본이 텔레그램으로 전달되는지."""
import importlib
import json
import pkgutil
import time
from datetime import datetime, timedelta
from pathlib import Path

import pytest

import app
from app import commands, db, ingest, maintenance, pipeline, posting, telegram

ROOT = Path(__file__).resolve().parent.parent


def test_all_modules_import():
    for m in pkgutil.iter_modules(app.__path__):
        importlib.import_module(f"app.{m.name}")


def test_channels_loaded():
    from app.common import CHANNELS
    assert sorted(CHANNELS) == ["market", "parenting"]
    ch = CHANNELS["parenting"]
    assert ch.template == "story" and "reels" in ch.formats and ch.topics
    assert CHANNELS["market"].template == "market" and CHANNELS["market"].extra["disclaimer"]


@pytest.fixture
def sent(monkeypatch):
    """텔레그램으로 보낸 메시지를 실제로 보내지 않고 모아 둔다."""
    out = []

    def fake_call(method, files=None, http_timeout=60, **params):
        out.append((method, params.get("text") or params.get("caption") or ""))
        return {"message_id": len(out)}
    monkeypatch.setattr(telegram, "call", fake_call)
    return out


def texts(sent):
    return "\n".join(t for _, t in sent)


def test_delivery_mode_is_default():
    assert posting.delivery_only() and posting.posting_paused()


@pytest.mark.parametrize("cmd", ["/help", "/start", "/status", "/health", "/version", "/voicepin", "/pause",
                                 "/resume", "/auto", "/ytauto", "/retry", "/help@some_bot"])
def test_commands_answer(sent, cmd):
    commands._handle_message({"text": cmd})
    assert sent, f"{cmd} 에 답이 없음"


def test_help_hides_posting_commands_in_delivery_mode(sent):
    commands._handle_message({"text": "/help"})
    assert "/collect" in texts(sent) and "/resume" not in texts(sent)


def test_resume_refused_in_delivery_mode(sent):
    commands._handle_message({"text": "/resume"})
    assert "전달 모드" in texts(sent)


def test_voicepin_is_not_swallowed_by_voice(sent, monkeypatch):
    called = []
    monkeypatch.setattr(commands, "voice_sample", lambda pid: called.append(pid))
    commands._handle_message({"text": "/voicepin"})
    assert not called and "고정 배역" in texts(sent)


def test_unknown_short_and_secret_messages(sent):
    commands._handle_message({"text": "/없는명령"})
    commands._handle_message({"text": "안녕"})
    commands._handle_message({"text": "ANTHROPIC_API_KEY=sk-ant-abcdefghijklmnop"})
    t = texts(sent)
    assert "모르는 명령" in t and "너무 짧아요" in t and "토큰·키" in t


def test_parse_text():
    d = ingest.parse_text("제목\n본문 한 줄\n본문 두 줄\n---\n댓글1\n댓글2\n")
    assert d == {"title": "제목", "body": "본문 한 줄\n본문 두 줄", "comments": ["댓글1", "댓글2"]}


def test_prepare_delivers_package(sent, monkeypatch, tmp_path):
    """대본 → 그림 → 카드 → 릴스 → 텔레그램 전달 흐름(AI·렌더는 가짜로 바꿔서)."""
    script = json.loads((ROOT / "examples" / "sample_parenting.json").read_text(encoding="utf-8"))
    monkeypatch.setattr(pipeline.writer, "write_script", lambda ch, src, fb=None: dict(script))
    monkeypatch.setattr(pipeline.imagegen, "for_script", lambda ch, sc, d: [])
    imgs = []
    for i in range(3):
        p = tmp_path / f"{i:02d}.jpg"
        p.write_bytes(b"jpg")
        imgs.append(p)
    monkeypatch.setattr(pipeline.renderer, "render", lambda ch, sc, pid, reel=False: imgs)
    video = tmp_path / "reels.mp4"
    video.write_bytes(b"mp4")
    monkeypatch.setattr(pipeline.reels, "make_video", lambda *a, **k: (video, None))
    pid = db.insert_post("parenting", f"k{time.time()}", {"title": "t", "body": "b", "comments": []})
    pipeline.prepare(pid)
    row = db.get(pid)
    assert row["status"] == "delivered", row["error"]
    methods = [m for m, _ in sent]
    assert methods.count("sendMediaGroup") == 1 and "sendVideo" in methods
    assert "완성본" in texts(sent) and "캡션" in texts(sent)


def test_posting_tick_does_nothing_in_delivery_mode(monkeypatch):
    monkeypatch.setattr(posting, "publish_due", lambda: pytest.fail("게시하면 안 됨"))
    posting.tick()


def test_cleanup_removes_old_delivered(monkeypatch):
    pid = db.insert_post("parenting", f"old{time.time()}", {"title": "t", "body": "b"})
    old = (datetime.now() - timedelta(days=40)).isoformat(timespec="seconds")
    db.update(pid, status="delivered")
    with db.connect() as c:
        c.execute("UPDATE posts SET updated_at=? WHERE id=?", (old, pid))
    d = maintenance.IMAGES_DIR / f"parenting-{pid}"
    d.mkdir(parents=True)
    (d / "01.jpg").write_bytes(b"x")
    maintenance.cleanup()
    assert not d.exists()


def test_status_text():
    assert "정상 작동 중" in maintenance.status_text(pipeline.CHANNELS)


class _FakeResponse:
    def __init__(self, text, stop_reason="end_turn"):
        self.stop_reason = stop_reason
        self.content = [type("B", (), {"type": "text", "text": text})()]


def _fake_client(monkeypatch, response, seen):
    from app import llm

    class Messages:
        def create(self, **kw):
            seen.append(kw)
            return response
    fake = type("C", (), {"beta": type("Beta", (), {"messages": Messages()})()})()
    monkeypatch.setattr(llm, "client", lambda: fake)


def test_llm_ask_json(monkeypatch):
    from app import llm
    seen = []
    _fake_client(monkeypatch, _FakeResponse('{"a": 1}'), seen)
    assert llm.ask_json("q", {"type": "object"}, system="s", effort="high", max_tokens=10) == {"a": 1}
    kw = seen[0]
    assert kw["system"] == "s" and kw["max_tokens"] == 10 and kw["output_config"]["effort"] == "high"
    assert kw["fallbacks"] == "default" and kw["messages"][0]["content"] == "q"
    _fake_client(monkeypatch, _FakeResponse("", "refusal"), seen)
    with pytest.raises(llm.Stopped):
        llm.ask_json("q", {"type": "object"})


def test_writer_uses_review_and_normalizes(monkeypatch):
    from app import writer
    from app.common import CHANNELS
    script = json.loads((ROOT / "examples" / "sample_parenting.json").read_text(encoding="utf-8"))
    for k in ("characters", "mood", "keyword", "emoji", "hook"):
        script.setdefault(k, "")
    script.setdefault("hashtags", [])
    seen = []
    _fake_client(monkeypatch, _FakeResponse(json.dumps(script, ensure_ascii=False)), seen)
    monkeypatch.setattr(writer, "review_script", lambda ch, sc: {**sc, "review_fixes": ["x"]})
    out = writer.write_script(CHANNELS["parenting"], {"title": "t", "body": "b"})
    assert out["review_fixes"] == ["x"] and "#육아" in out["hashtags"]
    assert "[작성 규칙]" in seen[0]["system"]


# ---------- 주식 시황 ----------

FIX = ROOT / "tests" / "fixtures"


def test_stockzone_parse():
    from app import market
    assert market.latest_url((FIX / "stockzone_list.html").read_text(encoding="utf-8")).endswith("/briefing/116")
    d = market.parse_briefing((FIX / "stockzone_briefing.html").read_text(encoding="utf-8"))
    assert d["date"] == "2026-11-30 (월)" and "반도체" in d["title"]
    assert d["indices"] == [{"name": "DOW", "pct": "+0.10%", "dir": "up"}, {"name": "NASDAQ", "pct": "+1.45%", "dir": "up"},
                            {"name": "S&P500", "pct": "-0.65%", "dir": "down"}]
    heads = [s["head"] for s in d["sections"]]
    assert heads == ["증시 동향", "1. 연말 소비 호조", "향후 전망"]
    assert d["sections"][1]["lines"] == ["온라인 매출은 전년 대비 10.4% 증가."]
    src = market.to_source(d, "https://www.stockzone.co.kr/briefing/116")
    assert "[1. 연말 소비 호조]" in src["body"] and "NASDAQ +1.45%" in src["body"]


def test_stock_command_routes_to_market(sent, monkeypatch):
    called = []
    monkeypatch.setattr(commands, "background", lambda name, fn: called.append(name) or True)
    commands._handle_message({"text": "/stock"})
    commands._handle_message({"text": "시황"})
    commands._handle_message({"text": "/collect"})
    assert called == ["시황 카드 만들기", "시황 카드 만들기", "콘텐츠 만들기"]
    assert "[육아 공감썰]" in texts(sent)
    commands._handle_message({"text": "/help"})
    assert "/stock" in texts(sent)


def test_market_collect_skips_seen(monkeypatch):
    from app import market
    from app.common import CHANNELS
    pages = {market.LIST_URL: (FIX / "stockzone_list.html").read_text(encoding="utf-8"),
             market.BASE + "/briefing/116": (FIX / "stockzone_briefing.html").read_text(encoding="utf-8")}
    monkeypatch.setattr(market, "_get", lambda url: pages[url])
    ids, _ = market.collect(CHANNELS["market"])
    assert len(ids) == 1
    ids2, warn = market.collect(CHANNELS["market"])
    assert ids2 == [] and "새 시황" in warn[0]


def test_writer_adds_indices_and_disclaimer(monkeypatch):
    from app import writer
    from app.common import CHANNELS
    script = json.loads((ROOT / "examples" / "sample_market.json").read_text(encoding="utf-8"))
    for k in ("date", "indices"):
        script.pop(k)
    _fake_client(monkeypatch, _FakeResponse(json.dumps(script, ensure_ascii=False)), [])
    monkeypatch.setattr(writer, "review_script", lambda ch, sc: sc)
    idx = [{"name": "DOW", "pct": "+0.10%", "dir": "up"}]
    out = writer.write_script(CHANNELS["market"], {"title": "t", "body": "b", "source_name": "stockzone 마감 시황",
                                                   "indices": idx, "date": "2026-11-30 (월)"})
    assert out["indices"] == idx and out["date"] == "2026-11-30 (월)"
    assert "출처: stockzone" in out["caption"] and out["caption"].rstrip().endswith("책임은 본인에게 있습니다.")


def test_market_template_renders_html():
    from app import renderer
    from app.common import CHANNELS
    script = json.loads((ROOT / "examples" / "sample_market.json").read_text(encoding="utf-8"))
    pages = renderer.render_html(CHANNELS["market"], script)
    assert len(pages) == 7 and "NASDAQ" in pages[0] and "KEYWORD 01" in pages[2] and "투자 권유" in pages[-1]
    assert "1920px" in renderer.render_html(CHANNELS["market"], script, reel=True)[0]
