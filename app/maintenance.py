"""서버 관리: 오래된 파일 정리, 매일 백업, 하루 한 번 상태 알림.

- 정리: 게시·전달(또는 폐기)된 지 KEEP_DAYS(기본 30일) 지난 글의 그림·영상 폴더를 지운다. 게시 기록(DB)은 남긴다.
  작업용 음악·목소리 파일(music-*.wav, voice.wav)은 3일 뒤 지운다.
- 백업: 매일 STATUS_HOUR(기본 9시)에 posts.db 복사본을 텔레그램으로 보낸다. 로그인 토큰 같은 비밀값은 빼고 보낸다.
- 상태 알림: 같은 시간에 "정상 작동 중 · 예약 n개 · 디스크 남은 공간" 을 보낸다.
"""
from __future__ import annotations

import shutil
import sqlite3
import time
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from . import db, telegram
from .config import DATA_DIR, TZ, env

IMAGES_DIR = DATA_DIR / "images"
SECRET_KEYS = ("yt_refresh_token",)  # 백업에서 빼는 값


def keep_days() -> int:
    return int(env("KEEP_DAYS", "30"))


def cleanup(now: datetime | None = None) -> tuple[int, int]:
    """(지운 폴더 수, 확보한 MB) 반환."""
    now = now or datetime.now()
    cutoff = now - timedelta(days=keep_days())
    removed, freed = 0, 0
    if not IMAGES_DIR.exists():
        return 0, 0
    for d in IMAGES_DIR.iterdir():
        if not d.is_dir():
            continue
        size = sum(f.stat().st_size for f in d.rglob("*") if f.is_file())
        pid = d.name.rsplit("-", 1)[-1]
        row = db.get(int(pid)) if pid.isdigit() else None
        if row is None:
            old = datetime.fromtimestamp(d.stat().st_mtime) < cutoff  # 기록 없는 폴더는 수정 시각으로
        elif row["status"] in ("published", "delivered", "discarded", "failed"):
            when = row["published_at"] or row["updated_at"]
            old = bool(when) and datetime.fromisoformat(when) < cutoff
        else:
            old = False  # 예약·검수 중인 글은 건드리지 않음
        if old:
            shutil.rmtree(d, ignore_errors=True)
            removed += 1
            freed += size
            continue
        # 오래 남을 필요 없는 작업 파일
        for f in list(d.glob("music-*.wav")) + list(d.glob("voice.wav")):
            if time.time() - f.stat().st_mtime > 3 * 86400:
                freed += f.stat().st_size
                f.unlink(missing_ok=True)
    return removed, freed // (1024 * 1024)


def disk_free() -> tuple[float, float]:
    """(남은 GB, 남은 %)"""
    u = shutil.disk_usage(DATA_DIR)
    return u.free / 1024 ** 3, u.free / u.total * 100


def backup_file() -> Path:
    """비밀값을 뺀 DB 복사본."""
    out = DATA_DIR / f"backup-{datetime.now():%Y%m%d}.db"
    out.unlink(missing_ok=True)
    src = sqlite3.connect(db.DB_PATH)
    dst = sqlite3.connect(out)
    try:
        src.backup(dst)
        dst.executemany("DELETE FROM kv WHERE k=?", [(k,) for k in SECRET_KEYS])
        dst.commit()
        dst.execute("VACUUM")
    finally:
        src.close()
        dst.close()
    return out


def status_text(channels: dict) -> str:
    from .posting import delivery_only
    gb, pct = disk_free()
    lines = ["✅ 정상 작동 중"]
    for ch in channels.values():
        if delivery_only():
            lines.append(f"[{ch.display_name}] 텔레그램으로 보낸 글 {len(db.by_status('delivered', ch.name))}개")
        else:
            lines.append(f"[{ch.display_name}] 예약 {len(db.by_status('approved', ch.name))}개 · "
                         f"검수 대기 {len(db.by_status('pending_review', ch.name))}개")
    lines.append(f"서버 저장공간 남은 양 {gb:.1f}GB ({pct:.0f}%)")
    if pct < 15:
        lines.append("⚠️ 저장공간이 얼마 안 남았어요. KEEP_DAYS 를 줄이거나 서버 디스크를 늘려 주세요.")
    return "\n".join(lines)


def daily_due(channels: dict, notify) -> None:
    """메인 루프에서 자주 불러도 하루 한 번만 실행된다."""
    now = datetime.now(ZoneInfo(TZ))
    key = f"daily_maint:{now.date()}"
    if now.hour < int(env("STATUS_HOUR", "9")) or db.kv_get(key):
        return
    db.kv_set(key, "1")
    removed, freed = cleanup()
    text = status_text(channels)
    if removed or freed:
        text += f"\n🧹 오래된 파일 정리: 폴더 {removed}개, {freed}MB"
    notify(text)
    try:
        f = backup_file()
        telegram.send_file(f, "📦 매일 백업(게시 기록·성과). 서버가 망가지면 이 파일로 되살릴 수 있어요.")
        f.unlink(missing_ok=True)
    except Exception as e:
        notify(f"백업 전송 실패: {e}")
