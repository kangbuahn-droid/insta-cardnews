"""자동 게시(인스타 캐러셀·릴스, 유튜브 쇼츠). 지금은 꺼져 있다.

2026-12-01 사용자 결정: 봇은 완성본을 텔레그램으로만 보내고(전달 모드), 게시는 사람이 직접 한다.
.env 에 DELIVERY_ONLY=off 를 넣어야만 아래 자동 게시 기능이 다시 살아난다. 그때도 /pause · /resume 으로 멈출 수 있다.
필요한 설정: IG_USER_ID, IG_ACCESS_TOKEN, S3_*(공개 이미지 주소), PUBLIC_BASE_URL, 유튜브는 YT_CLIENT_ID/SECRET.
"""
from __future__ import annotations

import json
import os
import threading
import traceback
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from . import db, instagram, storage, telegram, writer, youtube
from .common import CHANNELS, background, notify
from .config import TZ, Channel


def delivery_only() -> bool:
    """텔레그램 전달 모드(기본 켜짐). 인스타·유튜브에 자동으로 올리지 않고 완성본만 텔레그램으로 보낸다."""
    return (os.getenv("DELIVERY_ONLY") or "on").lower() != "off"


def posting_paused() -> bool:
    """게시 전체 멈춤. 전달 모드면 항상 멈춤. 아니면 /pause · /resume (기본 멈춤)."""
    return delivery_only() or (db.kv_get("posting_paused") or "1") == "1"


def auto_mode(channel: Channel) -> bool:
    """자동 예약 여부. 텔레그램 /auto on|off 가 우선, 없으면 .env AUTO_APPROVE(기본 on)."""
    v = db.kv_get(f"auto:{channel.name}")
    if v is None:
        v = os.getenv("AUTO_APPROVE", "on")
    return v.strip().lower() in ("1", "on", "true", "yes")


def _slot_time(now: datetime, slot: str, days: int = 0) -> datetime:
    hh, mm = map(int, slot.split(":"))
    return (now + timedelta(days=days)).replace(hour=hh, minute=mm, second=0, microsecond=0)


def next_slot(channel: Channel, now: datetime | None = None) -> str:
    now = now or datetime.now(ZoneInfo(TZ))
    queued = len(db.by_status("approved", channel.name))  # 이 글 앞에 기다리는 글 수(자기 포함)
    found = 0
    for day in range(30):
        for slot in sorted(channel.schedule):
            t = _slot_time(now, slot, day)
            if t < now:
                continue
            found += 1
            if found >= max(queued, 1):
                label = "오늘" if day == 0 else "내일" if day == 1 else f"{t:%m/%d}"
                return f"{label} {slot} 게시 예정"
    return "다음 게시 시간에 게시"


def queue_for_review(post_id: int, channel: Channel, images: list[Path], caption: str,
                     video: Path | None, video_note: str, problems: list[str]) -> None:
    """완성된 글을 검수 대기 또는 자동 예약으로 넘긴다(전달 모드가 아닐 때만 불린다)."""
    if not channel.review:
        db.update(post_id, status="approved")
    elif auto_mode(channel) and not problems:
        db.update(post_id, status="approved")
        msg_id = telegram.send_review(post_id, channel.display_name, images, caption, video, video_note,
                                      auto_note=next_slot(channel))
        db.update(post_id, review_message_id=msg_id)
    else:
        if auto_mode(channel):
            notify(f"#{post_id} 문제가 있어서 자동 게시하지 않고 검수로 넘겼어요: {', '.join(problems)}")
        msg_id = telegram.send_review(post_id, channel.display_name, images, caption, video, video_note)
        db.update(post_id, status="pending_review", review_message_id=msg_id)


# ---------- 인스타 게시 ----------

publish_lock = threading.Lock()  # 같은 글이 두 번 올라가지 않게 게시는 한 번에 하나씩


def publish(post_id: int) -> None:
    if posting_paused():
        notify(f"#{post_id} 게시는 지금 멈춰 있어서 올리지 않았어요. 다시 켜려면 /resume")
        return
    with publish_lock:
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
        notify(f"#{post_id} 게시 완료 ({channel.display_name}: {', '.join(done) or '이미 게시됨'})")
    except instagram.RateLimited as e:
        # 한도 초과는 기다리면 풀린다. 승인 상태로 두고 1시간 뒤 자동으로 다시 올린다.
        db.update(post_id, status="approved", error=str(e))
        db.kv_set("retry_post", str(post_id))
        notify(f"#{post_id} 인스타 호출 한도에 걸렸어요(잠시 너무 많이 요청함). "
               "1시간 뒤 자동으로 다시 올릴게요. 직접 하실 건 없어요.")
    except Exception as e:
        traceback.print_exc()
        db.update(post_id, status="failed", error=str(e))
        notify(f"#{post_id} 게시 실패: {e}\n다시 시도하려면 /retry {post_id}")


