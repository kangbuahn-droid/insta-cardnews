"""콘텐츠 만들기 흐름.

후보 3개(실제 경험담 검색 참고) → 사용자가 고름 → 대본 작성·AI 검토 → 대본을 텔레그램으로 보내 확인
→ ✅ 를 누르면 그림 → 카드 → 릴스 → 텔레그램 전달.
"""
from __future__ import annotations

import json
import time
import traceback
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from . import (aivideo, collector, db, images as imagegen, ingest, maintenance, performance, planner, posting, reels,
               renderer, telegram, voice, writer, youtube)
from .common import CHANNELS, background, notify, work_lock
from .config import TZ, Channel, env


def script_first() -> bool:
    """기본: 대본을 먼저 텔레그램으로 보내고, ✅ 를 눌러야 그림을 그린다. SCRIPT_FIRST=off 면 바로 끝까지."""
    return (env("SCRIPT_FIRST") or "on").lower() not in ("off", "0", "false", "no")


def prepare(post_id: int, feedback: str | None = None) -> None:
    """대본을 쓴다. 대본 먼저 확인(기본)이면 텔레그램으로 보내고 멈추고, 아니면 바로 완성본까지 만든다."""
    row = db.get(post_id)
    channel = CHANNELS[row["channel"]]
    try:
        script = writer.write_script(channel, json.loads(row["source"]), feedback)
    except Exception as e:
        traceback.print_exc()
        db.update(post_id, status="failed", error=str(e))
        notify(f"#{post_id} 대본 작성 실패: {e}")
        return
    if script_first():
        _ask_script(post_id, channel, script, script.get("review_fixes"))
        return
    db.update(post_id, script=script, status="written", error=None)
    produce(post_id)


def _ask_script(post_id: int, channel: Channel, script: dict, fixes: list[str] | None = None) -> None:
    db.update(post_id, script=script, status="script_review", error=None)
    msg_id = telegram.send_script(post_id, channel.display_name, writer.script_text(script), fixes)
    db.update(post_id, review_message_id=msg_id)


def revise(post_id: int, request: str) -> None:
    """✏️ 고치기 답장: 요청(또는 직접 고친 대본)을 반영해 대본을 고치고 다시 확인받는다."""
    row = db.get(post_id)
    channel = CHANNELS[row["channel"]]
    try:
        script = writer.revise_script(channel, json.loads(row["script"]), request)
    except Exception as e:
        traceback.print_exc()
        notify(f"#{post_id} 대본 고치기 실패: {e}\n✏️ 고치기를 다시 눌러 주세요.")
        _ask_script(post_id, channel, json.loads(row["script"]))
        return
    _ask_script(post_id, channel, script)


def produce(post_id: int) -> None:
    """확정된 대본으로 그림 → 카드 → 릴스 → 텔레그램 전달."""
    row = db.get(post_id)
    channel = CHANNELS[row["channel"]]
    try:
        script = json.loads(row["script"])
        db.update(post_id, status="drawing", error=None)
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
            _send_art(post_id, script)
            _send_animation(post_id, channel, script)
            msg_id = telegram.send_package(post_id, channel.display_name, images, caption, video, title, problems)
            db.update(post_id, status="delivered", review_message_id=msg_id)
        else:
            posting.queue_for_review(post_id, channel, images, caption, video, video_note, problems)
        print(f"[produce] #{post_id} 완료")
    except Exception as e:
        traceback.print_exc()
        db.update(post_id, status="failed", error=str(e))
        notify(f"#{post_id} 카드 생성 실패: {e}")


def _send_art(post_id: int | str, script: dict, label: str = "") -> None:
    """AI 가 그린 그림 원본(글자 없는 그림)을 압축 없이 파일로 보낸다. 실패해도 계속."""
    arts = _arts(script)
    if not arts:
        return
    try:
        telegram.send_documents(arts, f"🖼 {label or f'#{post_id}'} 그림 원본 {len(arts)}장 (글자 없는 원본 파일)")
    except Exception as e:
        print(f"[art] 원본 전송 실패: {e}", flush=True)


def _arts(script: dict) -> list[Path]:
    return [Path(s["image_file"]) for s in script.get("slides", []) if s.get("image_file")]


