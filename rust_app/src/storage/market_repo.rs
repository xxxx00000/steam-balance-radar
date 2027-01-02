use crate::config::utc_now_iso;
use crate::storage::schema::open_conn;
use rusqlite::{params, OptionalExtension, Row};
use serde::{Deserialize, Serialize};
use std::collections::HashMap;

#[derive(Debug, Clone, Serialize)]
pub struct ItemSnapshotRow {
    pub market_hash_name: String,
    pub name_cn: String,
    pub category: String,
    pub rarity: String,
    pub csqaq_good_id: Option<i64>,
    pub uuyp_id: Option<String>,
    pub buff_id: Option<String>,
    pub c5_id: Option<String>,
    pub image_url: Option<String>,
    pub history_90d_fetched_at: Option<String>,
    pub steam_sell_price: Option<f64>,
    pub steam_buy_price: Option<f64>,
    pub steam_volume_24h: Option<i64>,
    pub steam_buy_num: Option<i64>,
    pub steam_sell_num: Option<i64>,
    pub steam_median_price: Option<f64>,
    pub steam_live_volume_24h: Option<i64>,
    pub steam_turnover_24h: Option<i64>,
    pub steam_avg_7d: Option<f64>,
    pub buff_avg_7d: Option<f64>,
    pub uuyp_avg_7d: Option<f64>,
    pub c5_avg_7d: Option<f64>,
    pub avg_7d_updated_at: Option<String>,
    pub steam_buy_updated_at: Option<String>,
    pub uuyp_updated_at: Option<String>,
    pub buff_updated_at: Option<String>,
    pub steam_verified_at: Option<String>,
    pub steam_price_source: Option<String>,
    pub steam_price_updated_at: Option<String>,
    pub uuyp_sell_price: Option<f64>,
    pub uuyp_buy_price: Option<f64>,
    pub uuyp_sell_num: Option<i64>,
    pub eco_sell_price: Option<f64>,
    pub eco_sell_num: Option<i64>,
    pub buff_sell_price: Option<f64>,
    pub buff_sell_num: Option<i64>,
    pub c5_sell_price: Option<f64>,
    pub c5_sell_num: Option<i64>,
    pub c5_updated_at: Option<String>,
    pub change_1d_hint: Option<f64>,
    pub change_7d_hint: Option<f64>,
    pub change_30d_hint: Option<f64>,
    pub source: Option<String>,
    pub snapshot_updated_at: Option<String>,
}

