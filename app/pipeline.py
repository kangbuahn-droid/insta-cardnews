"""단계를 엮는다: 접수 → 작성 → 렌더 → 검수 → 예약 게시."""
from __future__ import annotations

import json
import os
import re
import threading
import traceback
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from . import maintenance, voice, youtube, collector, db, images as imagegen, ingest, instagram, performance, planner, reels, renderer, storage, telegram, writer
from .config import DATA_DIR, TZ, Channel, load_channels

CHANNELS: dict[str, Channel] = load_channels()
_work_lock = threading.Lock()  # 오래 걸리는 작업(/collect, /tip)은 한 번에 하나씩, 뒤에서 돌린다


BUSY_FILE = DATA_DIR / "busy"  # 작업 중 표시. 자동 업데이트는 이 파일이 있으면 재시작을 미룬다.


def _background(name: str, fn) -> bool:
    """fn 을 뒤에서 실행. 이미 다른 작업 중이면 False."""
    if not _work_lock.acquire(blocking=False):
        return False

    def run():
        try:
            BUSY_FILE.write_text(name)
        except Exception:
            pass
        try:
            fn()
        except Exception as e:
            traceback.print_exc()
            _notify(f"{name} 중 오류: {e}")
        finally:
            BUSY_FILE.unlink(missing_ok=True)
            _work_lock.release()

    threading.Thread(target=run, daemon=True).start()
    return True


def _notify(text: str) -> None:
    try:
        telegram.send_text(text)
    except Exception as e:
        print(f"[notify] {e}\n{text}")


# ---------- 작성 + 렌더 + 검수 요청 ----------

def auto_mode(channel: Channel) -> bool:
    """자동 게시 여부. 텔레그램 /auto on|off 가 우선, 없으면 .env AUTO_APPROVE(기본 on)."""
    v = db.kv_get(f"auto:{channel.name}")
    if v is None:
        v = os.getenv("AUTO_APPROVE", "on")
    return v.strip().lower() in ("1", "on", "true", "yes")


def next_slot(channel: Channel, now: datetime | None = None) -> str:
    now = now or datetime.now(ZoneInfo(TZ))
    queued = len(db.by_status("approved", channel.name))  # 이 글 앞에 기다리는 글 수(자기 포함)
    slots = sorted(channel.schedule)
    day, found = 0, 0
    while day < 30:
        for slot in slots:
            hh, mm = map(int, slot.split(":"))
            t = (now + timedelta(days=day)).replace(hour=hh, minute=mm, second=0, microsecond=0)
            if t < now:
                continue
            found += 1
            if found >= max(queued, 1):
                label = "오늘" if day == 0 else "내일" if day == 1 else f"{t:%m/%d}"
                return f"{label} {slot} 게시 예정"
        day += 1
    return "다음 게시 시간에 게시"