def _send_animation(post_id: int | str, channel: Channel, script: dict, arts: list[Path] | None = None,
                    label: str = "") -> None:
    """그림 원본으로 '움직이는 그림 영상'(글자 없음)을 만들어 보낸다. 실패해도 계속."""
    arts = arts if arts is not None else _arts(script)
    if len(arts) < 2:
        return
    try:
        out = reels.make_animation(arts, script.get("mood", "calm"), arts[0].parent.parent / "animation.mp4", channel)
        telegram.send_video(out, f"🎞 {label or f'#{post_id}'} 움직이는 그림 영상 (글자 없이 그림만, {len(arts)}장)",
                            name=f"animation-{post_id}.mp4")
    except Exception as e:
        traceback.print_exc()
        notify(f"{label or f'#{post_id}'} 움직이는 그림 영상 실패: {e}")


def animation_for(post_id: int) -> None:
    """/anim: 이미 만든 글의 그림으로 움직이는 그림 영상만 다시 만든다."""
    row = db.get(post_id)
    script = json.loads(row["script"]) if row and row["script"] else {}
    if not _arts(script):
        telegram.send_text(f"#{post_id} 그림이 없어요. 그림까지 만든 글 번호를 보내 주세요.")
        return
    _send_animation(post_id, CHANNELS.get(row["channel"], next(iter(CHANNELS.values()))), script)


AI_ANIM_PROMPT = ("Gently animate this hand-drawn illustration: {desc}. Subtle natural motion only "
                  "(blinking, small gestures, breathing, hair and clothes moving slightly), slow gentle camera push-in. "
                  "Keep exactly the same drawing style, line texture, characters and composition. No text, no captions. "
                  "Soft quiet room sound, no music, no speech.")


def ai_animation(post_id: int | None, cuts: int = 3) -> None:
    """/aianim: 그림 몇 컷을 AI 영상 모델로 실제로 움직이게 만든 시험 영상(게시 안 됨)."""
    row = db.get(post_id) if post_id else None
    if row and row["script"]:
        script, label = json.loads(row["script"]), f"#{post_id}"
    else:  # 글번호가 없으면 마지막 그림체 샘플
        sample = json.loads(db.kv_get("last_style_sample") or "{}")
        script, label = sample.get("script") or {}, sample.get("label", "그림체 샘플")
    slides = [s for s in script.get("slides", []) if s.get("image_file") and s["type"] == "content"][:cuts]
    if not slides:
        telegram.send_text("움직이게 할 그림이 없어요. 그림까지 만든 글 번호와 함께 보내 주세요. 예: /aianim 12")
        return
    out_dir = Path(slides[0]["image_file"]).parent.parent / "ai-anim"
    out_dir.mkdir(parents=True, exist_ok=True)
    clips = []
    for i, s in enumerate(slides, start=1):
        clip = aivideo.animate(Path(s["image_file"]), AI_ANIM_PROMPT.format(desc=s.get("image", "")),
                               out_dir / f"cut{i}.mp4", aspect="16:9")
        clips.append(clip)
        notify(f"🤖 AI 애니메이션 {i}/{len(slides)}컷 완성")
    out = aivideo.join(clips, out_dir / "ai-animation.mp4")
    telegram.send_video(out, f"🤖 {label} AI 애니메이션 시험 ({len(clips)}컷, 게시되지 않아요)",
                        name=f"ai-animation-{post_id or 'sample'}.mp4")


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

def run_collect(channel: Channel, k: int | None = None) -> None:
    """RSS 소스가 있는 채널은 기사 수집, 아니면 AI가 주제 기획. 새 글은 DB 에 'new' 로 들어간다."""
    try:
        if channel.sources:
            ids, warnings = collector.collect(channel, k)
        else:
            ids, warnings = planner.plan(channel, k)
    except Exception as e:
        traceback.print_exc()
        notify(f"[{channel.display_name}] 자동 수집 실패: {e}")
        return
    what = "기사" if channel.sources else "주제"
    msg = f"[{channel.display_name}] {what} {len(ids)}개 준비, 카드 만드는 중"
    if warnings:
        msg += "\n" + "\n".join(f"- {w}" for w in warnings[:5])
    notify(msg)