fn map_item_snapshot(r: &Row<'_>) -> rusqlite::Result<ItemSnapshotRow> {
    Ok(ItemSnapshotRow {
        market_hash_name: r.get("market_hash_name")?,
        name_cn: r.get::<_, Option<String>>("name_cn")?.unwrap_or_default(),
        category: r.get::<_, Option<String>>("category")?.unwrap_or_default(),
        rarity: r.get::<_, Option<String>>("rarity")?.unwrap_or_default(),
        csqaq_good_id: r.get("csqaq_good_id")?,
        uuyp_id: r.get("uuyp_id")?,
        buff_id: r.get("buff_id")?,
        c5_id: r.get("c5_id")?,
        image_url: r.get("image_url")?,
        history_90d_fetched_at: r.get("history_90d_fetched_at")?,
        steam_sell_price: r.get("steam_sell_price")?,
        steam_buy_price: r.get("steam_buy_price")?,
        steam_volume_24h: r.get("steam_volume_24h")?,
        steam_buy_num: r.get("steam_buy_num")?,
        steam_sell_num: r.get("steam_sell_num")?,
        steam_median_price: r.get("steam_median_price")?,
        steam_live_volume_24h: r.get("steam_live_volume_24h")?,
        steam_turnover_24h: r.get("steam_turnover_24h")?,
        steam_avg_7d: r.get("steam_avg_7d")?,
        buff_avg_7d: r.get("buff_avg_7d")?,
        uuyp_avg_7d: r.get("uuyp_avg_7d")?,
        c5_avg_7d: r.get("c5_avg_7d")?,
        avg_7d_updated_at: r.get("avg_7d_updated_at")?,
        steam_buy_updated_at: r.get("steam_buy_updated_at")?,
        uuyp_updated_at: r.get("uuyp_updated_at")?,
        buff_updated_at: r.get("buff_updated_at")?,
        steam_verified_at: r.get("steam_verified_at")?,
        steam_price_source: r.get("steam_price_source")?,
        steam_price_updated_at: r.get("steam_price_updated_at")?,
        uuyp_sell_price: r.get("uuyp_sell_price")?,
        uuyp_buy_price: r.get("uuyp_buy_price")?,
        uuyp_sell_num: r.get("uuyp_sell_num")?,
        eco_sell_price: r.get("eco_sell_price")?,
        eco_sell_num: r.get("eco_sell_num")?,
        buff_sell_price: r.get("buff_sell_price")?,
        buff_sell_num: r.get("buff_sell_num")?,
        c5_sell_price: r.get("c5_sell_price")?,
        c5_sell_num: r.get("c5_sell_num")?,
        c5_updated_at: r.get("c5_updated_at")?,
        change_1d_hint: r.get("change_1d_hint")?,
        change_7d_hint: r.get("change_7d_hint")?,
        change_30d_hint: r.get("change_30d_hint")?,
        source: r.get("source")?,
        snapshot_updated_at: r.get("snapshot_updated_at")?,
    })
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct CandleRow {
    pub market_hash_name: String,
    pub candle_date: String,
    pub steam_price: Option<f64>,
    pub steam_high: Option<f64>,
    pub steam_low: Option<f64>,
    pub uuyp_price: Option<f64>,
    pub eco_price: Option<f64>,
    pub buff_price: Option<f64>,
    pub c5_price: Option<f64>,
    pub volume: Option<i64>,
    pub source: Option<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ItemUpsert {
    pub market_hash_name: String,
    pub name_cn: String,
    pub category: String,
    pub rarity: String,
    pub csqaq_good_id: Option<i64>,
    pub uuyp_id: Option<String>,
    pub buff_id: Option<String>,
    pub c5_id: Option<String>,
    pub image_url: Option<String>,
    pub updated_at: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct SnapshotUpsert {
    pub market_hash_name: String,
    pub steam_sell_price: Option<f64>,
    pub steam_buy_price: Option<f64>,
    pub steam_volume_24h: Option<i64>,
    pub steam_buy_num: Option<i64>,
    pub steam_sell_num: Option<i64>,
    pub steam_median_price: Option<f64>,
    pub steam_live_volume_24h: Option<i64>,
    pub steam_turnover_24h: Option<i64>,
    pub steam_avg_7d: Option<f64>,
    pub buff_avg_7d: Option<f64>,
    pub uuyp_avg_7d: Option<f64>,
    pub c5_avg_7d: Option<f64>,
    pub avg_7d_updated_at: Option<String>,
    pub steam_buy_updated_at: Option<String>,
    pub uuyp_updated_at: Option<String>,
    pub buff_updated_at: Option<String>,
    pub steam_verified_at: Option<String>,
    pub steam_price_source: Option<String>,
    pub steam_price_updated_at: Option<String>,
    pub uuyp_sell_price: Option<f64>,
    pub uuyp_buy_price: Option<f64>,
    pub uuyp_sell_num: Option<i64>,
    pub eco_sell_price: Option<f64>,
    pub eco_sell_num: Option<i64>,
    pub buff_sell_price: Option<f64>,
    pub buff_sell_num: Option<i64>,
    pub c5_sell_price: Option<f64>,
    pub c5_sell_num: Option<i64>,
    pub c5_updated_at: Option<String>,
    pub change_1d_hint: Option<f64>,
    pub change_7d_hint: Option<f64>,
    pub change_30d_hint: Option<f64>,
    pub source: String,
    pub updated_at: String,
}

pub fn count_items() -> i64 {
    open_conn()
        .and_then(|c| c.query_row("SELECT COUNT(*) FROM items", [], |r| r.get(0)))
        .unwrap_or(0)
}

pub fn count_deep_history_items(min_steam_days: i64) -> i64 {
    open_conn()
        .and_then(|c| {
            c.query_row(
                "SELECT COUNT(*) FROM (
                    SELECT market_hash_name FROM history_candles
                    WHERE steam_price IS NOT NULL AND steam_price > 0
                    GROUP BY market_hash_name HAVING COUNT(*) >= ?1
                )",
                params![min_steam_days],
                |r| r.get(0),
            )
        })
        .unwrap_or(0)
}

pub fn count_items_with_avg7d() -> i64 {
    open_conn()
        .and_then(|c| {
            c.query_row(
                "SELECT COUNT(*) FROM price_snapshots WHERE steam_avg_7d IS NOT NULL AND steam_avg_7d > 0",
                [],
                |r| r.get(0),
            )
        })
        .unwrap_or(0)
}

pub fn mark_item_history_90d_fetched(market_hash_name: &str) -> rusqlite::Result<()> {
    let conn = open_conn()?;
    conn.execute(
        "UPDATE items SET history_90d_fetched_at = ?1 WHERE market_hash_name = ?2",
        params![utc_now_iso(), market_hash_name],
    )?;
    Ok(())
}

pub fn clear_demo_market_data() -> rusqlite::Result<()> {
    let mut conn = open_conn()?;
    let tx = conn.transaction()?;
    let demo_names: Vec<String> = {
        let mut stmt = tx.prepare("SELECT market_hash_name FROM price_snapshots WHERE source = 'demo'")?;
        let res = stmt
            .query_map([], |r| r.get::<_, String>(0))?
            .collect::<rusqlite::Result<Vec<_>>>()?;
        res
    };
    for name in &demo_names {
        tx.execute("DELETE FROM history_candles WHERE market_hash_name = ?1", params![name])?;
        tx.execute("DELETE FROM price_snapshots WHERE market_hash_name = ?1", params![name])?;
    }
    tx.execute(
        "DELETE FROM history_candles
         WHERE source = 'demo'
            OR eco_price IS NOT NULL
            OR (buff_price IS NOT NULL AND candle_date < date('now') AND COALESCE(source, '') = '')",
        [],
    )?;
    tx.execute(
        "UPDATE price_snapshots SET eco_sell_price = NULL, eco_sell_num = NULL WHERE source != 'demo'",
        [],
    )?;
    tx.execute(
        "UPDATE price_snapshots SET steam_buy_price = NULL
         WHERE steam_buy_price IS NOT NULL AND steam_sell_price IS NOT NULL
           AND steam_buy_price > steam_sell_price",
        [],
    )?;
    tx.execute(
        "DELETE FROM items
         WHERE market_hash_name NOT IN (SELECT market_hash_name FROM price_snapshots)
           AND market_hash_name NOT IN (SELECT market_hash_name FROM holdings)
           AND market_hash_name NOT IN (SELECT market_hash_name FROM alert_rules)
           AND market_hash_name NOT IN (SELECT market_hash_name FROM test_cases)",
        [],
    )?;
    tx.commit()
}

pub fn upsert_items_and_snapshots(
    items: &[ItemUpsert],
    snaps: &[SnapshotUpsert],
) -> rusqlite::Result<()> {
    if items.is_empty() && snaps.is_empty() {
        return Ok(());
    }
    let mut conn = open_conn()?;
    let tx = conn.transaction()?;
    if !items.is_empty() {
        let mut stmt = tx.prepare(
            "INSERT INTO items (
                market_hash_name, name_cn, category, rarity, csqaq_good_id,
                uuyp_id, buff_id, c5_id, image_url, updated_at
            ) VALUES (?1,?2,?3,?4,?5,?6,?7,?8,?9,?10)
            ON CONFLICT(market_hash_name) DO UPDATE SET
                name_cn = CASE WHEN excluded.name_cn IS NOT NULL AND excluded.name_cn != '' THEN excluded.name_cn ELSE items.name_cn END,
                category = COALESCE(NULLIF(excluded.category, ''), items.category),
                rarity = COALESCE(NULLIF(excluded.rarity, ''), items.rarity),
                csqaq_good_id = COALESCE(excluded.csqaq_good_id, items.csqaq_good_id),
                uuyp_id = COALESCE(NULLIF(excluded.uuyp_id, ''), items.uuyp_id),
                buff_id = COALESCE(NULLIF(excluded.buff_id, ''), items.buff_id),
                c5_id = COALESCE(NULLIF(excluded.c5_id, ''), items.c5_id),
                image_url = COALESCE(NULLIF(excluded.image_url, ''), items.image_url),
                updated_at = excluded.updated_at",
        )?;
        for it in items {
            stmt.execute(params![
                it.market_hash_name,
                it.name_cn,
                it.category,
                it.rarity,
                it.csqaq_good_id,
                it.uuyp_id,
                it.buff_id,
                it.c5_id,
                it.image_url,
                it.updated_at,
            ])?;
        }
    }
    if !snaps.is_empty() {
        let mut stmt = tx.prepare(
            "INSERT INTO price_snapshots (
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
            ) VALUES (?1,?2,?3,?4,?5,?6,?7,?8,?9,?10,?11,?12,?13,?14,?15,?16,?17,?18,?19,?20,?21,?22,?23,?24,?25,?26,?27,?28,?29,?30,?31,?32,?33,?34,?35)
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
                updated_at = excluded.updated_at",
        )?;
        for s in snaps {
            let inferred_src = s.steam_price_source.clone().or_else(|| {
                if s.steam_sell_price.is_some() {
                    if s.source.contains("steamdt") {
                        Some("steamdt".to_string())
                    } else {
                        Some(s.source.clone())
                    }
                } else {
                    None
                }
            });
            let inferred_ts = s.steam_price_updated_at.clone().or_else(|| {
                if s.steam_sell_price.is_some() {
                    Some(s.updated_at.clone())
                } else {
                    None
                }
            });
            let inferred_c5_ts = s.c5_updated_at.clone().or_else(|| {
                if s.c5_sell_price.is_some() {
                    Some(s.updated_at.clone())
                } else {
                    None
                }
            });
            let inferred_avg_ts = s.avg_7d_updated_at.clone().or_else(|| {
                if s.steam_avg_7d.is_some() || s.buff_avg_7d.is_some() || s.uuyp_avg_7d.is_some() || s.c5_avg_7d.is_some() {
                    Some(s.updated_at.clone())
                } else {
                    None
                }
            });
            let inferred_sbuy_ts = s.steam_buy_updated_at.clone().or_else(|| {
                if s.steam_buy_price.is_some() {
                    Some(s.updated_at.clone())
                } else {
                    None
                }
            });
            let inferred_uuyp_ts = s.uuyp_updated_at.clone().or_else(|| {
                if s.uuyp_sell_price.is_some() {
                    Some(s.updated_at.clone())
                } else {
                    None
                }
            });
            let inferred_buff_ts = s.buff_updated_at.clone().or_else(|| {
                if s.buff_sell_price.is_some() {
                    Some(s.updated_at.clone())
                } else {
                    None
                }
            });
            stmt.execute(params![
                s.market_hash_name,
                s.steam_sell_price,
                s.steam_buy_price,
                s.steam_volume_24h,
                s.steam_buy_num,
                s.steam_sell_num,
                s.steam_median_price,
                s.steam_live_volume_24h,
                s.steam_turnover_24h,
                s.steam_avg_7d,
                s.buff_avg_7d,
                s.uuyp_avg_7d,
                s.c5_avg_7d,
                inferred_avg_ts,
                inferred_sbuy_ts,
                inferred_uuyp_ts,
                inferred_buff_ts,
                s.steam_verified_at,
                inferred_src,
                inferred_ts,
                s.uuyp_sell_price,
                s.uuyp_buy_price,
                s.uuyp_sell_num,
                s.eco_sell_price,
                s.eco_sell_num,
                s.buff_sell_price,
                s.buff_sell_num,
                s.c5_sell_price,
                s.c5_sell_num,
                inferred_c5_ts,
                s.change_1d_hint,
                s.change_7d_hint,
                s.change_30d_hint,
                s.source,
                s.updated_at,
            ])?;
        }
    }
    tx.commit()
}