def prepare(post_id: int, feedback: str | None = None) -> None:
    row = db.get(post_id)
    channel = CHANNELS[row["channel"]]
    try:
        script = writer.write_script(channel, json.loads(row["source"]), feedback)
        db.update(post_id, script=script, status="written", error=None)
        if script.get("review_fixes"):
            _notify(f"#{post_id} 대본 검토 완료, {len(script['review_fixes'])}곳 고쳤어요:\n" +
                    "\n".join(f"· {x}" for x in script["review_fixes"][:5]))
        art_warnings = imagegen.for_script(channel, script, renderer.out_dir(channel, post_id) / "art")
        if art_warnings:
            _notify(f"#{post_id} 그림 일부를 못 만들어서 디자인만으로 채웠어요:\n" + "\n".join(art_warnings[:3]))
        db.update(post_id, script=script)
        images = renderer.render(channel, script, post_id)
        db.update(post_id, images=[str(p) for p in images], status="rendered")
        video, video_note = None, ""
        if "reels" in channel.formats:
            try:
                mood = script.get("mood", "calm")
                frames = renderer.render(channel, script, post_id, reel=True) if renderer.supports_reel(channel) else images
                clips, voice_note = None, ""
                if channel.extra.get("voice"):
                    if not voice.available():
                        voice_note = "목소리 없음: 서버 .env 에 TYPECAST_API_KEY 가 없어요"
                    else:
                        try:
                            clips, voice_note = voice.make_clips(script)
                            db.update(post_id, script=script)  # 배역 기록(/voicepin 용)
                        except Exception as e:
                            voice_note = f"목소리 실패(음악만): {e}"
                            _notify(f"#{post_id} 목소리 만들기 실패(음악만 넣음): {e}")
                video, music = reels.make_video(channel, frames, mood, images[0].parent / "reels.mp4", voice_clips=clips)
                db.update(post_id, video=str(video), video_url=None)
                music_name = ("자동 작곡" if music.name.startswith("music-") else music.name) if music else "없음"
                video_note = f"(분위기: {mood}, 음악: {music_name})" + (f"\n목소리: {voice_note}" if voice_note else "")
            except Exception as e:
                traceback.print_exc()
                _notify(f"#{post_id} 릴스 영상 생성 실패(캐러셀만 진행): {e}")
        problems = list(art_warnings)
        if "reels" in channel.formats and not video:
            problems.append("릴스 영상 없음")
        caption = writer.full_caption(script)
        if delivery_only():  # 텔레그램으로 완성본만 보내고, 게시는 사용자가 직접
            title = youtube.shorts_meta(script)["title"] if video else ""
            msg_id = telegram.send_package(post_id, channel.display_name, images, caption, video, title, problems)
            db.update(post_id, status="delivered", review_message_id=msg_id)
        elif not channel.review:
            db.update(post_id, status="approved")
        elif auto_mode(channel) and not problems:
            db.update(post_id, status="approved")
            msg_id = telegram.send_review(post_id, channel.display_name, images, caption, video, video_note,
                                          auto_note=next_slot(channel))
            db.update(post_id, review_message_id=msg_id)
        else:
            if auto_mode(channel):
                _notify(f"#{post_id} 문제가 있어서 자동 게시하지 않고 검수로 넘겼어요: {', '.join(problems)}")
            msg_id = telegram.send_review(post_id, channel.display_name, images, caption, video, video_note)
            db.update(post_id, status="pending_review", review_message_id=msg_id)
        print(f"[prepare] #{post_id} 완료")
    except Exception as e:
        traceback.print_exc()
        db.update(post_id, status="failed", error=str(e))
        _notify(f"#{post_id} 카드 생성 실패: {e}")


def run_collect(channel: Channel, k: int | None = None) -> None:
    try:
        if channel.sources:
            ids, warnings = collector.collect(channel, k)
        else:
            ids, warnings = planner.plan(channel, k)
    except Exception as e:
        traceback.print_exc()
        _notify(f"[{channel.display_name}] 자동 수집 실패: {e}")
        return
    what = "기사" if channel.sources else "주제"
    msg = f"[{channel.display_name}] {what} {len(ids)}개 준비, 카드 만드는 중"
    if warnings:
        msg += "\n" + "\n".join(f"- {w}" for w in warnings[:5])
    _notify(msg)


def collect_due(now: datetime | None = None) -> None:
    now = now or datetime.now(ZoneInfo(TZ))
    for channel in CHANNELS.values():
        if (channel.sources or channel.topics) and collector.due(channel, now):
            run_collect(channel)


def scheduled_work() -> None:
    """메인 루프에서 1분마다: 수집 시간이 됐으면 수집하고 새 글 카드 만들기. /collect 작업 중이면 건너뜀."""
    if not _work_lock.acquire(blocking=False):
        return
    try:
        collect_due()
        prepare_new()
    finally:
        _work_lock.release()


def prepare_new() -> None:
    for name in CHANNELS:
        ingest.scan(name)
    for row in db.by_status("new"):
        prepare(row["id"])


# ---------- 게시 ----------

_publish_lock = threading.Lock()  # 같은 글이 두 번 올라가지 않게 게시는 한 번에 하나씩


def delivery_only() -> bool:
    """텔레그램 전달 모드(2026-12-01 사용자 결정): 인스타·유튜브에 자동으로 올리지 않고 완성본만 텔레그램으로 보낸다.
    .env 에 DELIVERY_ONLY=off 를 넣어야만 자동 게시 기능이 다시 살아난다."""
    return (os.getenv("DELIVERY_ONLY") or "on").lower() != "off"