def publish_now(post_id: int) -> None:
    """[지금 게시] 버튼·/retry: 한도에 걸려 있으면 풀린 뒤 자동으로, 아니면 뒤에서 바로 게시."""
    db.update(post_id, status="approved")
    if instagram.rate_limited_now():
        notify(f"#{post_id} 지금은 인스타 호출 한도에 걸려 있어요. 풀리면(최대 1시간) 자동으로 올릴게요.")
        db.kv_set("retry_post", str(post_id))
        return
    notify(f"#{post_id} 인스타에 올리는 중… (릴스 처리까지 1~3분)")
    threading.Thread(target=publish, args=(post_id,), daemon=True).start()


def publish_due(now: datetime | None = None) -> None:
    """각 채널의 게시 시간이 되면 승인된 글 중 가장 오래된 것을 하나 올린다."""
    now = now or datetime.now(ZoneInfo(TZ))
    for name, channel in CHANNELS.items():
        for slot in channel.schedule:
            slot_time = _slot_time(now, slot)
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
                notify(f"[{channel.display_name}] {slot} 게시 시간인데 승인된 글이 없어요. 글을 보내주세요.")


def retry_due() -> None:
    """호출 한도로 미뤄 둔 게시가 있으면, 한도가 풀린 뒤 자동 재시도."""
    pid = db.kv_get("retry_post")
    if pid and not instagram.rate_limited_now() and not posting_paused():
        db.kv_set("retry_post", "")
        row = db.get(int(pid)) if pid.isdigit() else None
        if row and row["status"] == "approved":
            notify(f"#{pid} 다시 올려볼게요")
            publish(int(pid))


# ---------- 유튜브 쇼츠 ----------

_yt_lock = threading.Lock()
YT_SETUP_HELP = ("유튜브가 아직 연결되지 않았어요. 처음 한 번만 연결하면 돼요.\n"
                 "연결 방법은 Claude 대화의 안내를 따라 주세요. 연결 전에는 '📥 쇼츠 파일·제목 받기'로 직접 올릴 수 있어요.")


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
                notify(f"#{pid} 유튜브 쇼츠 자동 게시 완료 ▶️ {url}")
            except Exception as e:
                tries = int(db.kv_get(f"yt_tries:{pid}") or 0) + 1
                db.kv_set(f"yt_tries:{pid}", str(tries))
                if tries >= 3:
                    db.kv_set("yt_queue", rest)
                    notify(f"#{pid} 유튜브 쇼츠 자동 게시를 3번 실패해서 멈췄어요: {e}\n"
                           "미리보기의 '▶️ 유튜브 쇼츠 업로드' 버튼으로 다시 올릴 수 있어요.")
                else:
                    db.kv_set(f"yt_wait:{pid}", (datetime.now() + timedelta(hours=1)).isoformat(timespec="seconds"))
                    notify(f"#{pid} 유튜브 쇼츠 업로드 실패, 1시간 뒤 다시 할게요: {e}")
    threading.Thread(target=job, daemon=True).start()


def youtube_button(post_id: int, upload: bool) -> None:
    """[▶️ 유튜브 쇼츠 업로드] / [📥 쇼츠 파일·제목 받기] 버튼."""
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
        telegram.send_file(Path(row["video"]), "쇼츠용 영상 파일", name=f"shorts-{post_id}.mp4", mime="video/mp4")
        telegram.send_text(f"[쇼츠 제목]\n{meta['title']}")
        telegram.send_text(f"[쇼츠 설명]\n{meta['description']}")
        telegram.send_text("유튜브 앱에서 올릴 때 '변경된 콘텐츠 또는 합성 콘텐츠'(AI 사용 표시)를 '예'로 체크해 주세요.")
        return

    def job():
        url = youtube.upload(Path(row["video"]), meta)
        db.update(post_id, youtube_url=url)
        notify(f"#{post_id} 유튜브 쇼츠 업로드 완료 ▶️ {url}")
    if not background("유튜브 업로드", job):
        telegram.send_text("다른 작업 중이에요. 잠시 뒤 다시 눌러 주세요.")
    else:
        telegram.send_text(f"#{post_id} 유튜브 쇼츠 올리는 중…")


def tick() -> None:
    """메인 루프에서 1분마다. 전달 모드(기본)에서는 아무것도 하지 않는다."""
    if posting_paused():
        return
    publish_due()
    youtube_due()
    retry_due()
