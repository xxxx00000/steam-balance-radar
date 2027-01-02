use crate::storage::schema::open_conn;
use rusqlite::{params, OptionalExtension, Row};
use serde::Serialize;

#[derive(Debug, Clone, Serialize)]
pub struct TestCaseRow {
    pub id: i64,
    pub market_hash_name: String,
    pub name_cn: String,
    pub buy_platform: String,
    pub buy_price: f64,
    pub quantity: i64,
    pub target_steam_price: Option<f64>,
    pub target_steam_net: Option<f64>,
    pub predicted_ratio: Option<f64>,
    pub predicted_score: Option<f64>,
    pub predicted_verdict: String,
    pub strategy_goal: String,
    pub target_max_ratio: Option<f64>,
    pub hold_days: i64,
    pub created_at: String,
    pub settle_at: String,
    pub status: String,
    pub actual_steam_sell_price: Option<f64>,
    pub actual_steam_net: Option<f64>,
    pub actual_ratio: Option<f64>,
    pub ratio_drift: Option<f64>,
    pub is_success: Option<i64>,
    pub settled_at: Option<String>,
    pub settle_source: String,
    pub note: String,
}

fn map_test_case(r: &Row<'_>) -> rusqlite::Result<TestCaseRow> {
    Ok(TestCaseRow {
        id: r.get("id")?,
        market_hash_name: r.get("market_hash_name")?,
        name_cn: r.get("name_cn")?,
        buy_platform: r.get("buy_platform")?,
        buy_price: r.get("buy_price")?,
        quantity: r.get("quantity")?,
        target_steam_price: r.get("target_steam_price")?,
        target_steam_net: r.get("target_steam_net")?,
        predicted_ratio: r.get("predicted_ratio")?,
        predicted_score: r.get("predicted_score")?,
        predicted_verdict: r.get::<_, Option<String>>("predicted_verdict")?.unwrap_or_default(),
        strategy_goal: r.get::<_, Option<String>>("strategy_goal")?.unwrap_or_else(|| "safe".to_string()),
        target_max_ratio: r.get("target_max_ratio")?,
        hold_days: r.get("hold_days")?,
        created_at: r.get("created_at")?,
        settle_at: r.get("settle_at")?,
        status: r.get("status")?,
        actual_steam_sell_price: r.get("actual_steam_sell_price")?,
        actual_steam_net: r.get("actual_steam_net")?,
        actual_ratio: r.get("actual_ratio")?,
        ratio_drift: r.get("ratio_drift")?,
        is_success: r.get("is_success")?,
        settled_at: r.get("settled_at")?,
        settle_source: r.get::<_, Option<String>>("settle_source")?.unwrap_or_default(),
        note: r.get::<_, Option<String>>("note")?.unwrap_or_default(),
    })
}

pub fn list_test_cases() -> rusqlite::Result<Vec<TestCaseRow>> {
    let conn = open_conn()?;
    let mut stmt = conn.prepare(
        "SELECT * FROM test_cases ORDER BY CASE WHEN status = 'pending' THEN 0 ELSE 1 END, id DESC",
    )?;
    let rows = stmt.query_map([], map_test_case)?;
    rows.collect()
}

pub fn get_test_case(id: i64) -> rusqlite::Result<Option<TestCaseRow>> {
    let conn = open_conn()?;
    conn.query_row("SELECT * FROM test_cases WHERE id = ?1", params![id], map_test_case)
        .optional()
}

#[allow(clippy::too_many_arguments)]
pub fn create_test_case(
    market_hash_name: &str,
    name_cn: &str,
    buy_platform: &str,
    buy_price: f64,
    quantity: i64,
    target_steam_price: Option<f64>,
    target_steam_net: Option<f64>,
    predicted_ratio: Option<f64>,
    predicted_score: Option<f64>,
    predicted_verdict: &str,
    strategy_goal: &str,
    target_max_ratio: Option<f64>,
    hold_days: i64,
    created_at: &str,
    settle_at: &str,
    note: &str,
) -> rusqlite::Result<TestCaseRow> {
    let conn = open_conn()?;
    conn.execute(
        "INSERT INTO test_cases (
            market_hash_name, name_cn, buy_platform, buy_price, quantity,
            target_steam_price, target_steam_net, predicted_ratio, predicted_score,
            predicted_verdict, strategy_goal, target_max_ratio, hold_days, created_at, settle_at,
            status, note
        ) VALUES (?1,?2,?3,?4,?5,?6,?7,?8,?9,?10,?11,?12,?13,?14,?15,'pending',?16)",
        params![
            market_hash_name, name_cn, buy_platform, buy_price, quantity,
            target_steam_price, target_steam_net, predicted_ratio, predicted_score,
            predicted_verdict, strategy_goal, target_max_ratio, hold_days, created_at, settle_at,
            note,
        ],
    )?;
    Ok(get_test_case(conn.last_insert_rowid())?.unwrap())
}

#[allow(clippy::too_many_arguments)]
pub fn update_test_case_settled(
    id: i64,
    actual_steam_sell_price: Option<f64>,
    actual_steam_net: Option<f64>,
    actual_ratio: Option<f64>,
    ratio_drift: Option<f64>,
    is_success: bool,
    settled_at: &str,
    settle_source: &str,
) -> rusqlite::Result<Option<TestCaseRow>> {
    let conn = open_conn()?;
    conn.execute(
        "UPDATE test_cases SET
            status='settled',
            actual_steam_sell_price=?1,
            actual_steam_net=?2,
            actual_ratio=?3,
            ratio_drift=?4,
            is_success=?5,
            settled_at=?6,
            settle_source=?7
         WHERE id=?8",
        params![
            actual_steam_sell_price,
            actual_steam_net,
            actual_ratio,
            ratio_drift,
            if is_success { 1 } else { 0 },
            settled_at,
            settle_source,
            id,
        ],
    )?;
    get_test_case(id)
}

pub fn delete_test_case(id: i64) -> rusqlite::Result<bool> {
    let conn = open_conn()?;
    Ok(conn.execute("DELETE FROM test_cases WHERE id = ?1", params![id])? > 0)
}
