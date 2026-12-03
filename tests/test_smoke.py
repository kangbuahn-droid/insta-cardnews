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


def test_parenting_channel_loaded():
    from app.common import CHANNELS
    assert list(CHANNELS) == ["parenting"]
    ch = CHANNELS["parenting"]
    assert ch.template == "story" and "reels" in ch.formats and ch.topics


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


def test_help_is_about_shopping_shorts(sent):
    commands._handle_message({"text": "/help"})
    assert "쇼핑쇼츠" in texts(sent) and "/resume" not in texts(sent)


def test_resume_refused_in_delivery_mode(sent):
    commands._handle_message({"text": "/resume"})
    assert "전달 모드" in texts(sent)


def test_voicepin_is_not_swallowed_by_voice(sent, monkeypatch):
    called = []
    monkeypatch.setattr(commands, "voice_sample", lambda pid: called.append(pid))
    commands._handle_message({"text": "/voicepin"})
    assert not called and "고정 배역" in texts(sent)


def test_unknown_short_and_secret_messages(sent, monkeypatch):
    monkeypatch.setattr(commands.xhs, "reply_in_background", lambda text: None)
    commands._handle_message({"text": "/없는명령"})
    commands._handle_message({"text": "안녕"})
    commands._handle_message({"text": "ANTHROPIC_API_KEY=sk-ant-abcdefghijklmnop"})
    t = texts(sent)
    assert "모르는 명령" in t and "샤오홍슈" in t and "토큰·키" in t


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
    # 대본 먼저: 그림 그리기 전에 멈추고 대본만 보낸다
    assert row["status"] == "script_review", row["error"]
    assert "대본" in texts(sent) and "sendMediaGroup" not in [m for m, _ in sent]
    pipeline.produce(pid)  # ✅ 그림 만들기
    row = db.get(pid)
    assert row["status"] == "delivered", row["error"]
    methods = [m for m, _ in sent]
    assert methods.count("sendMediaGroup") == 1 and "sendVideo" in methods
    assert "완성본" in texts(sent) and "캡션" in texts(sent)


def test_script_text_and_buttons(sent, monkeypatch):
    from app import writer
    script = json.loads((ROOT / "examples" / "sample_parenting.json").read_text(encoding="utf-8"))
    t = writer.script_text(script)
    assert "【표지】" in t and "【1장】" in t and "【마무리】" in t and "*" not in t.split("\n")[0]
    monkeypatch.setattr(pipeline.writer, "write_script", lambda ch, src, fb=None: dict(script))
    pid = db.insert_post("parenting", f"b{time.time()}", {"title": "t", "body": "b", "comments": []})
    pipeline.prepare(pid)
    ran = []
    monkeypatch.setattr(commands, "background", lambda name, fn: ran.append(name) or True)
    cb = {"id": "1", "data": f"draw:{pid}", "message": {"message_id": 5}}
    commands._handle_button(cb)
    assert ran == ["그림 만들기"]
    commands._handle_button({**cb, "data": f"fix:{pid}"})
    fix_msg = [k for k in range(1, len(sent) + 1) if db.kv_get(f"fix_msg:{k}") == str(pid)]
    assert fix_msg
    commands._handle_message({"text": "3장 더 웃기게", "reply_to_message": {"message_id": fix_msg[0]}})
    assert ran[-1] == "대본 고치기"


def test_candidates_pick_flow(sent, monkeypatch):
    from app import llm
    from app.common import CHANNELS
    monkeypatch.setattr(llm, "research", lambda *a, **k: ("메모", [{"title": "x", "url": "https://m.blog.naver.com/a"}]))
    cand = {"category": "감동", "title": f"후보{time.time()}", "pitch": "줄거리", "outline": "기획", "inspired_by": "맘카페"}
    seen = []
    monkeypatch.setattr(llm, "ask_json", lambda prompt, schema, **k: seen.append(prompt) or {"candidates": [cand] * 3})
    pipeline.offer_candidates(CHANNELS["parenting"])
    assert "그대로 옮기지 마라" in seen[0] and "메모" in seen[0]
    assert "후보" in texts(sent) and "blog.naver.com" in texts(sent)
    batch = max(int(r["k"].split(":")[1]) for r in _kv_like("cands:%"))
    made = []
    monkeypatch.setattr(pipeline, "prepare", lambda pid: made.append(pid))
    pipeline.pick_candidate(batch, 2)
    assert made and json.loads(db.get(made[0])["source"])["title"] == cand["title"]


