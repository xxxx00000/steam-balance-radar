use crate::config::{get_db_path, utc_now_iso, DEFAULT_POLL_MINUTES};
use rusqlite::{params, Connection};
use std::collections::HashSet;
use std::path::Path;

pub fn open_conn() -> rusqlite::Result<Connection> {
    let path = get_db_path();
    open_conn_at(&path)
}

pub fn open_conn_at(path: &Path) -> rusqlite::Result<Connection> {
    if let Some(parent) = path.parent() {
        let _ = std::fs::create_dir_all(parent);
    }
    let conn = Connection::open(path)?;
    conn.busy_timeout(std::time::Duration::from_secs(5))?;
    conn.execute_batch(
        "PRAGMA journal_mode=WAL;
         PRAGMA synchronous=NORMAL;
         PRAGMA cache_size=-2000;
         PRAGMA foreign_keys=ON;",
    )?;
    Ok(conn)
}

pub(crate) fn default_settings() -> Vec<(&'static str, String)> {
    vec![
        ("provider_mode", "demo".to_string()),
        ("csqaq_token", String::new()),
        ("steamdt_api_key", String::new()),
        ("poll_interval_minutes", DEFAULT_POLL_MINUTES.to_string()),
        ("webhook_url", String::new()),
        ("steam_verify_enabled", "true".to_string()),
        ("last_sync_at", String::new()),
        ("last_sync_status", "idle".to_string()),
        ("last_sync_message", String::new()),
        ("auto_start", "false".to_string()),
        ("minimize_to_tray", "true".to_string()),
        ("catalog_target_items", "2000".to_string()),
        ("sync_batch_size", "500".to_string()),
        ("csqaq_page_cursor", "1".to_string()),
        ("steamdt_batch_cursor", "0".to_string()),
        ("last_synced_page", "0".to_string()),
        ("total_sync_pages", "4".to_string()),
        ("history_auto_enrich", "true".to_string()),
        ("history_target_items", "300".to_string()),
        ("last_history_enrich_at", String::new()),
        ("last_history_enrich_msg", String::new()),
        ("macro_market_json", String::new()),
        ("csqaq_ip_status", String::new()),
    ]
}

fn ensure_columns(conn: &Connection, table: &str, cols: &[(&str, &str)]) -> rusqlite::Result<()> {
    let mut existing = HashSet::new();
    let sql = format!("PRAGMA table_info({table})");
    let mut stmt = conn.prepare(&sql)?;
    let rows = stmt.query_map([], |r| r.get::<_, String>(1))?;
    for name in rows {
        existing.insert(name?);
    }
    for (col_name, col_type) in cols {
        if !existing.contains(*col_name) {
            conn.execute(
                &format!("ALTER TABLE {table} ADD COLUMN {col_name} {col_type}"),
                [],
            )?;
        }
    }
    Ok(())
}

pub fn init_db() -> rusqlite::Result<()> {
    let conn = open_conn()?;
    init_db_conn(&conn)
}