pub fn upsert_candles(candles: &[CandleRow]) -> rusqlite::Result<()> {
    if candles.is_empty() {
        return Ok(());
    }
    let mut conn = open_conn()?;
    let tx = conn.transaction()?;
    {
        let mut stmt = tx.prepare(
            "INSERT INTO history_candles (
                market_hash_name, candle_date, steam_price, steam_high, steam_low,
                uuyp_price, eco_price, buff_price, c5_price, volume, source
            ) VALUES (?1,?2,?3,?4,?5,?6,?7,?8,?9,?10,?11)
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
                END",
        )?;
        for c in candles {
            stmt.execute(params![
                c.market_hash_name,
                c.candle_date,
                c.steam_price,
                c.steam_high,
                c.steam_low,
                c.uuyp_price,
                c.eco_price,
                c.buff_price,
                c.c5_price,
                c.volume,
                c.source.as_deref().unwrap_or(""),
            ])?;
        }
    }
    tx.commit()
}

pub fn fetch_all_items_with_snapshots() -> rusqlite::Result<Vec<ItemSnapshotRow>> {
    let conn = open_conn()?;
    let mut stmt = conn.prepare(
        "SELECT i.*, p.steam_sell_price, p.steam_buy_price, p.steam_volume_24h, p.steam_buy_num,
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
         ORDER BY i.market_hash_name ASC",
    )?;
    let rows = stmt.query_map([], map_item_snapshot)?;
    rows.collect()
}

