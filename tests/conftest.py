"""테스트용 설정: 실제 서버·API 에 연결하지 않도록 임시 폴더와 가짜 값을 쓴다."""
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

_tmp = tempfile.mkdtemp(prefix="cardnews-test-")
os.environ["DATA_DIR"] = str(Path(_tmp) / "data")
os.environ["INBOX_DIR"] = str(Path(_tmp) / "inbox")
os.environ.setdefault("TELEGRAM_BOT_TOKEN", "test")
os.environ.setdefault("TELEGRAM_CHAT_ID", "1")
os.environ.pop("DELIVERY_ONLY", None)  # 기본값(전달 모드)으로 테스트
