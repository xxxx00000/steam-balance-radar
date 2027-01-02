"""Alert rules and events repository."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from app.storage.connection import get_conn, utc_now_iso

def list_alert_rules(db_path: str | Path | None = None) -> list[dict[str, Any]]:
    """List all alert rules joined with Chinese item names if available."""
    with get_conn(db_path) as conn:
        rows = conn.execute(
            """
            SELECT r.*, COALESCE(i.name_cn, r.market_hash_name) AS name_cn
            FROM alert_rules r
            LEFT JOIN items i ON r.market_hash_name = i.market_hash_name
            ORDER BY r.id DESC
            """
        ).fetchall()
        return [dict(r) for r in rows]


def create_alert_rule(
    market_hash_name: str,
    rule_type: str,
    platform: str,
    threshold: float,
    note: str = "",
    enabled: bool = True,
    db_path: str | Path | None = None,
) -> dict[str, Any]:
    """Insert a new alert rule and return it."""
    now = utc_now_iso()
    with get_conn(db_path) as conn:
        cur = conn.execute(
            """
            INSERT INTO alert_rules (
                market_hash_name, rule_type, platform, threshold, enabled, note, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (market_hash_name, rule_type, platform, threshold, 1 if enabled else 0, note, now),
        )
        rule_id = cur.lastrowid
        row = conn.execute(
            """
            SELECT r.*, COALESCE(i.name_cn, r.market_hash_name) AS name_cn
            FROM alert_rules r
            LEFT JOIN items i ON r.market_hash_name = i.market_hash_name
            WHERE r.id = ?
            """,
            (rule_id,),
        ).fetchone()
        return dict(row)


def update_alert_rule(
    rule_id: int,
    updates: dict[str, Any],
    db_path: str | Path | None = None,
) -> dict[str, Any] | None:
    """Update allowed fields of an alert rule."""
    allowed = {"enabled", "threshold", "platform", "rule_type", "note", "last_triggered_at"}
    fields = {k: v for k, v in updates.items() if k in allowed}
    if not fields:
        return get_alert_rule(rule_id, db_path=db_path)
    if "enabled" in fields:
        fields["enabled"] = 1 if fields["enabled"] else 0
    set_clause = ", ".join(f"{k} = ?" for k in fields)
    values = list(fields.values()) + [rule_id]
    with get_conn(db_path) as conn:
        conn.execute(f"UPDATE alert_rules SET {set_clause} WHERE id = ?", values)
    return get_alert_rule(rule_id, db_path=db_path)


def get_alert_rule(rule_id: int, db_path: str | Path | None = None) -> dict[str, Any] | None:
    """Fetch a single alert rule by ID."""
    with get_conn(db_path) as conn:
        row = conn.execute(
            """
            SELECT r.*, COALESCE(i.name_cn, r.market_hash_name) AS name_cn
            FROM alert_rules r
            LEFT JOIN items i ON r.market_hash_name = i.market_hash_name
            WHERE r.id = ?
            """,
            (rule_id,),
        ).fetchone()
        return dict(row) if row else None


def delete_alert_rule(rule_id: int, db_path: str | Path | None = None) -> bool:
    """Delete an alert rule by ID."""
    with get_conn(db_path) as conn:
        cur = conn.execute("DELETE FROM alert_rules WHERE id = ?", (rule_id,))
        return cur.rowcount > 0


def create_alert_event(
    rule_id: int | None,
    market_hash_name: str,
    title: str,
    message: str,
    metric_value: float | None = None,
    db_path: str | Path | None = None,
) -> dict[str, Any]:
    """Record a triggered alert event."""
    now = utc_now_iso()
    with get_conn(db_path) as conn:
        cur = conn.execute(
            """
            INSERT INTO alert_events (
                rule_id, market_hash_name, title, message, metric_value, is_read, created_at
            ) VALUES (?, ?, ?, ?, ?, 0, ?)
            """,
            (rule_id, market_hash_name, title, message, metric_value, now),
        )
        row = conn.execute("SELECT * FROM alert_events WHERE id = ?", (cur.lastrowid,)).fetchone()
        return dict(row)


def list_alert_events(limit: int = 100, db_path: str | Path | None = None) -> list[dict[str, Any]]:
    """Return recent alert events."""
    with get_conn(db_path) as conn:
        rows = conn.execute(
            """
            SELECT e.*, COALESCE(i.name_cn, e.market_hash_name) AS name_cn
            FROM alert_events e
            LEFT JOIN items i ON e.market_hash_name = i.market_hash_name
            ORDER BY e.id DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
        return [dict(r) for r in rows]


def count_unread_alerts(db_path: str | Path | None = None) -> int:
    """Count unread alert events."""
    with get_conn(db_path) as conn:
        row = conn.execute("SELECT COUNT(*) AS cnt FROM alert_events WHERE is_read = 0").fetchone()
        return int(row["cnt"]) if row else 0



def mark_all_alerts_read(db_path: str | Path | None = None) -> int:
    """Mark all unread alert events as read."""
    with get_conn(db_path) as conn:
        cur = conn.execute("UPDATE alert_events SET is_read = 1 WHERE is_read = 0")
        return cur.rowcount