def _kv_like(pattern):
    with db.connect() as c:
        return c.execute("SELECT k FROM kv WHERE k LIKE ?", (pattern,)).fetchall()


def test_research_collects_pages(monkeypatch):
    from app import llm
    page = type("R", (), {"url": "https://cafe.example/1", "title": "썰"})()
    blocks = [type("B", (), {"type": "web_search_tool_result", "content": [page]})(),
              type("B", (), {"type": "text", "text": "정리"})()]
    seen = []
    resp = type("Resp", (), {"stop_reason": "end_turn", "content": blocks})()
    _fake_client(monkeypatch, resp, seen)
    text, pages = llm.research("q")
    assert text == "정리" and pages == [{"title": "썰", "url": "https://cafe.example/1"}]
    assert seen[0]["tools"][0]["type"] == "web_search_20260209"


def test_image_styles():
    from app import images
    from app.common import CHANNELS
    ch = CHANNELS["parenting"]
    names = list(images.styles(ch))
    assert names[0] == "기본 카툰" and "연필 스케치" in names
    db.kv_set("image_style:parenting", "연필 스케치")
    assert images.style_name(ch) == "연필 스케치"
    db.kv_set("image_style:parenting", "")
    assert images.style_name(ch) == "기본 카툰"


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


def test_send_art_originals(sent, tmp_path):
    arts = []
    for i in range(12):
        p = tmp_path / f"img{i:02d}.png"
        p.write_bytes(b"png")
        arts.append(p)
    script = {"slides": [{"type": "content", "image_file": str(p)} for p in arts]}
    pipeline._send_art(1, script)
    methods = [m for m, _ in sent]
    assert methods == ["sendMediaGroup", "sendMediaGroup"]


def test_animation_and_aianim_commands(sent, monkeypatch):
    ran = []
    monkeypatch.setattr(commands, "background", lambda name, fn: ran.append(name) or True)
    commands._handle_message({"text": "/anim 3"})
    monkeypatch.setenv("GEMINI_API_KEY", "")
    commands._handle_message({"text": "/aianim 3"})
    assert ran == ["움직이는 그림 영상"] and "GEMINI_API_KEY" in texts(sent)


def test_aivideo_finds_video_anywhere():
    from app import aivideo
    data = {"id": "x", "steps": [{"content": [{"type": "text"}, {"type": "video", "data": "AAA"}]}]}
    assert aivideo._find_video(data)["data"] == "AAA" and aivideo._find_video({"id": "x"}) is None


# ---------- 쇼핑쇼츠 ----------

def _fake_shorts_script(prompt, schema, **k):
    assert k.get("images"), "장면 사진을 같이 보내야 함"
    two = "영상2" in prompt
    return {"hook": {"line1": "아직도 손으로 치워요?", "line2": "이젠 한 번에 끝!"}, "cover": {"video": 1, "t": 1.0},
            "text_frames": [{"video": 1, "t": 2.5}],
            "segments": [{"video": 1, "start": 0, "end": 3}, {"video": 2, "start": 1, "end": 4}] if two else [],
            "lines": [{"text": "이거 쓰고 (웃음) 남편이 청소 담당 됐어요", "emphasis": "청소 담당", "video": 1, "at": 0},
                      {"text": "부스러기도 한 번에", "emphasis": "없는말", "video": 2 if two else 1, "at": 1},
                      {"text": "링크 궁금하면 댓글에 먼지 남겨주세요", "emphasis": "", "video": 1, "at": 3}],
            "comment_word": "먼지", "shorts_title": "제목",
            "posts": [{"platform": p, "hook": "❄️아직도 손으로 치우세요?", "empathy": "부스러기 보면 한숨 나오죠?", "solution": "이제 한 번에 끝!",
                          "product": "🧹 무선 미니 청소기", "features": ["✓ 한 손으로 슥", "가벼운 무게"],
                          "recommend": "아이 키우는 집이라면 꼭🙌", "hashtags": tags}
                      for p, tags in (("instagram", ["청소", "#살림"]), ("facebook", ["#살림"]), ("tiktok", ["#추천"]), ("youtube", ["#청소기", "#Shorts"]))]}