pub fn fetch_item_detail(market_hash_name: &str) -> rusqlite::Result<Option<ItemSnapshotRow>> {
    let conn = open_conn()?;
    conn.query_row(
        "SELECT i.*, p.steam_sell_price, p.steam_buy_price, p.steam_volume_24h, p.steam_buy_num,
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
         WHERE i.market_hash_name = ?1",
        params![market_hash_name],
        map_item_snapshot,
    )
    .optional()
}

pub fn fetch_candles_grouped(days: usize) -> rusqlite::Result<HashMap<String, Vec<CandleRow>>> {
    let conn = open_conn()?;
    let mut stmt = conn.prepare(
        "SELECT market_hash_name, candle_date, steam_price, steam_high, steam_low,
                uuyp_price, eco_price, buff_price, c5_price, volume, source
         FROM history_candles
         ORDER BY market_hash_name ASC, candle_date ASC",
    )?;
    let mut grouped: HashMap<String, Vec<CandleRow>> = HashMap::new();
    let rows = stmt.query_map([], |r| {
        Ok(CandleRow {
            market_hash_name: r.get(0)?,
            candle_date: r.get(1)?,
            steam_price: r.get(2)?,
            steam_high: r.get(3)?,
            steam_low: r.get(4)?,
            uuyp_price: r.get(5)?,
            eco_price: r.get(6)?,
            buff_price: r.get(7)?,
            c5_price: r.get(8)?,
            volume: r.get(9)?,
            source: r.get(10)?,
        })
    })?;
    for row in rows {
        let c = row?;
        grouped.entry(c.market_hash_name.clone()).or_default().push(c);
    }
    if days > 0 {
        for series in grouped.values_mut() {
            if series.len() > days {
                let start = series.len() - days;
                series.drain(0..start);
            }
        }
    }
    Ok(grouped)
}

