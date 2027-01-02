"""7-day live validation test cases repository."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from app.storage.connection import get_conn

def list_test_cases(db_path: str | Path | None = None) -> list[dict[str, Any]]:
    """List all 7-day recommendation validation test cases."""
    with get_conn(db_path) as conn:
        rows = conn.execute(
            """
            SELECT * FROM test_cases
            ORDER BY CASE WHEN status = 'pending' THEN 0 ELSE 1 END, id DESC
            """
        ).fetchall()
        return [dict(r) for r in rows]


def get_test_case(case_id: int, db_path: str | Path | None = None) -> dict[str, Any] | None:
    """Fetch a single test case by ID."""
    with get_conn(db_path) as conn:
        row = conn.execute("SELECT * FROM test_cases WHERE id = ?", (case_id,)).fetchone()
        return dict(row) if row else None


def create_test_case(data: dict[str, Any], db_path: str | Path | None = None) -> dict[str, Any]:
    """Insert a new 7-day paper-trading test case."""
    with get_conn(db_path) as conn:
        cur = conn.execute(
            """
            INSERT INTO test_cases (
                market_hash_name, name_cn, buy_platform, buy_price, quantity,
                target_steam_price, target_steam_net, predicted_ratio, predicted_score,
                predicted_verdict, strategy_goal, target_max_ratio, hold_days, created_at, settle_at,
                status, note
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?)
            """,
            (
                data["market_hash_name"],
                data["name_cn"],
                data["buy_platform"],
                data["buy_price"],
                data.get("quantity", 1),
                data.get("target_steam_price"),
                data.get("target_steam_net"),
                data.get("predicted_ratio"),
                data.get("predicted_score"),
                data.get("predicted_verdict", ""),
                data.get("strategy_goal", "safe"),
                data.get("target_max_ratio"),
                data.get("hold_days", 7),
                data["created_at"],
                data["settle_at"],
                data.get("note", ""),
            ),
        )
        row = conn.execute("SELECT * FROM test_cases WHERE id = ?", (cur.lastrowid,)).fetchone()
        return dict(row)


def update_test_case(
    case_id: int,
    updates: dict[str, Any],
    db_path: str | Path | None = None,
) -> dict[str, Any] | None:
    """Update allowed fields on a test case."""
    allowed = {
        "status",
        "actual_steam_sell_price",
        "actual_steam_net",
        "actual_ratio",
        "ratio_drift",
        "is_success",
        "settled_at",
        "settle_source",
        "note",
        "settle_at",
        "target_max_ratio",
    }
    fields = {k: v for k, v in updates.items() if k in allowed}
    if not fields:
        return get_test_case(case_id, db_path=db_path)
    set_clause = ", ".join(f"{k} = ?" for k in fields)
    values = list(fields.values()) + [case_id]
    with get_conn(db_path) as conn:
        conn.execute(f"UPDATE test_cases SET {set_clause} WHERE id = ?", values)
    return get_test_case(case_id, db_path=db_path)


def delete_test_case(case_id: int, db_path: str | Path | None = None) -> bool:
    """Delete a test case by ID."""
    with get_conn(db_path) as conn:
        cur = conn.execute("DELETE FROM test_cases WHERE id = ?", (case_id,))
        return cur.rowcount > 0
