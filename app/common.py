"""여러 모듈이 같이 쓰는 것: 켜진 채널 목록, 텔레그램 알림, 뒤에서 오래 걸리는 작업 돌리기."""
from __future__ import annotations

import threading
import traceback

from . import telegram
from .config import DATA_DIR, Channel, load_channels

CHANNELS: dict[str, Channel] = load_channels()

# 작업 중 표시. scripts/auto-update.sh 는 이 파일이 있으면 재시작을 미루고, main.py 는 시작할 때 끊긴 작업을 알린다.
BUSY_FILE = DATA_DIR / "busy"
work_lock = threading.Lock()  # 오래 걸리는 작업(/collect, /tip 등)은 한 번에 하나씩


def notify(text: str) -> None:
    try:
        telegram.send_text(text)
    except Exception as e:
        print(f"[notify] {e}\n{text}")


def background(name: str, fn) -> bool:
    """fn 을 뒤에서 실행. 이미 다른 작업 중이면 False."""
    if not work_lock.acquire(blocking=False):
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
            notify(f"{name} 중 오류: {e}")
        finally:
            BUSY_FILE.unlink(missing_ok=True)
            work_lock.release()

    threading.Thread(target=run, daemon=True).start()
    return True
