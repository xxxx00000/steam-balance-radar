"""SQLite connection factory, default settings, and column migration helper."""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

from app.config import DEFAULT_POLL_MINUTES, get_db_path

DEFAULT_SETTINGS: dict[str, str] = {
    "provider_mode": "demo",
    "csqaq_token": "",
    "steamdt_api_key": "",
    "poll_interval_minutes": str(DEFAULT_POLL_MINUTES),
    "webhook_url": "",
    "steam_verify_enabled": "true",
    "last_sync_at": "",
    "last_sync_status": "idle",
    "last_sync_message": "",
    "auto_start": "false",
    "minimize_to_tray": "true",
    "catalog_target_items": "2000",
    "sync_batch_size": "500",
    "csqaq_page_cursor": "1",
    "steamdt_batch_cursor": "0",
    "last_synced_page": "0",
    "total_sync_pages": "4",
    "history_auto_enrich": "true",
    "history_target_items": "300",
    "last_history_enrich_at": "",
    "last_history_enrich_msg": "",
    "macro_market_json": "",
    "csqaq_ip_status": "",
}


def utc_now_iso() -> str:
    """Return the current UTC timestamp in ISO-8601 format."""
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _resolve_path(db_path: str | Path | None) -> Path:
    if db_path is not None:
        p = Path(db_path)
        p.parent.mkdir(parents=True, exist_ok=True)
        return p
    return get_db_path()


@contextmanager
def get_conn(db_path: str | Path | None = None) -> Iterator[sqlite3.Connection]:
    """Yield a configured SQLite connection with row factory and WAL mode."""
    path = _resolve_path(db_path)
    conn = sqlite3.connect(str(path), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _ensure_columns(conn: sqlite3.Connection, table: str, columns: dict[str, str]) -> None:
    """Idempotently add missing columns to an existing SQLite table."""
    existing = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    for col_name, col_type in columns.items():
        if col_name not in existing:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {col_name} {col_type}")