def posting_paused() -> bool:
    """게시 전체 멈춤. 전달 모드면 항상 멈춤. 아니면 /pause · /resume."""
    return delivery_only() or (db.kv_get("posting_paused") or "1") == "1"


def publish(post_id: int) -> None:
    if posting_paused():
        _notify(f"#{post_id} 게시는 지금 멈춰 있어서 올리지 않았어요. 다시 켜려면 /resume")
        return
    with _publish_lock:
        _publish(post_id)


def _publish(post_id: int) -> None:
    row = db.get(post_id)
    channel = CHANNELS[row["channel"]]
    _yt_enqueue(post_id)  # 유튜브 쇼츠도 같은 시간에 올린다(인스타가 막혀도 유튜브는 따로 진행)
    try:
        script = json.loads(row["script"])
        urls = json.loads(row["image_urls"]) if row["image_urls"] else None
        if not urls:
            urls = storage.upload([Path(p) for p in json.loads(row["images"])], f"{channel.name}/{post_id}")
            db.update(post_id, image_urls=urls)
        caption = writer.full_caption(script)
        done = []
        if "carousel" in channel.formats and not row["ig_media_id"]:
            media_id = instagram.publish_carousel(channel, urls, caption)
            db.update(post_id, ig_media_id=media_id)
            done.append("캐러셀")
        if "reels" in channel.formats and row["video"] and not row["reels_media_id"]:
            video_url = row["video_url"] or storage.upload([Path(row["video"])], f"{channel.name}/{post_id}")[0]
            db.update(post_id, video_url=video_url)
            reels_id = instagram.publish_reels(channel, video_url, caption)
            db.update(post_id, reels_media_id=reels_id)
            done.append("릴스")
        db.update(post_id, status="published", published_at=db.now())
        _notify(f"#{post_id} 게시 완료 ({channel.display_name}: {', '.join(done) or '이미 게시됨'})")
    except instagram.RateLimited as e:
        # 한도 초과는 기다리면 풀린다. 승인 상태로 두고 1시간 뒤 자동으로 다시 올린다.
        db.update(post_id, status="approved", error=str(e))
        db.kv_set("retry_post", str(post_id))
        _notify(f"#{post_id} 인스타 호출 한도에 걸렸어요(잠시 너무 많이 요청함). "
                "1시간 뒤 자동으로 다시 올릴게요. 직접 하실 건 없어요.")
    except Exception as e:
        traceback.print_exc()
        db.update(post_id, status="failed", error=str(e))
        _notify(f"#{post_id} 게시 실패: {e}\n다시 시도하려면 /retry {post_id}")


def publish_due(now: datetime | None = None) -> None:
    """각 채널의 게시 시간이 되면 승인된 글 중 가장 오래된 것을 하나 올린다."""
    now = now or datetime.now(ZoneInfo(TZ))
    for name, channel in CHANNELS.items():
        for slot in channel.schedule:
            hh, mm = map(int, slot.split(":"))
            slot_time = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
            # 게시 시간이 지났고 15분 이내이며, 오늘 이 슬롯을 아직 안 썼을 때
            if not (slot_time <= now < slot_time + timedelta(minutes=15)):
                continue
            key = f"slot:{name}:{slot_time.date()}:{slot}"
            if db.kv_get(key) or instagram.rate_limited_now() or posting_paused():
                continue
            db.kv_set(key, "1")
            queue = db.by_status("approved", name)
            if queue:
                publish(queue[0]["id"])
            elif channel.collect_at:  # 직접 요청해서 만드는 채널은 빈 시간대를 알리지 않음
                _notify(f"[{channel.display_name}] {slot} 게시 시간인데 승인된 글이 없어요. 글을 보내주세요.")


# ---------- 유튜브 쇼츠 자동 게시 ----------
_yt_lock = threading.Lock()


def yt_auto() -> bool:
    return youtube.connected() and (db.kv_get("yt_auto") or os.getenv("YT_AUTO", "on")).lower() != "off"


def _yt_queue() -> list[int]:
    return [int(x) for x in (db.kv_get("yt_queue") or "").split(",") if x.isdigit()]


def _yt_enqueue(post_id: int) -> None:
    row = db.get(post_id)
    if not yt_auto() or not row or not row["video"] or row["youtube_url"]:
        return
    q = _yt_queue()
    if post_id not in q:
        db.kv_set("yt_queue", ",".join(map(str, q + [post_id])))


