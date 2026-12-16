"""Configuration and paths for Steam Balance Radar (supports both source and PyInstaller frozen mode)."""

from __future__ import annotations

import os
import sys
from pathlib import Path

IS_FROZEN = bool(getattr(sys, "frozen", False))

if IS_FROZEN:
    # Keep persistent data/ right beside the .exe while reading bundled static assets from _MEIPASS
    BASE_DIR = Path(sys.executable).resolve().parent
    RESOURCE_DIR = Path(getattr(sys, "_MEIPASS", BASE_DIR))
    APP_DIR = RESOURCE_DIR / "app"
else:
    BASE_DIR = Path(__file__).resolve().parent.parent
    RESOURCE_DIR = BASE_DIR
    APP_DIR = BASE_DIR / "app"

STATIC_DIR = APP_DIR / "static"
DATA_DIR = BASE_DIR / "data"

HOST = os.environ.get("RADAR_HOST", "127.0.0.1")
PORT = int(os.environ.get("RADAR_PORT", "8765"))
DEFAULT_POLL_MINUTES = int(os.environ.get("RADAR_POLL_MINUTES", "15"))


def get_db_path() -> Path:
    """Resolve the active SQLite database path, honoring RADAR_DB_PATH for test isolation."""
    env_path = os.environ.get("RADAR_DB_PATH")
    if env_path:
        path = Path(env_path)
    else:
        path = DATA_DIR / "radar.db"
    path.parent.mkdir(parents=True, exist_ok=True)
    return path