pub fn init_db_conn(conn: &Connection) -> rusqlite::Result<()> {
    conn.execute_batch(
        "CREATE TABLE IF NOT EXISTS items (
            market_hash_name TEXT PRIMARY KEY,
            name_cn TEXT NOT NULL,
            category TEXT,
            rarity TEXT,
            csqaq_good_id INTEGER,
            uuyp_id TEXT,
            buff_id TEXT,
            c5_id TEXT,
            image_url TEXT,
            updated_at TEXT,
            history_90d_fetched_at TEXT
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
        );",
    )?;

    ensure_columns(
        conn,
        "items",
        &[
            ("uuyp_id", "TEXT"),
            ("buff_id", "TEXT"),
            ("c5_id", "TEXT"),
            ("history_90d_fetched_at", "TEXT"),
        ],
    )?;
    ensure_columns(
        conn,
        "price_snapshots",
        &[
            ("c5_sell_price", "REAL"),
            ("c5_sell_num", "INTEGER"),
            ("c5_updated_at", "TEXT"),
            ("steam_buy_num", "INTEGER"),
            ("steam_sell_num", "INTEGER"),
            ("steam_median_price", "REAL"),
            ("steam_live_volume_24h", "INTEGER"),
            ("steam_turnover_24h", "INTEGER"),
            ("steam_avg_7d", "REAL"),
            ("buff_avg_7d", "REAL"),
            ("uuyp_avg_7d", "REAL"),
            ("c5_avg_7d", "REAL"),
            ("avg_7d_updated_at", "TEXT"),
            ("steam_buy_updated_at", "TEXT"),
            ("uuyp_updated_at", "TEXT"),
            ("buff_updated_at", "TEXT"),
            ("steam_verified_at", "TEXT"),
            ("steam_price_source", "TEXT"),
            ("steam_price_updated_at", "TEXT"),
            ("change_1d_hint", "REAL"),
            ("change_7d_hint", "REAL"),
            ("change_30d_hint", "REAL"),
        ],
    )?;
    ensure_columns(
        conn,
        "history_candles",
        &[
            ("source", "TEXT"),
            ("steam_high", "REAL"),
            ("steam_low", "REAL"),
            ("c5_price", "REAL"),
        ],
    )?;
    ensure_columns(conn, "test_cases", &[("target_max_ratio", "REAL")])?;

    // Clean cross-source mismatched legacy Steam buy orders (>14% fake spread or inverted)
    conn.execute(
        "UPDATE price_snapshots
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
           )",
        [],
    )?;
    conn.execute(
        "UPDATE price_snapshots SET uuyp_updated_at = COALESCE(uuyp_updated_at, updated_at)
         WHERE uuyp_updated_at IS NULL AND uuyp_sell_price IS NOT NULL",
        [],
    )?;
    conn.execute(
        "UPDATE price_snapshots SET buff_updated_at = COALESCE(buff_updated_at, updated_at)
         WHERE buff_updated_at IS NULL AND buff_sell_price IS NOT NULL",
        [],
    )?;
    conn.execute(
        "UPDATE price_snapshots SET steam_buy_updated_at = COALESCE(steam_buy_updated_at, updated_at)
         WHERE steam_buy_updated_at IS NULL
           AND steam_buy_price IS NOT NULL
           AND COALESCE(steam_price_source, '') != 'steamdt'",
        [],
    )?;

    conn.execute(
        "UPDATE items
         SET history_90d_fetched_at = COALESCE(NULLIF(updated_at, ''), ?1)
         WHERE (history_90d_fetched_at IS NULL OR history_90d_fetched_at = '')
           AND market_hash_name IN (
               SELECT market_hash_name FROM history_candles
               WHERE COALESCE(source, '') != 'demo'
               GROUP BY market_hash_name HAVING COUNT(*) >= 60
           )",
        params![utc_now_iso()],
    )?;
    conn.execute(
        "UPDATE price_snapshots
         SET steam_price_source = CASE WHEN source LIKE '%steamdt%' THEN 'steamdt' ELSE source END,
             steam_price_updated_at = COALESCE(steam_price_updated_at, updated_at)
         WHERE steam_price_source IS NULL AND steam_sell_price IS NOT NULL AND source IS NOT NULL",
        [],
    )?;
    conn.execute(
        "UPDATE price_snapshots
         SET c5_updated_at = updated_at
         WHERE c5_updated_at IS NULL AND c5_sell_price IS NOT NULL AND source LIKE '%steamdt%'",
        [],
    )?;
    // Scrub legacy snapshot-polluted candle volumes equal to steam_buy_num
    conn.execute(
        "UPDATE history_candles
         SET volume = NULL
         WHERE volume IS NOT NULL
           AND EXISTS (
               SELECT 1 FROM price_snapshots p
               WHERE p.market_hash_name = history_candles.market_hash_name
                 AND p.steam_buy_num IS NOT NULL
                 AND history_candles.volume = p.steam_buy_num
                 AND p.steam_buy_num > COALESCE(p.steam_sell_num, 0) * 3
           )",
        [],
    )?;

    for (k, v) in default_settings() {
        conn.execute(
            "INSERT OR IGNORE INTO settings (key, value) VALUES (?1, ?2)",
            params![k, v],
        )?;
    }
    Ok(())
}