pub fn fetch_item_candles(market_hash_name: &str, days: i64) -> rusqlite::Result<Vec<CandleRow>> {
    let conn = open_conn()?;
    let mut stmt = conn.prepare(
        "SELECT market_hash_name, candle_date, steam_price, steam_high, steam_low,
                uuyp_price, eco_price, buff_price, c5_price, volume, source
         FROM history_candles
         WHERE market_hash_name = ?1
         ORDER BY candle_date DESC
         LIMIT ?2",
    )?;
    let mut list: Vec<CandleRow> = stmt
        .query_map(params![market_hash_name, days], |r| {
            Ok(CandleRow {
                market_hash_name: r.get(0)?,
                candle_date: r.get(1)?,
                steam_price: r.get(2)?,
                steam_high: r.get(3)?,
                steam_low: r.get(4)?,
                uuyp_price: r.get(5)?,
                eco_price: r.get(6)?,
                buff_price: r.get(7)?,
                c5_price: r.get(8)?,
                volume: r.get(9)?,
                source: r.get(10)?,
            })
        })?
        .collect::<rusqlite::Result<Vec<_>>>()?;
    list.reverse();
    Ok(list)
}

pub fn update_snapshot_avg_7d(
    market_hash_name: &str,
    steam_avg_7d: Option<f64>,
    buff_avg_7d: Option<f64>,
    uuyp_avg_7d: Option<f64>,
    c5_avg_7d: Option<f64>,
) -> rusqlite::Result<()> {
    let now = utc_now_iso();
    let conn = open_conn()?;
    conn.execute(
        "UPDATE price_snapshots
         SET steam_avg_7d = COALESCE(?1, steam_avg_7d),
             buff_avg_7d = COALESCE(?2, buff_avg_7d),
             uuyp_avg_7d = COALESCE(?3, uuyp_avg_7d),
             c5_avg_7d = COALESCE(?4, c5_avg_7d),
             avg_7d_updated_at = ?5
         WHERE market_hash_name = ?6",
        params![steam_avg_7d, buff_avg_7d, uuyp_avg_7d, c5_avg_7d, now, market_hash_name],
    )?;
    Ok(())
}

