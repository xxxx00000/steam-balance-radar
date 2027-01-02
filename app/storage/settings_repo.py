"""Settings key-value repository."""

from __future__ import annotations

from pathlib import Path

from app.storage.connection import DEFAULT_SETTINGS, get_conn

def get_all_settings(db_path: str | Path | None = None) -> dict[str, str]:
    """Fetch all settings merged over defaults."""
    result = dict(DEFAULT_SETTINGS)
    with get_conn(db_path) as conn:
        rows = conn.execute("SELECT key, value FROM settings").fetchall()
        for row in rows:
            result[row["key"]] = row["value"]
    return result


def get_setting(key: str, default: str = "", db_path: str | Path | None = None) -> str:
    """Fetch a single setting value."""
    with get_conn(db_path) as conn:
        row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        if row is not None:
            return str(row["value"])
    return DEFAULT_SETTINGS.get(key, default)


def update_settings(updates: dict[str, str], db_path: str | Path | None = None) -> None:
    """Persist multiple setting key-value pairs."""
    with get_conn(db_path) as conn:
        for key, value in updates.items():
            conn.execute(
                """
                INSERT INTO settings (key, value) VALUES (?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value
                """,
                (key, str(value)),
            )