def youtube_due() -> None:
    """대기열의 쇼츠를 하나씩 올린다. 실패하면 1시간 뒤 다시(최대 3번)."""
    q = _yt_queue()
    if not q or not yt_auto() or _yt_lock.locked() or posting_paused():
        return
    pid = q[0]
    wait = db.kv_get(f"yt_wait:{pid}")
    if wait and wait > db.now():
        return

    def job():
        with _yt_lock:
            row = db.get(pid)
            rest = ",".join(map(str, [x for x in _yt_queue() if x != pid]))
            if not row or row["youtube_url"] or not row["video"] or not Path(row["video"]).exists():
                db.kv_set("yt_queue", rest)
                return
            try:
                url = youtube.upload(Path(row["video"]), youtube.shorts_meta(json.loads(row["script"])))
                db.update(pid, youtube_url=url)
                db.kv_set("yt_queue", rest)
                _notify(f"#{pid} 유튜브 쇼츠 자동 게시 완료 ▶️ {url}")
            except Exception as e:
                tries = int(db.kv_get(f"yt_tries:{pid}") or 0) + 1
                db.kv_set(f"yt_tries:{pid}", str(tries))
                if tries >= 3:
                    db.kv_set("yt_queue", rest)
                    _notify(f"#{pid} 유튜브 쇼츠 자동 게시를 3번 실패해서 멈췄어요: {e}\n"
                            "미리보기의 '▶️ 유튜브 쇼츠 업로드' 버튼으로 다시 올릴 수 있어요.")
                else:
                    db.kv_set(f"yt_wait:{pid}", (datetime.now() + timedelta(hours=1)).isoformat(timespec="seconds"))
                    _notify(f"#{pid} 유튜브 쇼츠 업로드 실패, 1시간 뒤 다시 할게요: {e}")
    threading.Thread(target=job, daemon=True).start()


def performance_due() -> None:
    youtube_due()
    try:
        maintenance.daily_due(CHANNELS, _notify)  # 하루 한 번: 상태 알림·파일 정리·백업
    except Exception as e:
        traceback.print_exc()
        _notify(f"매일 점검 중 오류: {e}")
    performance.weekly_due(CHANNELS, _notify)
    # 호출 한도로 미뤄 둔 게시가 있으면, 한도가 풀린 뒤 자동 재시도
    pid = db.kv_get("retry_post")
    if pid and not instagram.rate_limited_now() and not posting_paused():
        db.kv_set("retry_post", "")
        row = db.get(int(pid)) if pid.isdigit() else None
        if row and row["status"] == "approved":
            _notify(f"#{pid} 다시 올려볼게요")
            publish(int(pid))


# ---------- 유튜브 쇼츠 ----------

YT_SETUP_HELP = ("유튜브가 아직 연결되지 않았어요. 처음 한 번만 연결하면 돼요.\n"
                 "연결 방법은 Claude 대화의 안내를 따라 주세요. 연결 전에는 '📥 쇼츠 파일·제목 받기'로 직접 올릴 수 있어요.")


def voice_sample(post_id: int) -> None:
    """이미 만든 글로 '목소리 입힌 릴스' 샘플을 만들어 텔레그램으로 보낸다. 게시물·기본 설정은 바꾸지 않는다."""
    row = db.get(post_id)
    if not row or not row["script"]:
        telegram.send_text(f"#{post_id} 글을 찾지 못했어요.")
        return
    if not voice.available():
        telegram.send_text("목소리를 만들려면 서버 .env 에 TYPECAST_API_KEY(또는 OPENAI_API_KEY)가 있어야 해요.")
        return
    channel = CHANNELS.get(row["channel"])
    script = json.loads(row["script"])

    def job():
        clips, cast_note = voice.make_clips(script)
        db.update(post_id, script=script)
        _notify(f"#{post_id} 목소리 완성 🎙 이제 영상을 만들고 있어요(1~3분)")
        frames = renderer.render(channel, script, post_id, reel=True) if renderer.supports_reel(channel) \
            else [Path(p) for p in json.loads(row["images"])]
        out = renderer.out_dir(channel, post_id) / "reels-voice.mp4"
        reels.make_video(channel, frames, script.get("mood", "calm"), out, voice_clips=clips)
        telegram.call("sendVideo", files={"video": (out.name, out.read_bytes(), "video/mp4")}, http_timeout=180,
                      chat_id=telegram.chat_id(), supports_streaming="true",
                      caption=f"#{post_id} 목소리 샘플 (게시되지 않아요)\n{cast_note}"[:1000])
    if _background("목소리 샘플", job):
        who = {"typecast": "타입캐스트", "openai": "OpenAI (VOICE_PROVIDER=openai 설정)"}.get(voice.provider(), voice.provider())
        telegram.send_text(f"#{post_id} 목소리 입힌 릴스 샘플 만드는 중… 2~5분 걸려요\n목소리: {who}")
    else:
        telegram.send_text("다른 작업 중이에요. 잠시 뒤 다시 보내 주세요.")


