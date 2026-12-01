"""콘텐츠 만들기 흐름: 주제 기획(또는 접수) → 대본 작성·AI 검토 → 그림 → 카드 → 릴스 → 텔레그램 전달."""
from __future__ import annotations

import json
import traceback
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from . import (collector, db, images as imagegen, ingest, maintenance, market, performance, planner, posting, reels,
               renderer, telegram, voice, writer, youtube)
from .common import CHANNELS, background, notify, work_lock
from .config import TZ, Channel


def prepare(post_id: int, feedback: str | None = None) -> None:
    """글 하나를 완성본으로 만든다. feedback 이 있으면 그 요청을 반영해 다시 쓴다."""
    row = db.get(post_id)
    channel = CHANNELS[row["channel"]]
    try:
        script = writer.write_script(channel, json.loads(row["source"]), feedback)
        db.update(post_id, script=script, status="written", error=None)
        if script.get("review_fixes"):
            notify(f"#{post_id} 대본 검토 완료, {len(script['review_fixes'])}곳 고쳤어요:\n" +
                   "\n".join(f"· {x}" for x in script["review_fixes"][:5]))
        art_warnings = imagegen.for_script(channel, script, renderer.out_dir(channel, post_id) / "art")
        if art_warnings:
            notify(f"#{post_id} 그림 일부를 못 만들어서 디자인만으로 채웠어요:\n" + "\n".join(art_warnings[:3]))
        db.update(post_id, script=script)
        images = renderer.render(channel, script, post_id)
        db.update(post_id, images=[str(p) for p in images], status="rendered")
        video, video_note = _make_reel(post_id, channel, script, images) if "reels" in channel.formats else (None, "")
        problems = list(art_warnings)
        if "reels" in channel.formats and not video:
            problems.append("릴스 영상 없음")
        caption = writer.full_caption(script)
        if posting.delivery_only():  # 기본: 완성본만 텔레그램으로 보내고, 게시는 사용자가 직접
            title = youtube.shorts_meta(script)["title"] if video else ""
            msg_id = telegram.send_package(post_id, channel.display_name, images, caption, video, title, problems)
            db.update(post_id, status="delivered", review_message_id=msg_id)
        else:
            posting.queue_for_review(post_id, channel, images, caption, video, video_note, problems)
        print(f"[prepare] #{post_id} 완료")
    except Exception as e:
        traceback.print_exc()
        db.update(post_id, status="failed", error=str(e))
        notify(f"#{post_id} 카드 생성 실패: {e}")


def _make_reel(post_id: int, channel: Channel, script: dict, images: list[Path]) -> tuple[Path | None, str]:
    """릴스 영상을 만든다. (영상 경로 또는 None, 설명) 반환. 실패해도 카드는 계속 진행."""
    try:
        mood = script.get("mood", "calm")
        frames = _reel_frames(channel, script, post_id, images)
        clips, voice_note = None, ""
        if channel.extra.get("voice"):  # 목소리(타입캐스트). 육아 채널은 꺼 둠
            if not voice.available():
                voice_note = "목소리 없음: 서버 .env 에 TYPECAST_API_KEY 가 없어요"
            else:
                try:
                    clips, voice_note = voice.make_clips(script)
                    db.update(post_id, script=script)  # 배역 기록(/voicepin 용)
                except Exception as e:
                    voice_note = f"목소리 실패(음악만): {e}"
                    notify(f"#{post_id} 목소리 만들기 실패(음악만 넣음): {e}")
        video, music = reels.make_video(channel, frames, mood, images[0].parent / "reels.mp4", voice_clips=clips)
        db.update(post_id, video=str(video), video_url=None)
        music_name = ("자동 작곡" if music.name.startswith("music-") else music.name) if music else "없음"
        return video, f"(분위기: {mood}, 음악: {music_name})" + (f"\n목소리: {voice_note}" if voice_note else "")
    except Exception as e:
        traceback.print_exc()
        notify(f"#{post_id} 릴스 영상 생성 실패(캐러셀만 진행): {e}")
        return None, ""


def _reel_frames(channel: Channel, script: dict, post_id: int, images: list[Path]) -> list[Path]:
    """릴스용 화면: 채널이 9:16 전용 화면을 쓰면 따로 그리고, 아니면 카드 그대로."""
    return renderer.render(channel, script, post_id, reel=True) if renderer.supports_reel(channel) else images