pub fn update_snapshot_steam_price(
    market_hash_name: &str,
    steam_sell_price: Option<f64>,
    steam_volume_24h: Option<i64>,
    steam_median_price: Option<f64>,
) -> rusqlite::Result<()> {
    let now = utc_now_iso();
    let conn = open_conn()?;
    conn.execute(
        "UPDATE price_snapshots
         SET steam_sell_price = COALESCE(?1, steam_sell_price),
             steam_median_price = COALESCE(?2, steam_median_price),
             steam_live_volume_24h = COALESCE(?3, steam_live_volume_24h),
             steam_volume_24h = COALESCE(?3, steam_volume_24h),
             steam_verified_at = ?4,
             steam_price_source = 'steam_live',
             steam_price_updated_at = ?4,
             updated_at = ?4
         WHERE market_hash_name = ?5",
        params![
            steam_sell_price,
            steam_median_price,
            steam_volume_24h,
            now,
            market_hash_name,
        ],
    )?;
    Ok(())
}

pub fn upsert_csqaq_id_cache(rows: &[(i64, String, String)]) -> rusqlite::Result<()> {
    if rows.is_empty() {
        return Ok(());
    }
    let now = utc_now_iso();
    let mut conn = open_conn()?;
    let tx = conn.transaction()?;
    {
        let mut stmt = tx.prepare(
            "INSERT INTO csqaq_id_cache (csqaq_good_id, market_hash_name, name_cn, updated_at)
             VALUES (?1, ?2, ?3, ?4)
             ON CONFLICT(csqaq_good_id) DO UPDATE SET
                 market_hash_name = excluded.market_hash_name,
                 name_cn = COALESCE(NULLIF(excluded.name_cn, ''), csqaq_id_cache.name_cn),
                 updated_at = excluded.updated_at",
        )?;
        for (gid, mhn, name_cn) in rows {
            if *gid > 0 && !mhn.trim().is_empty() {
                stmt.execute(params![gid, mhn.trim(), name_cn.trim(), now])?;
            }
        }
    }
    tx.commit()
}

pub fn get_csqaq_id_map(good_ids: &[i64]) -> HashMap<i64, String> {
    let mut out = HashMap::new();
    let Ok(conn) = open_conn() else {
        return out;
    };
    for chunk in good_ids.chunks(400) {
        if chunk.is_empty() {
            continue;
        }
        let ph = std::iter::repeat("?").take(chunk.len()).collect::<Vec<_>>().join(",");
        let sql = format!("SELECT csqaq_good_id, market_hash_name FROM csqaq_id_cache WHERE csqaq_good_id IN ({ph})");
        if let Ok(mut stmt) = conn.prepare(&sql) {
            let params_vec: Vec<&dyn rusqlite::ToSql> = chunk.iter().map(|x| x as &dyn rusqlite::ToSql).collect();
            if let Ok(rows) = stmt.query_map(params_vec.as_slice(), |r| Ok((r.get::<_, i64>(0)?, r.get::<_, String>(1)?))) {
                for pair in rows.flatten() {
                    out.insert(pair.0, pair.1);
                }
            }
        }
    }
    out
}

pub fn fetch_steamdt_rotation_slice(offset: i64, limit: i64) -> (Vec<(String, String, String, String)>, i64) {
    let safe_limit = limit.clamp(1, 100);
    let Ok(conn) = open_conn() else {
        return (Vec::new(), 0);
    };
    let total: i64 = conn.query_row("SELECT COUNT(*) FROM items", [], |r| r.get(0)).unwrap_or(0);
    if total == 0 {
        return (Vec::new(), 0);
    }
    let safe_offset = if offset < 0 || offset >= total { 0 } else { offset };
    let mut list = Vec::new();
    if let Ok(mut stmt) = conn.prepare(
        "SELECT market_hash_name, name_cn, category, rarity FROM items ORDER BY market_hash_name ASC LIMIT ?1 OFFSET ?2",
    ) {
        if let Ok(rows) = stmt.query_map(params![safe_limit, safe_offset], |r| {
            let mhn: String = r.get(0)?;
            let name_cn: String = r.get::<_, Option<String>>(1)?.unwrap_or_else(|| mhn.clone());
            let cat: String = r.get::<_, Option<String>>(2)?.unwrap_or_default();
            let rar: String = r.get::<_, Option<String>>(3)?.unwrap_or_default();
            Ok((mhn, name_cn, cat, rar))
        }) {
            list = rows.flatten().collect();
        }
    }
    (list, total)
}