def _youtube_button(post_id: int, upload: bool) -> None:
    row = db.get(post_id)
    if not row or not row["video"] or not row["script"]:
        telegram.send_text(f"#{post_id} 쇼츠로 쓸 영상이 없어요.")
        return
    meta = youtube.shorts_meta(json.loads(row["script"]))
    if row["youtube_url"]:
        telegram.send_text(f"#{post_id} 이미 올렸어요: {row['youtube_url']}")
        return
    if not upload or not youtube.connected():
        if upload:
            telegram.send_text(YT_SETUP_HELP)
        video = Path(row["video"])
        telegram.call("sendDocument", files={"document": (f"shorts-{post_id}.mp4", video.read_bytes(), "video/mp4")},
                      http_timeout=180, chat_id=telegram.chat_id(), caption="쇼츠용 영상 파일")
        telegram.send_text(f"[쇼츠 제목]\n{meta['title']}")
        telegram.send_text(f"[쇼츠 설명]\n{meta['description']}")
        telegram.send_text("유튜브 앱에서 올릴 때 '변경된 콘텐츠 또는 합성 콘텐츠'(AI 사용 표시)를 '예'로 체크해 주세요.")
        return

    def job():
        url = youtube.upload(Path(row["video"]), meta)
        db.update(post_id, youtube_url=url)
        _notify(f"#{post_id} 유튜브 쇼츠 업로드 완료 ▶️ {url}")
    if not _background("유튜브 업로드", job):
        telegram.send_text("다른 작업 중이에요. 잠시 뒤 다시 눌러 주세요.")
    else:
        telegram.send_text(f"#{post_id} 유튜브 쇼츠 올리는 중…")


# ---------- 텔레그램 이벤트 ----------

def handle_updates() -> None:
    for u in telegram.get_updates():
        if "callback_query" in u:
            _handle_button(u["callback_query"])
        elif "message" in u:
            _handle_message(u["message"])


def _handle_button(cb: dict) -> None:
    action, _, raw_id = cb.get("data", "").partition(":")
    if action == "noop" or not raw_id.isdigit():
        telegram.answer_callback(cb["id"], "")
        return
    post_id = int(raw_id)
    row = db.get(post_id)
    msg_id = cb["message"]["message_id"]
    if not row:
        telegram.answer_callback(cb["id"], "없는 글이에요")
        return
    if action == "approve":
        db.update(post_id, status="approved")
        telegram.answer_callback(cb["id"], "승인했어요. 다음 게시 시간에 올라갑니다.")
        telegram.clear_buttons(msg_id, "✅ 승인됨(예약)")
    elif action == "now":
        if _publish_lock.locked():
            telegram.answer_callback(cb["id"], "다른 글을 게시하는 중이에요. 잠시 뒤 다시 눌러 주세요.")
            return
        telegram.answer_callback(cb["id"], "게시를 시작합니다")
        telegram.clear_buttons(msg_id, "🚀 게시 중")
        db.update(post_id, status="approved")
        if instagram.rate_limited_now():
            _notify(f"#{post_id} 지금은 인스타 호출 한도에 걸려 있어요. 풀리면(최대 1시간) 자동으로 올릴게요.")
            db.kv_set("retry_post", str(post_id))
            return
        _notify(f"#{post_id} 인스타에 올리는 중… (릴스 처리까지 1~3분)")
        threading.Thread(target=publish, args=(post_id,), daemon=True).start()
    elif action == "discard":
        db.update(post_id, status="discarded", source="{}", script=None)  # 원문은 지움
        telegram.answer_callback(cb["id"], "폐기했어요")
        telegram.clear_buttons(msg_id, "🗑 폐기됨")
    elif action in ("yt", "ytfile"):
        telegram.answer_callback(cb["id"], "유튜브 쇼츠 준비 중…")
        _youtube_button(post_id, upload=(action == "yt"))
    elif action == "rewrite":
        telegram.answer_callback(cb["id"], "수정 요청을 답장으로 보내주세요")
        ask = telegram.send_text(
            f"#{post_id} 어떻게 고칠까요? 이 메시지에 답장으로 보내주세요.\n(그냥 다시 쓰려면 '다시'라고 답장)",
            reply_markup={"force_reply": True},
        )
        db.kv_set(f"feedback_msg:{ask['message_id']}", str(post_id))
        telegram.clear_buttons(msg_id, "✏️ 재작성 요청됨")