@pytest.fixture
def small_video(tmp_path):
    import shutil
    import subprocess
    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg 없음")
    p = tmp_path / "src.mp4"
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=s=320x240:r=15:d=4",
                    "-pix_fmt", "yuv420p", str(p)], check=True)
    return p


def test_shopping_shorts_flow(sent, monkeypatch, small_video):
    import shutil

    import numpy as np

    from app import llm, shorts
    monkeypatch.setattr(shorts, "download", lambda fid, out: shutil.copy(small_video, out) and out)
    monkeypatch.setattr(llm, "ask_json", _fake_shorts_script)
    ran = []
    monkeypatch.setattr(commands, "background", lambda name, fn: ran.append(name) or fn() or True)
    commands._handle_message({"video": {"file_id": "F1", "file_unique_id": f"u{time.time()}", "file_size": 1000},
                              "caption": "무선 미니 청소기\n한 손으로 쓰는 게 장점\n430번"})
    pid = max(r["id"] for r in db.by_status("script_review", shorts.CHANNEL))
    script = json.loads(db.get(pid)["script"])
    # 괄호 지문·잘못된 강조·범위 밖 시각을 정리하고, 글자 박힌 2.5초 장면 앞뒤를 잘라낸다
    assert script["lines"][0] == {**script["lines"][0], "text": "아직도 손으로 치워요? 이젠 한 번에 끝!", "hook": True}  # 후킹 문구를 먼저 읽는다
    assert script["lines"][1]["text"] == "이거 쓰고 남편이 청소 담당 됐어요" and script["lines"][1]["speaker"] == "내레이터"
    assert script["lines"][2]["emphasis"] == "" and script["lines"][2]["at"] == 1
    # 영상 1개(35초 이하)는 원본 그대로, 글자 구간(2~3초)만 빠진다. 마지막 멘트는 프로그램이 붙인 고정 문구
    assert [(s["start"], s["end"]) for s in script["segments"]] == [(0.0, 1.85), (3.15, 4.0)]
    assert len(script["lines"]) == 4 and script["lines"][-1]["text"] == "궁금하면 고정 댓글이랑 프로필 링크 확인해 보세요!"
    assert script["posts"]["instagram"]["hashtags"] == ["#청소", "#살림"]
    assert "1.9~3.1초" in texts(sent) or "1.8~3.1초" in texts(sent) and "쇼츠 대본" in texts(sent)
    # ✅ 영상 만들기
    monkeypatch.setattr(shorts.voice, "available", lambda: True)
    monkeypatch.setattr(shorts, "voice_clips", lambda sc: ([np.zeros(shorts.SR, dtype=np.float32)] * len(sc["lines"]), "내레이터: A"))
    commands._handle_button({"id": "1", "data": f"smake:{pid}", "message": {"message_id": 9}})
    row = db.get(pid)
    assert row["status"] == "delivered", row["error"]
    made = shorts.probe(Path(row["video"]))
    assert made["width"] == 1080 and 2.3 < made["duration"] < 2.6  # 1.85 + 0.85 - 화면 전환 0.25(끝 장면 멈춤 없음)
    assert "sendVideo" in [m for m, _ in sent] and "#청소 #살림" in texts(sent)
    t = texts(sent)
    assert "틱톡" in t and "페이스북" in t and t.count("쿠팡 파트너스 활동의 일환으로") == 5 and t.count("고정 댓글의 링크를 확인해 주세요!") == 4 and "댓글에 '" not in t
    assert "sendDocument" in [m for m, _ in sent] and "커버 이미지" in t and "첫 화면 문구: 아직도 손으로 치워요?" in t
    assert "유튜브 쇼츠 제목 (길게 눌러 복사)\n\n제목 #shorts" in t and "#Shorts" not in t
    assert "고정 댓글의 링크를 확인해 주세요!" in t and "채널 프로필 링크 👉 430번 검색!" in t and "#shorts #청소기" in t
    assert "🛒 🧹 무선 미니 청소기 구매 링크 👇\n(여기에 쿠팡 파트너스 링크 붙여넣기)" in t
    assert t.count("👉 430번 검색!") == 4 and "🧹 무선 미니 청소기\n✓ 한 손으로 슥\n✓ 가벼운 무게" in t
    assert json.loads(db.get(pid)["source"])["notes"] == "한 손으로 쓰는 게 장점"
    assert "🎵 배경음악: 밝고 경쾌한 팝" in t and json.loads(db.get(pid)["script"])["music_seed"]
    marks = []
    monkeypatch.setattr(shorts, "_buttons", lambda *rows: marks.append(rows) or {})
    # 🔇 원본 소리 빼고 다시 → 완성본에 표시, 다음엔 🔊 버튼
    commands._handle_button({"id": "2", "data": f"smute:{pid}", "message": {"message_id": 10}})
    row = db.get(pid)
    assert row["status"] == "delivered" and json.loads(row["script"])["mute"] is True
    assert "원본 소리 없음" in texts(sent) and f"sunmute:{pid}" in json.dumps(marks, ensure_ascii=False)