def voice_sample(post_id: int) -> None:
    """/voice: 이미 만든 글로 '목소리 입힌 릴스' 샘플을 만들어 보낸다. 게시물·기본 설정은 바꾸지 않는다."""
    row = db.get(post_id)
    if not row or not row["script"]:
        telegram.send_text(f"#{post_id} 글을 찾지 못했어요.")
        return
    if not voice.available():
        telegram.send_text("목소리를 만들려면 서버 .env 에 TYPECAST_API_KEY 가 있어야 해요.")
        return
    channel = CHANNELS.get(row["channel"])
    script = json.loads(row["script"])

    def job():
        clips, cast_note = voice.make_clips(script)
        db.update(post_id, script=script)
        notify(f"#{post_id} 목소리 완성 🎙 이제 영상을 만들고 있어요(1~3분)")
        frames = _reel_frames(channel, script, post_id, [Path(p) for p in json.loads(row["images"] or "[]")])
        out = renderer.out_dir(channel, post_id) / "reels-voice.mp4"
        reels.make_video(channel, frames, script.get("mood", "calm"), out, voice_clips=clips)
        telegram.send_video(out, f"#{post_id} 목소리 샘플 (게시되지 않아요)\n{cast_note}")
    if background("목소리 샘플", job):
        telegram.send_text(f"#{post_id} 목소리 입힌 릴스 샘플 만드는 중… 2~5분 걸려요\n목소리: 타입캐스트")
    else:
        telegram.send_text("다른 작업 중이에요. 잠시 뒤 다시 보내 주세요.")


# ---------- 주제 기획·수집 ----------

def run_collect(channel: Channel, k: int | None = None, quiet_if_none: bool = False) -> None:
    """시황 채널은 최신 시황 글, RSS 소스가 있는 채널은 기사 수집, 아니면 AI가 주제 기획. 새 글은 DB 에 'new' 로 들어간다.
    quiet_if_none: 새 글이 없으면 알리지 않는다(자동 수집 때 같은 시황을 여러 번 확인하므로)."""
    try:
        if market.is_market(channel):
            ids, warnings = market.collect(channel, k)
            if not ids and quiet_if_none:
                return
        elif channel.sources:
            ids, warnings = collector.collect(channel, k)
        else:
            ids, warnings = planner.plan(channel, k)
    except Exception as e:
        traceback.print_exc()
        notify(f"[{channel.display_name}] 자동 수집 실패: {e}")
        return
    what = "시황 글" if market.is_market(channel) else ("기사" if channel.sources else "주제")
    msg = f"[{channel.display_name}] {what} {len(ids)}개 준비, 카드 만드는 중" if ids else f"[{channel.display_name}] 새로 만들 {what} 없음"
    if warnings:
        msg += "\n" + "\n".join(f"- {w}" for w in warnings[:5])
    notify(msg)


def collect_due(now: datetime | None = None) -> None:
    now = now or datetime.now(ZoneInfo(TZ))
    for channel in CHANNELS.values():
        if (channel.sources or channel.topics or market.is_market(channel)) and collector.due(channel, now):
            run_collect(channel, quiet_if_none=market.is_market(channel))


def prepare_new() -> None:
    """inbox 폴더를 훑고, 아직 안 만든('new') 글을 모두 완성본으로 만든다."""
    for name in CHANNELS:
        ingest.scan(name)
    for row in db.by_status("new"):
        prepare(row["id"])


# ---------- 메인 루프에서 1분마다 ----------

def scheduled_work() -> None:
    """수집 시간이 됐으면 수집하고 새 글 카드 만들기. /collect 작업 중이면 건너뜀."""
    if not work_lock.acquire(blocking=False):
        return
    try:
        collect_due()
        prepare_new()
    finally:
        work_lock.release()


def daily_work() -> None:
    """하루 한 번 상태 알림·파일 정리·백업, 매주 월요일 성과 리포트(각 함수가 알아서 하루·한 주 한 번만 돈다)."""
    try:
        maintenance.daily_due(CHANNELS, notify)
    except Exception as e:
        traceback.print_exc()
        notify(f"매일 점검 중 오류: {e}")
    performance.weekly_due(CHANNELS, notify)