SECRET_PATTERNS = [
    re.compile(r"^\s*[A-Z][A-Z0-9_]{2,}\s*=", re.M),          # .env 형식 줄
    re.compile(r"\b\d{6,}:[A-Za-z0-9_-]{30,}\b"),            # 텔레그램 봇 토큰
    re.compile(r"sk-ant-[A-Za-z0-9_-]{10,}"),                  # Claude 키
    re.compile(r"\bIG[A-Za-z0-9]{100,}"),                     # 인스타 토큰
]


def _looks_like_secret(text: str) -> bool:
    return any(p.search(text) for p in SECRET_PATTERNS)


def _handle_message(msg: dict) -> None:
    text = (msg.get("text") or "").strip()
    reply_to = msg.get("reply_to_message", {}).get("message_id")
    if reply_to and (pid := db.kv_get(f"feedback_msg:{reply_to}")):
        feedback = None if text in ("다시", "ㄱ") else text
        telegram.send_text(f"#{pid} 다시 만드는 중…")
        prepare(int(pid), feedback)
        return
    if text.startswith("/start") or text.startswith("/help"):
        telegram.send_text(
            "블라인드 글을 그대로 붙여넣어 보내주세요.\n첫 줄 = 제목, 본문, 그리고 '---' 아래에 댓글을 한 줄씩.\n"
            f"채널 지정: 첫 줄에 #채널이름 (가능: {', '.join(CHANNELS)})\n/collect 새 콘텐츠 바로 만들기\n/tip 주제 원하는 주제로 하나 만들기\n/auto on·off 자동 게시 켜기·끄기\n/version 적용된 버전 확인\n/youtube 유튜브 연결\n/status 대기열 확인\n/report 최근 7일 성과(/report 30 처럼 기간 지정)\n/ytauto on·off 유튜브 쇼츠 자동 게시\n/pause · /resume 게시 전체 멈추기·다시 켜기\n/health 서버 상태·저장공간\n/voice 글번호 릴스에 등장인물 목소리 입힌 샘플 받기\n/voicepin 글번호 마음에 든 목소리 배역 고정"
        )
        return
    if text.startswith("/collect"):
        parts = text.split()
        names = [n for n in CHANNELS if CHANNELS[n].sources or CHANNELS[n].topics]
        name = parts[1] if len(parts) > 1 and parts[1] in names else (names[0] if names else None)
        if not name:
            telegram.send_text("자동 수집 소스가 있는 채널이 없어요.")
            return
        def job():
            run_collect(CHANNELS[name])
            prepare_new()
        if _background("콘텐츠 만들기", job):
            telegram.send_text(f"[{CHANNELS[name].display_name}] 새 콘텐츠 준비 시작 (3~10분 걸려요. 그동안 다른 명령도 돼요)")
        else:
            telegram.send_text("지금 카드를 만드는 중이에요. 끝나면 다시 보내주세요.")
        return
    if text.startswith("/tip"):
        idea = text[4:].strip()
        name = next((n for n, c in CHANNELS.items() if c.topics), None)
        if not name or len(idea) < 4:
            telegram.send_text("사용법: /tip 만들고 싶은 주제 (예: /tip 미드저니로 제품 사진 찍는 프롬프트)")
            return
        def job():
            ids, _ = planner.plan(CHANNELS[name], 1, idea=idea)
            if ids:
                telegram.send_text(f"#{ids[0]} 주제 접수했어요. 카드 만드는 중…")
                prepare(ids[0])
            else:
                telegram.send_text("이미 같은 제목의 글이 있어서 만들지 않았어요. 조금 다르게 적어 주세요.")
        if _background("주제 카드 만들기", job):
            telegram.send_text("주제를 기획하고 있어요…")
        else:
            telegram.send_text("지금 카드를 만드는 중이에요. 끝나면 다시 보내주세요.")
        return
    if text.startswith("/youtube"):
        arg = text[8:].strip()
        if not youtube.configured():
            telegram.send_text("서버 .env 에 YT_CLIENT_ID 와 YT_CLIENT_SECRET 을 먼저 넣어야 해요. Claude 대화의 안내를 봐 주세요.")
        elif not arg:
            telegram.send_text("1) 아래 링크를 열고 유튜브 채널 계정으로 로그인 → 허용(경고가 나오면 '고급' → '이동')\n"
                               "2) '사이트에 연결할 수 없음' 화면이 나오면 정상이에요. 그 화면의 주소창 주소 전체를 복사해서\n"
                               "3) /youtube 복사한주소  처럼 보내 주세요.\n\n" + youtube.auth_url())
        else:
            try:
                youtube.finish_auth(arg)
                telegram.send_text("✅ 유튜브 연결 완료! 이제 인스타 게시 시간에 쇼츠도 자동으로 올라가요(끄기 /ytauto off).\n"
                                   "구글 감사 전에는 올린 영상이 '비공개'로 잠겨요. 감사 신청은 Claude 대화의 안내를 봐 주세요.")
            except Exception as e:
                telegram.send_text(f"연결 실패: {e}\n/youtube 로 처음부터 다시 해 주세요.")
        return
    if text.startswith("/igcheck"):
        for ch in CHANNELS.values():
            telegram.send_text(instagram.diagnose(ch))
        return
    if text.startswith("/whereami"):
        from . import whereami
        telegram.send_text(whereami.report())
        return
    if text.startswith("/version"):
        from .config import DATA_DIR
        vf = DATA_DIR / "version.txt"
        telegram.send_text(f"지금 적용된 버전: {vf.read_text(encoding='utf-8').strip()}" if vf.exists() else
                           "자동 업데이트가 아직 설치되지 않았어요. 서버에서 설치 명령을 한 번 실행해 주세요.")
        return
    if text.startswith("/auto"):
        arg = text[5:].strip().lower()
        for ch in CHANNELS.values():
            if arg in ("on", "off", "켜", "꺼"):
                db.kv_set(f"auto:{ch.name}", "on" if arg in ("on", "켜") else "off")
        on = all(auto_mode(ch) for ch in CHANNELS.values())
        telegram.send_text(
            ("🤖 자동 게시 켜짐: 만든 글이 미리보기와 함께 바로 예약되고, 게시 시간에 자동으로 올라가요.\n"
             "올리기 싫은 글은 미리보기의 '취소' 버튼을 누르세요.\n끄려면 /auto off")
            if on else
            "🙋 자동 게시 꺼짐: 글마다 승인 버튼을 눌러야 올라가요.\n켜려면 /auto on")
        return
    if text.startswith("/voice"):
        parts = text.split()
        if len(parts) > 1 and parts[1].isdigit():
            voice_sample(int(parts[1]))
        else:
            latest = db.latest_with_video()
            if latest:
                voice_sample(latest)
            else:
                telegram.send_text("사용법: /voice 글번호 (그 글의 릴스에 목소리를 입힌 샘플을 보내드려요)")
        return
    if text.startswith("/ytauto"):
        parts = text.split()
        if len(parts) > 1 and parts[1].lower() in ("on", "off"):
            db.kv_set("yt_auto", parts[1].lower())
        state = "켜짐" if yt_auto() else ("꺼짐" if youtube.connected() else "꺼짐(유튜브 연결 전)")
        telegram.send_text(f"유튜브 쇼츠 자동 게시: {state}\n인스타 게시 시간에 쇼츠도 같이 올라가요. 끄기 /ytauto off · 켜기 /ytauto on")
        return
    if text.startswith("/pause") or text.startswith("/stop"):
        db.kv_set("posting_paused", "1")
        db.kv_set("retry_post", "")
        telegram.send_text("⏸ 인스타·유튜브 게시를 모두 멈췄어요(예약·재시도 포함). 다시 켜려면 /resume")
        return
    if text.startswith("/resume"):
        if delivery_only():
            telegram.send_text("지금은 '텔레그램 전달 모드'라 봇이 직접 게시하지 않아요. 받은 파일로 인스타 앱에서 올려 주세요.")
            return
        db.kv_set("posting_paused", "0")
        telegram.send_text("▶️ 게시를 다시 켰어요. 예약된 글은 게시 시간에 올라가요. 멈추려면 /pause")
        return
    if text.startswith("/voicepin"):
        parts = text.split()
        row = db.get(int(parts[1])) if len(parts) > 1 and parts[1].isdigit() else None
        cast = (json.loads(row["script"]).get("voice_cast") if row and row["script"] else None)
        if cast:
            roster = voice.pin_roster(cast)
            telegram.send_text("이 배역을 고정했어요. 다음 글부터 같은 역할은 이 목소리로 읽어요:\n" +
                               "\n".join(f"· {w}: {n}" for w, n in roster.items()))
        else:
            telegram.send_text("현재 고정 배역:\n" + "\n".join(f"· {w}: {n}" for w, n in voice.get_roster().items()) +
                               "\n\n마음에 든 릴스의 배역으로 바꾸려면 /voicepin 글번호")
        return
    if text.startswith("/health"):
        telegram.send_text(maintenance.status_text(CHANNELS))
        return
    if text.startswith("/retry"):
        parts = text.split()
        if len(parts) > 1 and parts[1].isdigit() and db.get(int(parts[1])):
            if instagram.rate_limited_now():
                telegram.send_text("지금은 인스타 호출 한도에 걸려 있어요. 풀리면 자동으로 다시 올라가요.")
                return
            telegram.send_text(f"#{parts[1]} 다시 게시합니다")
            publish(int(parts[1]))
        else:
            telegram.send_text("사용법: /retry 글번호")
        return
    if text.startswith("/report"):
        parts = text.split()
        days = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 7
        errors = performance.collect(CHANNELS, force=True)
        for ch in CHANNELS.values():
            telegram.send_text(performance.report(ch, days))
        if errors:
            telegram.send_text("일부 성과를 못 가져왔어요:\n" + "\n".join(errors[:3]))
        return
    if text.startswith("/status"):
        lines = []
        for name in CHANNELS:
            counts = {s: len(db.by_status(s, name)) for s in ("pending_review", "approved", "failed")}
            mode = "자동 게시" if auto_mode(CHANNELS[name]) else "승인 후 게시"
            lines.append(f"{name} ({mode}): 검수대기 {counts['pending_review']} · 예약 {counts['approved']} · 실패 {counts['failed']}")
        telegram.send_text("\n".join(lines))
        return
    if _looks_like_secret(text):
        telegram.send_text(
            "설정값(토큰·키)처럼 보이는 메시지라 기사로 처리하지 않았어요.\n"
            "이 대화에 키를 보내면 안 돼요. 방금 메시지는 길게 눌러 삭제하고, 노출된 키는 재발급하는 걸 권해요."
        )
        return
    if len(text) < 80:
        telegram.send_text("글이 너무 짧아요. 제목과 본문을 함께 보내주세요. (/help)")
        return
    channel = next((n for n, c in CHANNELS.items() if not c.sources and not c.topics), next(iter(CHANNELS)))
    first, _, rest = text.partition("\n")
    if first.startswith("#") and first[1:].strip() in CHANNELS:
        channel, text = first[1:].strip(), rest
    head, _, comments = text.partition("\n---")
    lines = head.strip().splitlines()
    source = {
        "title": lines[0].strip(),
        "body": "\n".join(lines[1:]).strip() or lines[0],
        "comments": [c.strip() for c in comments.strip("-\n ").splitlines() if c.strip()],
    }
    post_id = db.insert_post(channel, ingest.source_key(source), source)
    if not post_id:
        telegram.send_text("이미 받은 글이에요.")
        return
    telegram.send_text(f"#{post_id} 접수했어요. 카드 만드는 중…")
    prepare(post_id)