def collect_due(now: datetime | None = None) -> None:
    now = now or datetime.now(ZoneInfo(TZ))
    for channel in CHANNELS.values():
        if (channel.sources or channel.topics) and collector.due(channel, now):
            run_collect(channel)


def prepare_new() -> None:
    """inbox 폴더를 훑고, 아직 안 만든('new') 글을 모두 완성본으로 만든다."""
    for name in CHANNELS:
        ingest.scan(name)
    for row in db.by_status("new"):
        prepare(row["id"])


# ---------- 이야기 후보 3개 고르기 ----------

def offer_candidates(channel: Channel, idea: str | None = None) -> None:
    """실제 육아 경험담을 검색해 참고한 이야기 후보 3개를 텔레그램으로 보낸다."""
    try:
        cands, where = planner.candidates(channel, idea)
    except Exception as e:
        traceback.print_exc()
        notify(f"[{channel.display_name}] 이야기 후보 만들기 실패: {e}")
        return
    if not cands:
        notify("이야기 후보를 못 만들었어요. 잠시 뒤 다시 /collect 해 주세요.")
        return
    batch = int(time.time())
    db.kv_set(f"cands:{batch}", json.dumps({"channel": channel.name, "idea": idea, "cands": cands}, ensure_ascii=False))
    telegram.send_candidates(batch, channel.display_name, cands, where)


def pick_candidate(batch: int, n: int) -> None:
    """후보 n번을 새 글로 만들고 대본을 쓴다(대본은 텔레그램으로 확인받는다)."""
    data = json.loads(db.kv_get(f"cands:{batch}") or "{}")
    cands = data.get("cands") or []
    if not 1 <= n <= len(cands):
        notify("그 후보를 찾지 못했어요. /collect 로 다시 받아 주세요.")
        return
    channel = CHANNELS[data["channel"]]
    post_id = planner.add_candidate(channel, cands[n - 1])
    if not post_id:
        notify("이미 고른 후보예요.")
        return
    prepare(post_id)


def more_candidates(batch: int) -> None:
    data = json.loads(db.kv_get(f"cands:{batch}") or "{}")
    channel = CHANNELS.get(data.get("channel", ""), next(iter(CHANNELS.values())))
    offer_candidates(channel, data.get("idea"))


# ---------- 그림체 샘플 ----------

def style_sample(post_id: int | None = None) -> None:
    """채널의 다른 그림체들(연필 스케치 등)로 같은 장면 3장을 그려 카드로 보낸다. 게시물은 바꾸지 않는다."""
    channel = next(iter(CHANNELS.values()))
    row = db.get(post_id) if post_id else None
    if row and row["script"]:
        channel = CHANNELS.get(row["channel"], channel)
        script = json.loads(row["script"])
        label = f"#{post_id}"
    else:
        script = json.loads((Path(__file__).resolve().parent.parent / "examples" / "sample_parenting.json")
                            .read_text(encoding="utf-8"))
        label = "예시 이야기"
    styles = imagegen.styles(channel)
    picks = [s for s in script["slides"] if s["type"] == "cover"][:1] + \
            [s for s in script["slides"] if s["type"] == "content"][:2]
    all_arts, last = [], None
    for i, (name, prompt) in enumerate(styles.items()):
        if i == 0:
            continue  # 0번은 지금 쓰는 그림체
        sample = {**script, "slides": [dict(s, image_mode="illustration") for s in picks]}
        key = f"style{i}"
        warnings = imagegen.for_script(channel, sample, renderer.out_dir(channel, f"sample-{key}") / "art", style=prompt)
        cards = renderer.render(channel, sample, f"sample-{key}")
        telegram.send_photos(cards)
        _send_art(key, sample, f"{i}번 {name}")
        all_arts += _arts(sample)
        last = sample
        notify(f"🎨 {i}번 그림체: {name} ({label}, 샘플이라 게시되지 않아요)"
               + (f"\n⚠️ {warnings[0]}" if warnings else ""))
    _send_animation("sample", channel, script, all_arts, "그림체 샘플")
    if last:  # /aianim 으로 이어서 시험할 수 있게
        db.kv_set("last_style_sample", json.dumps({"script": last, "label": f"그림체 샘플({name})"}, ensure_ascii=False))
    telegram.send_style_choice(list(styles), imagegen.style_name(channel))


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
