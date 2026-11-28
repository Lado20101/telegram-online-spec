from __future__ import annotations

import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.getenv("TG_TRACKER_DATA_DIR", str(BASE_DIR / "data")))
DB_PATH = Path(os.getenv("TG_TRACKER_DB_PATH", str(DATA_DIR / "tracker.db")))
SESSION_PATH = Path(os.getenv("TG_TRACKER_SESSION_PATH", str(DATA_DIR / "telegram_session")))
STATIC_DIR = BASE_DIR / "static"

DEFAULT_HOST = os.getenv("TG_TRACKER_HOST", "127.0.0.1")
DEFAULT_PORT = int(os.getenv("TG_TRACKER_PORT", "8080"))
DEFAULT_POLL_INTERVAL = int(os.getenv("TG_TRACKER_POLL_INTERVAL", "20"))
