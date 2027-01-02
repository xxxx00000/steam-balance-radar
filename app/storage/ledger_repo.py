"""Holdings T+7 cooldown ledger repository."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from app.storage.connection import get_conn

def list_holdings(db_path: str | Path | None = None) -> list[dict[str, Any]]:
    """List all holdings ordered by status and bought_at descending."""
    with get_conn(db_path) as conn:
        rows = conn.execute(
            """
            SELECT * FROM holdings
            ORDER BY CASE WHEN status = 'holding' THEN 0 ELSE 1 END, bought_at DESC, id DESC
            """
        ).fetchall()
        return [dict(r) for r in rows]


def get_holding(holding_id: int, db_path: str | Path | None = None) -> dict[str, Any] | None:
    """Fetch a single holding record."""
    with get_conn(db_path) as conn:
        row = conn.execute("SELECT * FROM holdings WHERE id = ?", (holding_id,)).fetchone()
        return dict(row) if row else None


def create_holding(data: dict[str, Any], db_path: str | Path | None = None) -> dict[str, Any]:
    """Create a new holding entry."""
    with get_conn(db_path) as conn:
        cur = conn.execute(
            """
            INSERT INTO holdings (
                market_hash_name, name_cn, buy_platform, buy_price, quantity,
                bought_at, trade_lock_days, status, note
            ) VALUES (?, ?, ?, ?, ?, ?, ?, 'holding', ?)
            """,
            (
                data["market_hash_name"],
                data["name_cn"],
                data["buy_platform"],
                data["buy_price"],
                data.get("quantity", 1),
                data.get("bought_at") or utc_now_iso(),
                data.get("trade_lock_days", 7),
                data.get("note", ""),
            ),
        )
        row = conn.execute("SELECT * FROM holdings WHERE id = ?", (cur.lastrowid,)).fetchone()
        return dict(row)


def update_holding(
    holding_id: int,
    updates: dict[str, Any],
    db_path: str | Path | None = None,
) -> dict[str, Any] | None:
    """Update holding fields."""
    allowed = {
        "buy_platform",
        "buy_price",
        "quantity",
        "bought_at",
        "trade_lock_days",
        "status",
        "sold_steam_price",
        "sold_net_proceeds",
        "sold_at",
        "note",
    }
    fields = {k: v for k, v in updates.items() if k in allowed}
    if not fields:
        return get_holding(holding_id, db_path=db_path)
    set_clause = ", ".join(f"{k} = ?" for k in fields)
    values = list(fields.values()) + [holding_id]
    with get_conn(db_path) as conn:
        conn.execute(f"UPDATE holdings SET {set_clause} WHERE id = ?", values)
    return get_holding(holding_id, db_path=db_path)


def delete_holding(holding_id: int, db_path: str | Path | None = None) -> bool:
    """Delete a holding by ID."""
    with get_conn(db_path) as conn:
        cur = conn.execute("DELETE FROM holdings WHERE id = ?", (holding_id,))
        return cur.rowcount > 0
