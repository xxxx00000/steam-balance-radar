use crate::storage::schema::open_conn;
use rusqlite::{params, OptionalExtension, Row};
use serde::Serialize;

#[derive(Debug, Clone, Serialize)]
pub struct HoldingRow {
    pub id: i64,
    pub market_hash_name: String,
    pub name_cn: String,
    pub buy_platform: String,
    pub buy_price: f64,
    pub quantity: i64,
    pub bought_at: String,
    pub trade_lock_days: i64,
    pub status: String,
    pub sold_steam_price: Option<f64>,
    pub sold_net_proceeds: Option<f64>,
    pub sold_at: Option<String>,
    pub note: String,
}

fn map_holding(r: &Row<'_>) -> rusqlite::Result<HoldingRow> {
    Ok(HoldingRow {
        id: r.get("id")?,
        market_hash_name: r.get("market_hash_name")?,
        name_cn: r.get("name_cn")?,
        buy_platform: r.get("buy_platform")?,
        buy_price: r.get("buy_price")?,
        quantity: r.get("quantity")?,
        bought_at: r.get("bought_at")?,
        trade_lock_days: r.get("trade_lock_days")?,
        status: r.get("status")?,
        sold_steam_price: r.get("sold_steam_price")?,
        sold_net_proceeds: r.get("sold_net_proceeds")?,
        sold_at: r.get("sold_at")?,
        note: r.get::<_, Option<String>>("note")?.unwrap_or_default(),
    })
}

pub fn list_holdings() -> rusqlite::Result<Vec<HoldingRow>> {
    let conn = open_conn()?;
    let mut stmt = conn.prepare(
        "SELECT * FROM holdings ORDER BY CASE WHEN status = 'holding' THEN 0 ELSE 1 END, bought_at DESC, id DESC",
    )?;
    let rows = stmt.query_map([], map_holding)?;
    rows.collect()
}

pub fn get_holding(id: i64) -> rusqlite::Result<Option<HoldingRow>> {
    let conn = open_conn()?;
    conn.query_row("SELECT * FROM holdings WHERE id = ?1", params![id], map_holding)
        .optional()
}

pub fn create_holding(
    market_hash_name: &str,
    name_cn: &str,
    buy_platform: &str,
    buy_price: f64,
    quantity: i64,
    bought_at: &str,
    trade_lock_days: i64,
    note: &str,
) -> rusqlite::Result<HoldingRow> {
    let conn = open_conn()?;
    conn.execute(
        "INSERT INTO holdings (market_hash_name, name_cn, buy_platform, buy_price, quantity, bought_at, trade_lock_days, status, note)
         VALUES (?1,?2,?3,?4,?5,?6,?7,'holding',?8)",
        params![market_hash_name, name_cn, buy_platform, buy_price, quantity, bought_at, trade_lock_days, note],
    )?;
    Ok(get_holding(conn.last_insert_rowid())?.unwrap())
}

#[allow(clippy::too_many_arguments)]
pub fn update_holding(
    id: i64,
    buy_platform: Option<&str>,
    buy_price: Option<f64>,
    quantity: Option<i64>,
    bought_at: Option<&str>,
    trade_lock_days: Option<i64>,
    status: Option<&str>,
    sold_steam_price: Option<f64>,
    sold_net_proceeds: Option<f64>,
    sold_at: Option<&str>,
    note: Option<&str>,
) -> rusqlite::Result<Option<HoldingRow>> {
    let conn = open_conn()?;
    if let Some(v) = buy_platform { conn.execute("UPDATE holdings SET buy_platform=?1 WHERE id=?2", params![v, id])?; }
    if let Some(v) = buy_price { conn.execute("UPDATE holdings SET buy_price=?1 WHERE id=?2", params![v, id])?; }
    if let Some(v) = quantity { conn.execute("UPDATE holdings SET quantity=?1 WHERE id=?2", params![v, id])?; }
    if let Some(v) = bought_at { conn.execute("UPDATE holdings SET bought_at=?1 WHERE id=?2", params![v, id])?; }
    if let Some(v) = trade_lock_days { conn.execute("UPDATE holdings SET trade_lock_days=?1 WHERE id=?2", params![v, id])?; }
    if let Some(v) = status { conn.execute("UPDATE holdings SET status=?1 WHERE id=?2", params![v, id])?; }
    if let Some(v) = sold_steam_price { conn.execute("UPDATE holdings SET sold_steam_price=?1 WHERE id=?2", params![v, id])?; }
    if let Some(v) = sold_net_proceeds { conn.execute("UPDATE holdings SET sold_net_proceeds=?1 WHERE id=?2", params![v, id])?; }
    if let Some(v) = sold_at { conn.execute("UPDATE holdings SET sold_at=?1 WHERE id=?2", params![v, id])?; }
    if let Some(v) = note { conn.execute("UPDATE holdings SET note=?1 WHERE id=?2", params![v, id])?; }
    get_holding(id)
}

pub fn delete_holding(id: i64) -> rusqlite::Result<bool> {
    let conn = open_conn()?;
    Ok(conn.execute("DELETE FROM holdings WHERE id = ?1", params![id])? > 0)
}

