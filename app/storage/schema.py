"""SQLite schema definition, idempotent migrations, and legacy cleanup."""

from __future__ import annotations

from pathlib import Path

from app.storage.connection import DEFAULT_SETTINGS, _ensure_columns, get_conn, utc_now_iso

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