def test_album_of_videos_is_edited_together(sent, monkeypatch, small_video):
    import shutil

    import numpy as np

    from app import llm, shorts
    monkeypatch.setattr(shorts, "download", lambda fid, out: shutil.copy(small_video, out) and out)
    monkeypatch.setattr(llm, "ask_json", _fake_shorts_script)
    monkeypatch.setattr(commands, "background", lambda name, fn: fn() or True)
    for i, cap in enumerate(["", "텀블러", ""]):
        commands._handle_message({"video": {"file_id": f"A{i}", "file_size": 10}, "media_group_id": "g1", "caption": cap})
    assert not [m for m, _ in sent]  # 모으는 중에는 아무것도 안 함
    commands.flush_albums(force=True)
    pid = max(r["id"] for r in db.by_status("script_review", shorts.CHANNEL))
    script = json.loads(db.get(pid)["script"])
    assert len(json.loads(db.get(pid)["source"])["videos"]) == 3
    assert [(s["video"], s["start"], s["end"]) for s in script["segments"]] == [(0, 0.0, 1.85), (1, 1.0, 4.0)]
    assert script["lines"][2]["out_at"] == 1.6 and "영상2 1.0~4.0초" in texts(sent)
    monkeypatch.setattr(shorts.voice, "available", lambda: True)
    monkeypatch.setattr(shorts, "voice_clips", lambda sc: ([np.zeros(shorts.SR // 2, dtype=np.float32)] * len(sc["lines"]), ""))
    shorts.produce(pid)
    row = db.get(pid)
    assert row["status"] == "delivered", row["error"]
    assert 4.4 < shorts.probe(Path(row["video"]))["duration"] < 5.2  # 1.85초 + 3초 - 전환 0.25초


def test_handle_and_linkno(sent, monkeypatch):
    from app import shorts
    assert shorts.handle() == "@monbang_gu"  # 기본 계정
    commands._handle_message({"text": "/handle @my_shop"})
    assert shorts.handle() == "@my_shop"
    pid = db.insert_post(shorts.CHANNEL, f"ln{time.time()}", {"product": "x"})
    db.update(pid, script={"comment_word": "먼지", "posts": {"instagram": {"hook": "후킹", "hashtags": []}}})
    commands._handle_message({"text": f"/linkno {pid} 77번"})
    t = texts(sent)
    assert "👉 77번 검색!" in t and "@my_shop" in t
    assert shorts.split_notes("장점 하나\n번호 430\n가벼움") == ("장점 하나\n가벼움", "430")
    db.kv_set("shorts_handle", "")


def test_video_without_caption_asks_product(sent, monkeypatch):
    from app import shorts
    ran = []
    monkeypatch.setattr(commands, "background", lambda name, fn: ran.append(name) or True)
    commands._handle_message({"document": {"file_id": "F2", "mime_type": "video/mp4", "file_size": 10}})
    assert "물품" in texts(sent) and not ran
    commands._handle_message({"text": "접이식 빨래 건조대"})
    assert ran == ["쇼츠 대본"]
    row = db.get(max(r["id"] for r in db.by_status("new", shorts.CHANNEL)))
    assert json.loads(row["source"])["product"] == "접이식 빨래 건조대"
    commands._handle_message({"video": {"file_id": "F3", "file_size": 300 * 1024 * 1024}, "caption": "x"})
    assert "너무 커요" in texts(sent)


def test_cut_ranges_and_timeline():
    from app import shorts
    cuts = [(2.85, 5.15), (8.85, 10.0)]
    assert abs(shorts.kept_length(10.0, cuts) - 6.55) < 1e-6
    assert shorts.subtract(0, 10, cuts) == [(0, 2.85), (5.15, 8.85)]
    segs = [{"video": 0, "start": 0, "end": 3}, {"video": 1, "start": 2, "end": 6}]
    assert shorts.to_out(1, 3.0, segs) == 3.75 and shorts.to_out(1, 0.5, segs) == 2.75 and shorts.to_out(0, 5, segs) is None
    assert shorts.seg_total(segs) == 6.75 and shorts.seg_total(segs[:1]) == 3
    assert shorts._merge_touching([{"video": 0, "start": 0, "end": 2}, {"video": 0, "start": 2.02, "end": 4}]) == [{"video": 0, "start": 0, "end": 4}]
    assert len(shorts._join_segments([3, 4, 2])) == 4 and "offset=6.500" in shorts._join_segments([3, 4, 2])[2]
    import numpy as np
    script = {"lines": [{"text": "a", "out_at": 0}, {"text": "b", "out_at": 1}, {"text": "c", "out_at": 4}, {"text": "d", "cta": True}],
              "kept": 12.0}
    clips = [np.zeros(shorts.SR * 2, dtype=np.float32)] * 4
    starts, timings, total = shorts.plan_timeline(script, clips)
    assert starts[1] >= starts[0] + 2 and abs(starts[2] - 4.35) < 0.01 and abs(starts[3] - 9.2) < 0.01 and total == 12.0
    # 화면 대부분에 글자가 있으면 자르지 않는다. 35초 넘는 영상 1개는 AI가 고른 구간만, 너무 길면 뒤를 자른다
    vids = [{"duration": 4.0, "step": 1.0}]
    s = shorts.normalize({"text_frames": [{"video": 1, "t": t} for t in (0.5, 1.5, 2.5, 3.5)], "segments": [],
                          "lines": [{"text": "x", "emphasis": "", "video": 1, "at": 0}]}, vids)
    assert s["segments"] == [{"video": 0, "start": 0.0, "end": 4.0}] and s["cut_notes"]
    s = shorts.normalize({"text_frames": [], "segments": [{"video": 1, "start": 10, "end": 70}],
                          "lines": [{"text": "x", "emphasis": "", "video": 1, "at": 12}]}, [{"duration": 80.0, "step": 2.0}])
    assert s["segments"] == [{"video": 0, "start": 10.0, "end": 48.0}] and s["lines"][0]["out_at"] == 2.0
    assert s["lines"][-1]["cta"] and "고정 댓글" in s["lines"][-1]["text"]


def test_small_subtitles_are_blurred_not_cut(tmp_path, small_video, monkeypatch):
    import numpy as np

    from app import shorts
    vids = [{"duration": 4.0, "step": 1.0}]
    frames = [{"video": 1, "t": 1.5, "x": 0.1, "y": 0.8, "w": 0.8, "h": 0.1},
              {"video": 1, "t": 2.5, "x": 0.2, "y": 0.75, "w": 0.6, "h": 0.12}]
    # 기본: 작은 자막은 흐리지도 자르지도 않고 그대로
    s = shorts.normalize({"text_frames": frames, "segments": [],
                          "lines": [{"text": "x", "emphasis": "", "video": 1, "at": 0}]}, vids)
    assert s["segments"] == [{"video": 0, "start": 0.0, "end": 4.0}] and not s["text_cuts"] and not s["text_blurs"]
    assert "흐리게" not in shorts.script_text({**s, "top_title": "", "videos": vids})
    monkeypatch.setenv("SHORTS_BLUR_TEXT", "1")
    s = shorts.normalize({"text_frames": frames, "segments": [],
                          "lines": [{"text": "x", "emphasis": "", "video": 1, "at": 0}]}, vids)
    assert s["segments"] == [{"video": 0, "start": 0.0, "end": 4.0}] and not s["text_cuts"]
    (r,) = s["text_blurs"]["0"]
    assert r[0] == 0.85 and r[1] == 3.15 and abs(r[2] - 0.08) < 1e-6 and abs(r[3] - 0.73) < 1e-6
    assert "흐리게" in shorts.script_text({**s, "top_title": "", "videos": vids})
    shorts.work_dir(9999)
    out = shorts.render(9999, s, [np.zeros(shorts.SR, dtype=np.float32)] * 2, [small_video])
    assert abs(shorts.probe(out)["duration"] - 4.0) < 0.2


def test_shorts_subtitles(tmp_path):
    from app import shorts
    assert all(len(c) <= 30 for c in shorts.chunks("청소기 꺼내기 귀찮을 때, 이거 하나면 손에 들고 바로 끝나요 진짜로 정말 편해요"))
    script = {"top_title": "위\n제목", "lines": [{"speaker": "내레이터", "text": "바로 끝", "emphasis": "끝"},
                                               {"speaker": "아이", "text": "엄마 이거 뭐야", "emphasis": ""}]}
    t = shorts.build_ass(script, [(0, 1), (1, 2)], 2.0, tmp_path / "s.ass").read_text(encoding="utf-8")
    assert "Top,,0,0,0,,위\\N제목" in t and "Ad,,0,0,0,,광고" in t and "\\c&H00F0FF&}끝" in t and "Who,,0,0,0,,아이" in t


def test_narration_fits_video_end():
    """말이 영상보다 길면 빠르게 → 그래도 길면 중간 줄을 빼서, 영상 끝 약 1초 전에 끝난다."""
    import shutil
    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg 없음")
    from app import shorts
    import numpy as np
    lines = [{"text": t, "out_at": 0} for t in "abcd"] + [{"text": "cta", "cta": True}]
    clips = [np.zeros(shorts.SR * 2, dtype=np.float32)] * 5
    # 2초짜리 5줄 ≈ 10.6초. 12초 영상이면 그대로.
    s, c, note = shorts.fit_clips({"lines": lines, "kept": 12.0}, clips)
    assert len(c) == 5 and note == ""
    # 10초 영상: 1.25배 이내로 빠르게만
    s, c, note = shorts.fit_clips({"lines": lines, "kept": 10.0}, clips)
    assert len(c) == 5 and "빠르게" in note
    # 6초 영상: 빠르게 + 중간 줄 빼기, 첫 줄과 마지막 멘트는 남김
    s, c, note = shorts.fit_clips({"lines": lines, "kept": 6.0}, clips)
    assert s["lines"][0]["text"] == "a" and s["lines"][-1].get("cta") and "뺀 줄" in note
    need = sum(len(x) for x in c) / shorts.SR + shorts.GAP * (len(c) - 1)
    assert need <= 6.0 - shorts.END_MARGIN
    starts, timings, total = shorts.plan_timeline({**s, "kept": 6.0}, c)
    assert total == 6.0 and starts[-1] + len(c[-1]) / shorts.SR <= 6.0 - shorts.END_MARGIN + 0.01 and timings[-1][1] <= 6.0


def test_ask_json_falls_back_when_grammar_too_large(monkeypatch):
    """구조화 출력 문법이 너무 크다는 400 이 오면 스키마를 글로 주고 다시 묻는다."""
    import anthropic
    import httpx
    from types import SimpleNamespace
    from app import llm
    calls = []

    def create(**kw):
        calls.append(kw)
        if "format" in kw["output_config"]:
            req = httpx.Request("POST", "https://x")
            raise anthropic.BadRequestError("The compiled grammar is too large", response=httpx.Response(400, request=req), body=None)
        return SimpleNamespace(stop_reason="end_turn", content=[SimpleNamespace(type="text", text='답: {"a": 1}')])
    fake = SimpleNamespace(beta=SimpleNamespace(messages=SimpleNamespace(create=create)))
    monkeypatch.setattr(llm, "client", lambda: fake)
    assert llm.ask_json("질문", {"type": "object"}) == {"a": 1}
    assert len(calls) == 2 and "JSON 스키마" in calls[1]["messages"][0]["content"]


def test_plain_text_gives_xiaohongshu_search_terms(sent, monkeypatch):
    """영상 없이 상품 제목만 보내면 샤오홍슈 중국어 검색어를 답한다."""
    from app import xhs
    asked = []

    def fake(prompt, schema, **kw):
        asked.append(prompt)
        return {"items": [{"product_ko": "무선 미니 청소기", "main": {"zh": "无线小吸尘器", "ko": "무선 작은 청소기"},
                           "alternatives": [{"zh": "桌面吸尘器", "ko": "책상 청소기"}], "tip": "车载 를 붙여 보세요"}]}
    monkeypatch.setattr(xhs.llm, "ask_json", fake)
    monkeypatch.setattr(xhs, "reply_in_background", xhs.reply)  # 시험에선 바로 실행
    db.kv_set("shorts_pending", "")
    commands._handle_message({"text": "[국내배송] 홈플 무선 미니 청소기 핸디형 1+1"})
    t = texts(sent)
    assert "⭐ 无线小吸尘器  (무선 작은 청소기)" in t and "· 桌面吸尘器" in t and "💡" in t
    assert "1+1" in asked[0]
    commands._handle_message({"text": "/cn"})
    assert "상품 제목을 같이 보내 주세요" in texts(sent)
    commands._handle_message({"text": "/cn 차량용 컵홀더"})
    assert "차량용 컵홀더" in asked[-1]


def test_links_are_found_in_share_text():
    from app import links
    share = "7.43 复制打开抖音，看看【小家电的作品】懒人神器 https://v.douyin.com/iAbC123/ xYz:/ 02/14"
    assert links.find_links(share) == ["https://v.douyin.com/iAbC123/"]
    urls, rest = links.split_text(share + "\n무선 미니 청소기\n430")
    assert urls == ["https://v.douyin.com/iAbC123/"] and rest == "무선 미니 청소기\n430"
    assert links.find_links("그냥 https://example.com 글") == []
    assert links._find_play_urls({"a": [{"video": {"play_addr": {"url_list": ["https://x/playwm/?id=1"]}}}]}) == ["https://x/playwm/?id=1"]


def test_video_link_becomes_shorts(sent, monkeypatch, small_video):
    import shutil

    from app import shorts
    got = []
    monkeypatch.setattr(shorts.links, "fetch", lambda url, out: got.append(url) or shutil.copy(small_video, out))
    monkeypatch.setattr(shorts.llm, "ask_json", _fake_shorts_script)
    monkeypatch.setattr(commands, "background", lambda name, fn: fn() or True)
    commands._handle_message({"text": "复制打开抖音 https://v.douyin.com/iAbC123/\n무선 미니 청소기\n430"})
    pid = max(r["id"] for r in db.by_status("script_review", shorts.CHANNEL))
    src = json.loads(db.get(pid)["source"])
    assert src["videos"] == [{"url": "https://v.douyin.com/iAbC123/"}] and src["product"] == "무선 미니 청소기" and src["link_no"] == "430"
    assert got == ["https://v.douyin.com/iAbC123/"] and db.get(pid)["status"] == "script_review"
    assert "링크에서 영상을 내려받고" in texts(sent)
    # 물품명 없이 링크만 → 이름을 물어봄
    commands._handle_message({"text": "https://www.xiaohongshu.com/explore/abc123"})
    assert "영상 링크 1개 받았어요" in texts(sent)
    db.kv_set("shorts_pending", "")


def test_product_photo_gives_search_terms(sent, monkeypatch):
    from app import xhs
    seen = {}

    def fake(prompt, schema, **kw):
        seen["images"] = kw.get("images")
        return {"items": [{"product_ko": "실리콘 냄비 받침", "main": {"zh": "硅胶隔热垫", "ko": "실리콘 단열 패드"},
                           "alternatives": [], "tip": ""}]}
    monkeypatch.setattr(xhs.llm, "ask_json", fake)
    monkeypatch.setattr(xhs, "_photo_bytes", lambda fid: b"jpg-" + fid.encode())
    monkeypatch.setattr(xhs, "reply_in_background", xhs.reply)
    commands._handle_message({"photo": [{"file_id": "small"}, {"file_id": "big"}], "caption": ""})
    t = texts(sent)
    assert "더우인·샤오홍슈 검색어" in t and "⭐ 硅胶隔热垫" in t and "링크를 여기에 붙여넣어" in t
    assert seen["images"] == [("[상품 사진 1]", b"jpg-big")]
    # 앨범(사진 2장)은 모아서 한 번에
    commands._handle_message({"photo": [{"file_id": "p1"}], "media_group_id": "g9"})
    commands._handle_message({"photo": [{"file_id": "p2"}], "media_group_id": "g9"})
    commands.flush_albums(force=True)
    assert len(seen["images"]) == 2


def test_hook_is_read_then_disappears(tmp_path):
    from app import shorts
    import numpy as np
    assert shorts._say("🧽아직도 손으로 닦아요??") == "아직도 손으로 닦아요?"
    script = {"hook": {"line1": "아직도 닦아요?", "line2": "이거면 끝"},
              "lines": [{"speaker": shorts.NARRATOR, "text": "아직도 닦아요? 이거면 끝", "emphasis": "", "hook": True},
                        {"speaker": shorts.NARRATOR, "text": "둘째 줄", "emphasis": ""},
                        {"speaker": shorts.NARRATOR, "text": "셋째 줄", "emphasis": ""},
                        {"speaker": shorts.NARRATOR, "text": "끝 멘트", "emphasis": "", "cta": True}], "kept": 10.0}
    ass = shorts.build_ass(script, [(0.05, 2.0), (2.2, 4.0), (4.2, 6), (7, 9)], 10.0, tmp_path / "s.ass").read_text()
    assert "0:00:02.15,Hook1" in ass and "0:00:02.15,Hook2" in ass  # 읽고 나면 사라진다
    assert "Sub,,0,0,0,,{\\fscx88\\fscy88\\t(0,90,\\fscx100\\fscy100)}아직도" not in ass  # 아래 자막은 안 띄움
    assert "Style: Sub" in ass and ",3,13,0,2" not in ass  # 자막 배경 상자 없음
    clips = [np.zeros(shorts.SR * 4, dtype=np.float32)] * 4
    if not __import__("shutil").which("ffmpeg"):
        return
    out, _, _ = shorts.fit_clips(script, clips)
    assert out["lines"][0].get("hook") and out["lines"][-1].get("cta")
