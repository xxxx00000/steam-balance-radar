"""SQLite database initialization, idempotent migrations, and repository helpers."""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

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


def init_db(db_path: str | Path | None = None) -> None:
    """Create database schema, apply idempotent column migrations, and seed defaults."""
    with get_conn(db_path) as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS items (
                market_hash_name TEXT PRIMARY KEY,
                name_cn TEXT NOT NULL,
                category TEXT,
                rarity TEXT,
                csqaq_good_id INTEGER,
                uuyp_id TEXT,
                buff_id TEXT,
                c5_id TEXT,
                image_url TEXT,
                updated_at TEXT
            );

            CREATE TABLE IF NOT EXISTS price_snapshots (
                market_hash_name TEXT PRIMARY KEY,
                steam_sell_price REAL,
                steam_buy_price REAL,
                steam_volume_24h INTEGER,
                steam_buy_num INTEGER,
                steam_sell_num INTEGER,
                steam_median_price REAL,
                steam_live_volume_24h INTEGER,
                steam_verified_at TEXT,
                steam_price_source TEXT,
                steam_price_updated_at TEXT,
                uuyp_sell_price REAL,
                uuyp_buy_price REAL,
                uuyp_sell_num INTEGER,
                eco_sell_price REAL,
                eco_sell_num INTEGER,
                buff_sell_price REAL,
                buff_sell_num INTEGER,
                c5_sell_price REAL,
                c5_sell_num INTEGER,
                c5_updated_at TEXT,
                change_1d_hint REAL,
                change_7d_hint REAL,
                change_30d_hint REAL,
                source TEXT,
                updated_at TEXT
            );

            CREATE TABLE IF NOT EXISTS history_candles (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                market_hash_name TEXT NOT NULL,
                candle_date TEXT NOT NULL,
                steam_price REAL,
                uuyp_price REAL,
                eco_price REAL,
                buff_price REAL,
                volume INTEGER,
                source TEXT DEFAULT '',
                UNIQUE(market_hash_name, candle_date)
            );

            CREATE INDEX IF NOT EXISTS idx_history_item_date
                ON history_candles(market_hash_name, candle_date);

            CREATE TABLE IF NOT EXISTS alert_rules (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                market_hash_name TEXT NOT NULL,
                rule_type TEXT NOT NULL,
                platform TEXT NOT NULL DEFAULT 'best',
                threshold REAL NOT NULL,
                enabled INTEGER NOT NULL DEFAULT 1,
                note TEXT DEFAULT '',
                created_at TEXT NOT NULL,
                last_triggered_at TEXT
            );

            CREATE TABLE IF NOT EXISTS alert_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                rule_id INTEGER,
                market_hash_name TEXT NOT NULL,
                title TEXT NOT NULL,
                message TEXT NOT NULL,
                metric_value REAL,
                is_read INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS holdings (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                market_hash_name TEXT NOT NULL,
                name_cn TEXT NOT NULL,
                buy_platform TEXT NOT NULL,
                buy_price REAL NOT NULL,
                quantity INTEGER NOT NULL DEFAULT 1,
                bought_at TEXT NOT NULL,
                trade_lock_days INTEGER NOT NULL DEFAULT 7,
                status TEXT NOT NULL DEFAULT 'holding',
                sold_steam_price REAL,
                sold_net_proceeds REAL,
                sold_at TEXT,
                note TEXT DEFAULT ''
            );

            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS csqaq_id_cache (
                csqaq_good_id INTEGER PRIMARY KEY,
                market_hash_name TEXT NOT NULL,
                name_cn TEXT DEFAULT '',
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS test_cases (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                market_hash_name TEXT NOT NULL,
                name_cn TEXT NOT NULL,
                buy_platform TEXT NOT NULL,
                buy_price REAL NOT NULL,
                quantity INTEGER NOT NULL DEFAULT 1,
                target_steam_price REAL,
                target_steam_net REAL,
                predicted_ratio REAL,
                predicted_score REAL,
                predicted_verdict TEXT DEFAULT '',
                strategy_goal TEXT DEFAULT 'safe',
                target_max_ratio REAL,
                hold_days INTEGER NOT NULL DEFAULT 7,
                created_at TEXT NOT NULL,
                settle_at TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                actual_steam_sell_price REAL,
                actual_steam_net REAL,
                actual_ratio REAL,
                ratio_drift REAL,
                is_success INTEGER,
                settled_at TEXT,
                settle_source TEXT DEFAULT '',
                note TEXT DEFAULT ''
            );
            """
        )

        # Safe migrations for pre-existing databases
        _ensure_columns(
            conn,
            "items",
            {
                "uuyp_id": "TEXT",
                "buff_id": "TEXT",
                "c5_id": "TEXT",
                "history_90d_fetched_at": "TEXT",
            },
        )
        # Idempotently backfill existing 90d-fetched items so already-fetched sparse items aren't retried in a loop
        conn.execute(
            """
            UPDATE items
            SET history_90d_fetched_at = COALESCE(NULLIF(updated_at, ''), ?)
            WHERE (history_90d_fetched_at IS NULL OR history_90d_fetched_at = '')
              AND market_hash_name IN (
                  SELECT market_hash_name
                  FROM history_candles
                  WHERE COALESCE(source, '') != 'demo'
                  GROUP BY market_hash_name
                  HAVING COUNT(*) >= 60
              )
            """,
            (utc_now_iso(),),
        )
        _ensure_columns(
            conn,
            "price_snapshots",
            {
                "c5_sell_price": "REAL",
                "c5_sell_num": "INTEGER",
                "c5_updated_at": "TEXT",
                "steam_buy_num": "INTEGER",
                "steam_sell_num": "INTEGER",
                "steam_median_price": "REAL",
                "steam_live_volume_24h": "INTEGER",
                "steam_turnover_24h": "INTEGER",
                "steam_avg_7d": "REAL",
                "buff_avg_7d": "REAL",
                "uuyp_avg_7d": "REAL",
                "c5_avg_7d": "REAL",
                "avg_7d_updated_at": "TEXT",
                "steam_buy_updated_at": "TEXT",
                "uuyp_updated_at": "TEXT",
                "buff_updated_at": "TEXT",
                "steam_verified_at": "TEXT",
                "steam_price_source": "TEXT",
                "steam_price_updated_at": "TEXT",
                "change_1d_hint": "REAL",
                "change_7d_hint": "REAL",
                "change_30d_hint": "REAL",
            },
        )
        _ensure_columns(
            conn,
            "history_candles",
            {
                "source": "TEXT",
                "steam_high": "REAL",
                "steam_low": "REAL",
                "c5_price": "REAL",
            },
        )
        # Clean cross-source mismatched legacy Steam buy orders (>14% fake spread or inverted)
        conn.execute(
            """
            UPDATE price_snapshots
            SET steam_buy_price = NULL,
                steam_buy_updated_at = NULL
            WHERE steam_buy_price IS NOT NULL
              AND steam_sell_price IS NOT NULL
              AND (
                  steam_buy_price > steam_sell_price
                  OR (
                      steam_buy_updated_at IS NULL
                      AND steam_price_source = 'steamdt'
                      AND (steam_sell_price - steam_buy_price) / steam_sell_price > 0.14
                  )
              )
            """
        )
        conn.execute(
            """
            UPDATE price_snapshots
            SET uuyp_updated_at = COALESCE(uuyp_updated_at, updated_at)
            WHERE uuyp_updated_at IS NULL AND uuyp_sell_price IS NOT NULL
            """
        )
        conn.execute(
            """
            UPDATE price_snapshots
            SET buff_updated_at = COALESCE(buff_updated_at, updated_at)
            WHERE buff_updated_at IS NULL AND buff_sell_price IS NOT NULL
            """
        )
        conn.execute(
            """
            UPDATE price_snapshots
            SET steam_buy_updated_at = COALESCE(steam_buy_updated_at, updated_at)
            WHERE steam_buy_updated_at IS NULL
              AND steam_buy_price IS NOT NULL
              AND COALESCE(steam_price_source, '') != 'steamdt'
            """
        )
        conn.execute(
            """
            UPDATE price_snapshots
            SET steam_price_source = CASE
                    WHEN source LIKE '%steamdt%' THEN 'steamdt'
                    ELSE source
                END,
                steam_price_updated_at = COALESCE(steam_price_updated_at, updated_at)
            WHERE steam_price_source IS NULL
              AND steam_sell_price IS NOT NULL
              AND source IS NOT NULL
            """
        )
        conn.execute(
            """
            UPDATE price_snapshots
            SET c5_updated_at = updated_at
            WHERE c5_updated_at IS NULL
              AND c5_sell_price IS NOT NULL
              AND source LIKE '%steamdt%'
            """
        )
        _ensure_columns(
            conn,
            "history_candles",
            {
                "source": "TEXT",
            },
        )
        _ensure_columns(
            conn,
            "test_cases",
            {
                "target_max_ratio": "REAL",
            },
        )
        # Idempotently scrub legacy snapshot-polluted candle volumes equal to steam_buy_num
        conn.execute(
            """
            UPDATE history_candles
            SET volume = NULL
            WHERE volume IS NOT NULL
              AND EXISTS (
                  SELECT 1 FROM price_snapshots p
                  WHERE p.market_hash_name = history_candles.market_hash_name
                    AND p.steam_buy_num IS NOT NULL
                    AND history_candles.volume = p.steam_buy_num
                    AND p.steam_buy_num > COALESCE(p.steam_sell_num, 0) * 3
              )
            """
        )

        for key, value in DEFAULT_SETTINGS.items():
            conn.execute(
                "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)",
                (key, value),
            )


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


def count_items(db_path: str | Path | None = None) -> int:
    """Return total catalog items stored in DB."""
    with get_conn(db_path) as conn:
        row = conn.execute("SELECT COUNT(*) AS cnt FROM items").fetchone()
        return int(row["cnt"]) if row else 0


def count_items_with_avg7d(db_path: str | Path | None = None) -> int:
    """Return count of items having a valid Steam 7-day average transaction price."""
    with get_conn(db_path) as conn:
        row = conn.execute(
            "SELECT COUNT(*) AS cnt FROM price_snapshots WHERE steam_avg_7d IS NOT NULL AND steam_avg_7d > 0"
        ).fetchone()
        return int(row["cnt"]) if row else 0


def count_deep_history_items(min_steam_days: int = 30, db_path: str | Path | None = None) -> int:
    """Return count of items having at least min_steam_days valid Steam price candles."""
    with get_conn(db_path) as conn:
        row = conn.execute(
            """
            SELECT COUNT(*) AS cnt FROM (
                SELECT market_hash_name
                FROM history_candles
                WHERE steam_price IS NOT NULL AND steam_price > 0
                GROUP BY market_hash_name
                HAVING COUNT(*) >= ?
            )
            """,
            (int(min_steam_days),),
        ).fetchone()
        return int(row["cnt"]) if row else 0


def count_items_with_avg7d(db_path: str | Path | None = None) -> int:
    """Return count of items having a valid Steam 7-day average transaction price."""
    with get_conn(db_path) as conn:
        row = conn.execute(
            "SELECT COUNT(*) AS cnt FROM price_snapshots WHERE steam_avg_7d IS NOT NULL AND steam_avg_7d > 0"
        ).fetchone()
        return int(row["cnt"]) if row else 0


def mark_item_history_90d_fetched(
    market_hash_name: str,
    fetched_at: str | None = None,
    db_path: str | Path | None = None,
) -> None:
    """Record timestamp of last 90-day CSQAQ history attempt so sparse items are skipped cleanly."""
    ts = fetched_at or utc_now_iso()
    with get_conn(db_path) as conn:
        conn.execute(
            "UPDATE items SET history_90d_fetched_at = ? WHERE market_hash_name = ?",
            (ts, market_hash_name),
        )


def clear_demo_market_data(db_path: str | Path | None = None) -> None:
    """Remove leftover demo snapshots, synthetic demo candles, and corrupted demo fields when using live APIs."""
    with get_conn(db_path) as conn:
        demo_names = [
            r["market_hash_name"]
            for r in conn.execute("SELECT market_hash_name FROM price_snapshots WHERE source = 'demo'").fetchall()
        ]
        if demo_names:
            placeholders = ",".join("?" for _ in demo_names)
            conn.execute(f"DELETE FROM history_candles WHERE market_hash_name IN ({placeholders})", demo_names)
            conn.execute(f"DELETE FROM price_snapshots WHERE market_hash_name IN ({placeholders})", demo_names)

        # Purge synthetic demo candles (including legacy rows where eco_price was previously nulled out)
        conn.execute(
            """
            DELETE FROM history_candles
            WHERE source = 'demo'
               OR eco_price IS NOT NULL
               OR (buff_price IS NOT NULL AND candle_date < date('now') AND COALESCE(source, '') = '')
            """
        )
        # Clear any stale demo eco prices and impossible inverted steam_buy_price > steam_sell_price
        conn.execute("UPDATE price_snapshots SET eco_sell_price = NULL, eco_sell_num = NULL WHERE source != 'demo'")
        conn.execute(
            """
            UPDATE price_snapshots
            SET steam_buy_price = NULL
            WHERE steam_buy_price IS NOT NULL
              AND steam_sell_price IS NOT NULL
              AND steam_buy_price > steam_sell_price
            """
        )
        conn.execute(
            """
            DELETE FROM items
            WHERE market_hash_name NOT IN (SELECT market_hash_name FROM price_snapshots)
              AND market_hash_name NOT IN (SELECT market_hash_name FROM holdings)
              AND market_hash_name NOT IN (SELECT market_hash_name FROM alert_rules)
              AND market_hash_name NOT IN (SELECT market_hash_name FROM test_cases)
            """
        )


def upsert_items_and_snapshots(
    items_data: list[dict[str, Any]],
    snapshots_data: list[dict[str, Any]],
    db_path: str | Path | None = None,
) -> None:
    """Batch upsert items metadata and latest price snapshots without wiping existing optional fields."""
    if not items_data and not snapshots_data:
        return
    with get_conn(db_path) as conn:
        if items_data:
            conn.executemany(
                """
                INSERT INTO items (
                    market_hash_name, name_cn, category, rarity, csqaq_good_id,
                    uuyp_id, buff_id, c5_id, image_url, updated_at
                ) VALUES (
                    :market_hash_name, :name_cn, :category, :rarity, :csqaq_good_id,
                    :uuyp_id, :buff_id, :c5_id, :image_url, :updated_at
                )
                ON CONFLICT(market_hash_name) DO UPDATE SET
                    name_cn = CASE
                        WHEN excluded.name_cn IS NOT NULL AND excluded.name_cn != '' THEN excluded.name_cn
                        ELSE items.name_cn
                    END,
                    category = COALESCE(NULLIF(excluded.category, ''), items.category),
                    rarity = COALESCE(NULLIF(excluded.rarity, ''), items.rarity),
                    csqaq_good_id = COALESCE(excluded.csqaq_good_id, items.csqaq_good_id),
                    uuyp_id = COALESCE(NULLIF(excluded.uuyp_id, ''), items.uuyp_id),
                    buff_id = COALESCE(NULLIF(excluded.buff_id, ''), items.buff_id),
                    c5_id = COALESCE(NULLIF(excluded.c5_id, ''), items.c5_id),
                    image_url = COALESCE(NULLIF(excluded.image_url, ''), items.image_url),
                    updated_at = excluded.updated_at
                """,
                items_data,
            )
        if snapshots_data:
            normalized_snaps = []
            for row in snapshots_data:
                has_steam = row.get("steam_sell_price") is not None
                has_c5 = row.get("c5_sell_price") is not None
                raw_src = str(row.get("source") or "")
                inferred_steam_src = row.get("steam_price_source") or (
                    ("steamdt" if "steamdt" in raw_src else raw_src) if has_steam else None
                )
                normalized_snaps.append(
                    {
                        **row,
                        "steam_sell_num": row.get("steam_sell_num"),
                        "steam_median_price": row.get("steam_median_price"),
                        "steam_live_volume_24h": row.get("steam_live_volume_24h"),
                        "steam_turnover_24h": row.get("steam_turnover_24h"),
                        "steam_avg_7d": row.get("steam_avg_7d"),
                        "buff_avg_7d": row.get("buff_avg_7d"),
                        "uuyp_avg_7d": row.get("uuyp_avg_7d"),
                        "c5_avg_7d": row.get("c5_avg_7d"),
                        "avg_7d_updated_at": row.get("avg_7d_updated_at")
                        or (
                            row.get("updated_at")
                            if any(row.get(k) is not None for k in ("steam_avg_7d", "buff_avg_7d", "uuyp_avg_7d", "c5_avg_7d"))
                            else None
                        ),
                        "steam_buy_updated_at": row.get("steam_buy_updated_at")
                        or (row.get("updated_at") if row.get("steam_buy_price") is not None else None),
                        "uuyp_updated_at": row.get("uuyp_updated_at")
                        or (row.get("updated_at") if row.get("uuyp_sell_price") is not None else None),
                        "buff_updated_at": row.get("buff_updated_at")
                        or (row.get("updated_at") if row.get("buff_sell_price") is not None else None),
                        "steam_verified_at": row.get("steam_verified_at"),
                        "steam_price_source": inferred_steam_src,
                        "steam_price_updated_at": row.get("steam_price_updated_at") or (row.get("updated_at") if has_steam else None),
                        "c5_updated_at": row.get("c5_updated_at") or (row.get("updated_at") if has_c5 else None),
                    }
                )
            conn.executemany(
                """
                INSERT INTO price_snapshots (
                    market_hash_name, steam_sell_price, steam_buy_price, steam_volume_24h, steam_buy_num,
                    steam_sell_num, steam_median_price, steam_live_volume_24h, steam_turnover_24h,
                    steam_avg_7d, buff_avg_7d, uuyp_avg_7d, c5_avg_7d, avg_7d_updated_at,
                    steam_buy_updated_at, uuyp_updated_at, buff_updated_at,
                    steam_verified_at, steam_price_source, steam_price_updated_at,
                    uuyp_sell_price, uuyp_buy_price, uuyp_sell_num,
                    eco_sell_price, eco_sell_num,
                    buff_sell_price, buff_sell_num,
                    c5_sell_price, c5_sell_num, c5_updated_at,
                    change_1d_hint, change_7d_hint, change_30d_hint,
                    source, updated_at
                ) VALUES (
                    :market_hash_name, :steam_sell_price, :steam_buy_price, :steam_volume_24h, :steam_buy_num,
                    :steam_sell_num, :steam_median_price, :steam_live_volume_24h, :steam_turnover_24h,
                    :steam_avg_7d, :buff_avg_7d, :uuyp_avg_7d, :c5_avg_7d, :avg_7d_updated_at,
                    :steam_buy_updated_at, :uuyp_updated_at, :buff_updated_at,
                    :steam_verified_at, :steam_price_source, :steam_price_updated_at,
                    :uuyp_sell_price, :uuyp_buy_price, :uuyp_sell_num,
                    :eco_sell_price, :eco_sell_num,
                    :buff_sell_price, :buff_sell_num,
                    :c5_sell_price, :c5_sell_num, :c5_updated_at,
                    :change_1d_hint, :change_7d_hint, :change_30d_hint,
                    :source, :updated_at
                )
                ON CONFLICT(market_hash_name) DO UPDATE SET
                    steam_sell_price = CASE
                        WHEN price_snapshots.steam_sell_price IS NOT NULL
                             AND price_snapshots.steam_price_source IN ('steamdt', 'steam_live')
                             AND price_snapshots.steam_price_updated_at IS NOT NULL
                             AND (julianday(excluded.updated_at) - julianday(price_snapshots.steam_price_updated_at)) <= 0.25
                             AND COALESCE(excluded.steam_price_source, excluded.source) = 'csqaq'
                        THEN price_snapshots.steam_sell_price
                        ELSE COALESCE(excluded.steam_sell_price, price_snapshots.steam_sell_price)
                    END,
                    steam_buy_price = CASE
                        WHEN excluded.steam_buy_price IS NOT NULL AND excluded.steam_buy_price > 0
                             AND (excluded.steam_sell_price IS NULL OR excluded.steam_buy_price <= excluded.steam_sell_price)
                        THEN excluded.steam_buy_price
                        WHEN excluded.steam_buy_price IS NULL AND excluded.steam_sell_price IS NOT NULL
                             AND price_snapshots.steam_buy_price IS NOT NULL
                             AND price_snapshots.steam_buy_updated_at IS NOT NULL
                             AND ABS(julianday(excluded.updated_at) - julianday(price_snapshots.steam_buy_updated_at)) <= 0.25
                             AND price_snapshots.steam_buy_price <= excluded.steam_sell_price
                             AND ABS(excluded.steam_sell_price - COALESCE(price_snapshots.steam_sell_price, excluded.steam_sell_price)) / MAX(0.01, excluded.steam_sell_price) <= 0.05
                        THEN price_snapshots.steam_buy_price
                        WHEN excluded.steam_buy_price IS NULL AND excluded.steam_sell_price IS NOT NULL
                        THEN NULL
                        ELSE price_snapshots.steam_buy_price
                    END,
                    steam_buy_updated_at = CASE
                        WHEN excluded.steam_buy_price IS NOT NULL AND excluded.steam_buy_price > 0
                             AND (excluded.steam_sell_price IS NULL OR excluded.steam_buy_price <= excluded.steam_sell_price)
                        THEN COALESCE(excluded.steam_buy_updated_at, excluded.updated_at)
                        WHEN excluded.steam_buy_price IS NULL AND excluded.steam_sell_price IS NOT NULL
                             AND price_snapshots.steam_buy_price IS NOT NULL
                             AND price_snapshots.steam_buy_updated_at IS NOT NULL
                             AND ABS(julianday(excluded.updated_at) - julianday(price_snapshots.steam_buy_updated_at)) <= 0.25
                             AND price_snapshots.steam_buy_price <= excluded.steam_sell_price
                             AND ABS(excluded.steam_sell_price - COALESCE(price_snapshots.steam_sell_price, excluded.steam_sell_price)) / MAX(0.01, excluded.steam_sell_price) <= 0.05
                        THEN price_snapshots.steam_buy_updated_at
                        WHEN excluded.steam_buy_price IS NULL AND excluded.steam_sell_price IS NOT NULL
                        THEN NULL
                        ELSE price_snapshots.steam_buy_updated_at
                    END,
                    steam_sell_num = CASE
                        WHEN price_snapshots.steam_sell_num IS NOT NULL
                             AND price_snapshots.steam_price_source IN ('steamdt', 'steam_live')
                             AND price_snapshots.steam_price_updated_at IS NOT NULL
                             AND (julianday(excluded.updated_at) - julianday(price_snapshots.steam_price_updated_at)) <= 0.25
                             AND COALESCE(excluded.steam_price_source, excluded.source) = 'csqaq'
                        THEN price_snapshots.steam_sell_num
                        ELSE COALESCE(excluded.steam_sell_num, price_snapshots.steam_sell_num)
                    END,
                    steam_price_source = CASE
                        WHEN price_snapshots.steam_sell_price IS NOT NULL
                             AND price_snapshots.steam_price_source IN ('steamdt', 'steam_live')
                             AND price_snapshots.steam_price_updated_at IS NOT NULL
                             AND (julianday(excluded.updated_at) - julianday(price_snapshots.steam_price_updated_at)) <= 0.25
                             AND COALESCE(excluded.steam_price_source, excluded.source) = 'csqaq'
                        THEN price_snapshots.steam_price_source
                        ELSE COALESCE(excluded.steam_price_source, price_snapshots.steam_price_source)
                    END,
                    steam_price_updated_at = CASE
                        WHEN price_snapshots.steam_sell_price IS NOT NULL
                             AND price_snapshots.steam_price_source IN ('steamdt', 'steam_live')
                             AND price_snapshots.steam_price_updated_at IS NOT NULL
                             AND (julianday(excluded.updated_at) - julianday(price_snapshots.steam_price_updated_at)) <= 0.25
                             AND COALESCE(excluded.steam_price_source, excluded.source) = 'csqaq'
                        THEN price_snapshots.steam_price_updated_at
                        ELSE COALESCE(excluded.steam_price_updated_at, price_snapshots.steam_price_updated_at)
                    END,
                    steam_median_price = COALESCE(excluded.steam_median_price, price_snapshots.steam_median_price),
                    steam_live_volume_24h = COALESCE(excluded.steam_live_volume_24h, price_snapshots.steam_live_volume_24h),
                    steam_turnover_24h = COALESCE(excluded.steam_turnover_24h, price_snapshots.steam_turnover_24h),
                    steam_avg_7d = COALESCE(excluded.steam_avg_7d, price_snapshots.steam_avg_7d),
                    buff_avg_7d = COALESCE(excluded.buff_avg_7d, price_snapshots.buff_avg_7d),
                    uuyp_avg_7d = COALESCE(excluded.uuyp_avg_7d, price_snapshots.uuyp_avg_7d),
                    c5_avg_7d = COALESCE(excluded.c5_avg_7d, price_snapshots.c5_avg_7d),
                    avg_7d_updated_at = COALESCE(excluded.avg_7d_updated_at, price_snapshots.avg_7d_updated_at),
                    steam_verified_at = COALESCE(excluded.steam_verified_at, price_snapshots.steam_verified_at),
                    steam_volume_24h = COALESCE(excluded.steam_volume_24h, price_snapshots.steam_volume_24h),
                    steam_buy_num = COALESCE(excluded.steam_buy_num, price_snapshots.steam_buy_num),
                    uuyp_sell_price = COALESCE(excluded.uuyp_sell_price, price_snapshots.uuyp_sell_price),
                    uuyp_buy_price = COALESCE(excluded.uuyp_buy_price, price_snapshots.uuyp_buy_price),
                    uuyp_sell_num = COALESCE(excluded.uuyp_sell_num, price_snapshots.uuyp_sell_num),
                    uuyp_updated_at = CASE
                        WHEN excluded.uuyp_sell_price IS NOT NULL THEN COALESCE(excluded.uuyp_updated_at, excluded.updated_at)
                        ELSE price_snapshots.uuyp_updated_at
                    END,
                    eco_sell_price = COALESCE(excluded.eco_sell_price, price_snapshots.eco_sell_price),
                    eco_sell_num = COALESCE(excluded.eco_sell_num, price_snapshots.eco_sell_num),
                    buff_sell_price = COALESCE(excluded.buff_sell_price, price_snapshots.buff_sell_price),
                    buff_sell_num = COALESCE(excluded.buff_sell_num, price_snapshots.buff_sell_num),
                    buff_updated_at = CASE
                        WHEN excluded.buff_sell_price IS NOT NULL THEN COALESCE(excluded.buff_updated_at, excluded.updated_at)
                        ELSE price_snapshots.buff_updated_at
                    END,
                    c5_sell_price = COALESCE(excluded.c5_sell_price, price_snapshots.c5_sell_price),
                    c5_sell_num = COALESCE(excluded.c5_sell_num, price_snapshots.c5_sell_num),
                    c5_updated_at = CASE
                        WHEN excluded.c5_sell_price IS NOT NULL THEN COALESCE(excluded.c5_updated_at, excluded.updated_at)
                        ELSE price_snapshots.c5_updated_at
                    END,
                    change_1d_hint = COALESCE(excluded.change_1d_hint, price_snapshots.change_1d_hint),
                    change_7d_hint = COALESCE(excluded.change_7d_hint, price_snapshots.change_7d_hint),
                    change_30d_hint = COALESCE(excluded.change_30d_hint, price_snapshots.change_30d_hint),
                    source = excluded.source,
                    updated_at = excluded.updated_at
                """,
                normalized_snaps,
            )


def upsert_candles(candles_data: list[dict[str, Any]], db_path: str | Path | None = None) -> None:
    """Batch upsert daily history candles including OHLC Steam bands and C5 closes."""
    if not candles_data:
        return
    normalized = [
        {
            "market_hash_name": c["market_hash_name"],
            "candle_date": c["candle_date"],
            "steam_price": c.get("steam_price"),
            "steam_high": c.get("steam_high"),
            "steam_low": c.get("steam_low"),
            "uuyp_price": c.get("uuyp_price"),
            "eco_price": c.get("eco_price"),
            "buff_price": c.get("buff_price"),
            "c5_price": c.get("c5_price"),
            "volume": c.get("volume"),
            "source": str(c.get("source") or ""),
        }
        for c in candles_data
    ]
    with get_conn(db_path) as conn:
        conn.executemany(
            """
            INSERT INTO history_candles (
                market_hash_name, candle_date, steam_price, steam_high, steam_low,
                uuyp_price, eco_price, buff_price, c5_price, volume, source
            ) VALUES (
                :market_hash_name, :candle_date, :steam_price, :steam_high, :steam_low,
                :uuyp_price, :eco_price, :buff_price, :c5_price, :volume, :source
            )
            ON CONFLICT(market_hash_name, candle_date) DO UPDATE SET
                steam_price = COALESCE(excluded.steam_price, history_candles.steam_price),
                steam_high = COALESCE(excluded.steam_high, history_candles.steam_high),
                steam_low = COALESCE(excluded.steam_low, history_candles.steam_low),
                uuyp_price = COALESCE(excluded.uuyp_price, history_candles.uuyp_price),
                eco_price = COALESCE(excluded.eco_price, history_candles.eco_price),
                buff_price = COALESCE(excluded.buff_price, history_candles.buff_price),
                c5_price = COALESCE(excluded.c5_price, history_candles.c5_price),
                volume = CASE
                    WHEN COALESCE(history_candles.source, '') = 'snapshot'
                         AND COALESCE(excluded.source, '') NOT IN ('', 'snapshot')
                    THEN excluded.volume
                    ELSE COALESCE(excluded.volume, history_candles.volume)
                END,
                source = CASE
                    WHEN COALESCE(history_candles.source, '') = 'snapshot'
                         AND COALESCE(excluded.source, '') NOT IN ('', 'snapshot')
                    THEN excluded.source
                    ELSE COALESCE(NULLIF(excluded.source, ''), history_candles.source)
                END
            """,
            normalized,
        )


def fetch_all_items_with_snapshots(db_path: str | Path | None = None) -> list[dict[str, Any]]:
    """Return joined items and latest price snapshots."""
    with get_conn(db_path) as conn:
        rows = conn.execute(
            """
            SELECT i.*, p.steam_sell_price, p.steam_buy_price, p.steam_volume_24h, p.steam_buy_num,
                   p.steam_sell_num, p.steam_median_price, p.steam_live_volume_24h, p.steam_turnover_24h,
                   p.steam_avg_7d, p.buff_avg_7d, p.uuyp_avg_7d, p.c5_avg_7d, p.avg_7d_updated_at,
                   p.steam_buy_updated_at, p.uuyp_updated_at, p.buff_updated_at,
                   p.steam_verified_at, p.steam_price_source, p.steam_price_updated_at,
                   p.uuyp_sell_price, p.uuyp_buy_price, p.uuyp_sell_num,
                   p.eco_sell_price, p.eco_sell_num,
                   p.buff_sell_price, p.buff_sell_num,
                   p.c5_sell_price, p.c5_sell_num, p.c5_updated_at,
                   p.change_1d_hint, p.change_7d_hint, p.change_30d_hint,
                   p.source, p.updated_at AS snapshot_updated_at
            FROM items i
            JOIN price_snapshots p ON i.market_hash_name = p.market_hash_name
            ORDER BY i.market_hash_name ASC
            """
        ).fetchall()
        return [dict(r) for r in rows]


def fetch_item_detail(market_hash_name: str, db_path: str | Path | None = None) -> dict[str, Any] | None:
    """Return a single joined item + snapshot record."""
    with get_conn(db_path) as conn:
        row = conn.execute(
            """
            SELECT i.*, p.steam_sell_price, p.steam_buy_price, p.steam_volume_24h, p.steam_buy_num,
                   p.steam_sell_num, p.steam_median_price, p.steam_live_volume_24h, p.steam_turnover_24h,
                   p.steam_avg_7d, p.buff_avg_7d, p.uuyp_avg_7d, p.c5_avg_7d, p.avg_7d_updated_at,
                   p.steam_buy_updated_at, p.uuyp_updated_at, p.buff_updated_at,
                   p.steam_verified_at, p.steam_price_source, p.steam_price_updated_at,
                   p.uuyp_sell_price, p.uuyp_buy_price, p.uuyp_sell_num,
                   p.eco_sell_price, p.eco_sell_num,
                   p.buff_sell_price, p.buff_sell_num,
                   p.c5_sell_price, p.c5_sell_num, p.c5_updated_at,
                   p.change_1d_hint, p.change_7d_hint, p.change_30d_hint,
                   p.source, p.updated_at AS snapshot_updated_at
            FROM items i
            JOIN price_snapshots p ON i.market_hash_name = p.market_hash_name
            WHERE i.market_hash_name = ?
            """,
            (market_hash_name,),
        ).fetchone()
        return dict(row) if row else None


def upsert_csqaq_id_cache(rows: list[dict[str, Any]], db_path: str | Path | None = None) -> None:
    """Persist CSQAQ good_id -> market_hash_name mappings locally."""
    if not rows:
        return
    now = utc_now_iso()
    payload = [
        {
            "csqaq_good_id": int(r["csqaq_good_id"]),
            "market_hash_name": str(r["market_hash_name"]).strip(),
            "name_cn": str(r.get("name_cn") or "").strip(),
            "updated_at": str(r.get("updated_at") or now),
        }
        for r in rows
        if r.get("csqaq_good_id") and str(r.get("market_hash_name") or "").strip()
    ]
    if not payload:
        return
    with get_conn(db_path) as conn:
        conn.executemany(
            """
            INSERT INTO csqaq_id_cache (csqaq_good_id, market_hash_name, name_cn, updated_at)
            VALUES (:csqaq_good_id, :market_hash_name, :name_cn, :updated_at)
            ON CONFLICT(csqaq_good_id) DO UPDATE SET
                market_hash_name = excluded.market_hash_name,
                name_cn = COALESCE(NULLIF(excluded.name_cn, ''), csqaq_id_cache.name_cn),
                updated_at = excluded.updated_at
            """,
            payload,
        )


def get_csqaq_id_map(good_ids: list[int] | None = None, db_path: str | Path | None = None) -> dict[int, str]:
    """Fetch cached CSQAQ good_id -> market_hash_name lookup dictionary."""
    with get_conn(db_path) as conn:
        if good_ids is None:
            rows = conn.execute("SELECT csqaq_good_id, market_hash_name FROM csqaq_id_cache").fetchall()
            return {int(r["csqaq_good_id"]): str(r["market_hash_name"]) for r in rows}

        clean_ids = sorted({int(gid) for gid in good_ids if gid})
        if not clean_ids:
            return {}
        result: dict[int, str] = {}
        chunk_size = 400
        for idx in range(0, len(clean_ids), chunk_size):
            chunk = clean_ids[idx : idx + chunk_size]
            placeholders = ",".join("?" for _ in chunk)
            rows = conn.execute(
                f"SELECT csqaq_good_id, market_hash_name FROM csqaq_id_cache WHERE csqaq_good_id IN ({placeholders})",
                chunk,
            ).fetchall()
            for r in rows:
                result[int(r["csqaq_good_id"])] = str(r["market_hash_name"])
        return result


def fetch_steamdt_rotation_slice(
    offset: int,
    limit: int = 100,
    db_path: str | Path | None = None,
) -> tuple[list[dict[str, str]], int]:
    """Return a deterministic slice of cached items for SteamDT rotating cross-checks."""
    safe_limit = max(1, min(100, int(limit)))
    with get_conn(db_path) as conn:
        total_row = conn.execute("SELECT COUNT(*) AS cnt FROM items").fetchone()
        total = int(total_row["cnt"]) if total_row else 0
        if total == 0:
            return [], 0
        safe_offset = 0 if offset < 0 or offset >= total else int(offset)
        rows = conn.execute(
            """
            SELECT market_hash_name, name_cn, category, rarity
            FROM items
            ORDER BY market_hash_name ASC
            LIMIT ? OFFSET ?
            """,
            (safe_limit, safe_offset),
        ).fetchall()
        slice_items = [
            {
                "market_hash_name": str(r["market_hash_name"]),
                "name_cn": str(r["name_cn"] or r["market_hash_name"]),
                "category": str(r["category"] or ""),
                "rarity": str(r["rarity"] or ""),
            }
            for r in rows
        ]
        return slice_items, total


def fetch_candles_grouped(days: int = 30, db_path: str | Path | None = None) -> dict[str, list[dict[str, Any]]]:
    """Return recent history candles grouped by market_hash_name in ascending date order."""
    with get_conn(db_path) as conn:
        rows = conn.execute(
            """
            SELECT market_hash_name, candle_date, steam_price, steam_high, steam_low,
                   uuyp_price, eco_price, buff_price, c5_price, volume, source
            FROM history_candles
            ORDER BY market_hash_name ASC, candle_date ASC
            """
        ).fetchall()
    grouped: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        item_candles = grouped.setdefault(row["market_hash_name"], [])
        item_candles.append(dict(row))
    if days > 0:
        for key, series in grouped.items():
            if len(series) > days:
                grouped[key] = series[-days:]
    return grouped


def fetch_item_candles(
    market_hash_name: str,
    days: int = 30,
    db_path: str | Path | None = None,
) -> list[dict[str, Any]]:
    """Return recent history candles for one item in ascending date order."""
    with get_conn(db_path) as conn:
        rows = conn.execute(
            """
            SELECT market_hash_name, candle_date, steam_price, steam_high, steam_low,
                   uuyp_price, eco_price, buff_price, c5_price, volume, source
            FROM history_candles
            WHERE market_hash_name = ?
            ORDER BY candle_date DESC
            LIMIT ?
            """,
            (market_hash_name, days),
        ).fetchall()
    return [dict(r) for r in reversed(rows)]


def update_snapshot_avg_7d(
    market_hash_name: str,
    steam_avg_7d: float | None = None,
    buff_avg_7d: float | None = None,
    uuyp_avg_7d: float | None = None,
    c5_avg_7d: float | None = None,
    db_path: str | Path | None = None,
) -> None:
    """Persist real 7-day average transaction prices fetched from SteamDT /open/cs2/v1/price/avg."""
    now = utc_now_iso()
    with get_conn(db_path) as conn:
        conn.execute(
            """
            UPDATE price_snapshots
            SET steam_avg_7d = COALESCE(?, steam_avg_7d),
                buff_avg_7d = COALESCE(?, buff_avg_7d),
                uuyp_avg_7d = COALESCE(?, uuyp_avg_7d),
                c5_avg_7d = COALESCE(?, c5_avg_7d),
                avg_7d_updated_at = ?
            WHERE market_hash_name = ?
            """,
            (steam_avg_7d, buff_avg_7d, uuyp_avg_7d, c5_avg_7d, now, market_hash_name),
        )


def update_snapshot_steam_price(
    market_hash_name: str,
    steam_sell_price: float | None,
    steam_volume_24h: int | None,
    db_path: str | Path | None = None,
    steam_median_price: float | None = None,
) -> None:
    """Update Steam sell price, live median price, and optional 24h volume after live verification."""
    now = utc_now_iso()
    with get_conn(db_path) as conn:
        conn.execute(
            """
            UPDATE price_snapshots
            SET steam_sell_price = COALESCE(?, steam_sell_price),
                steam_median_price = COALESCE(?, steam_median_price),
                steam_live_volume_24h = COALESCE(?, steam_live_volume_24h),
                steam_volume_24h = COALESCE(?, steam_volume_24h),
                steam_verified_at = ?,
                steam_price_source = 'steam_live',
                steam_price_updated_at = ?,
                updated_at = ?
            WHERE market_hash_name = ?
            """,
            (
                steam_sell_price,
                steam_median_price,
                steam_volume_24h,
                steam_volume_24h,
                now,
                now,
                now,
                market_hash_name,
            ),
        )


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


def count_items_with_avg7d(db_path: str | Path | None = None) -> int:
    """Return count of items having a valid Steam 7-day average transaction price."""
    with get_conn(db_path) as conn:
        row = conn.execute(
            "SELECT COUNT(*) AS cnt FROM price_snapshots WHERE steam_avg_7d IS NOT NULL AND steam_avg_7d > 0"
        ).fetchone()
        return int(row["cnt"]) if row else 0


def mark_all_alerts_read(db_path: str | Path | None = None) -> int:
    """Mark all unread alert events as read."""
    with get_conn(db_path) as conn:
        cur = conn.execute("UPDATE alert_events SET is_read = 1 WHERE is_read = 0")
        return cur.rowcount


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
