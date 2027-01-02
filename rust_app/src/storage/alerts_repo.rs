use crate::config::utc_now_iso;
use crate::storage::schema::open_conn;
use rusqlite::{params, OptionalExtension, Row};
use serde::{Deserialize, Serialize};

#[derive(Debug, Clone, Serialize)]
pub struct AlertRule {
    pub id: i64,
    pub market_hash_name: String,
    pub name_cn: String,
    pub rule_type: String,
    pub platform: String,
    pub threshold: f64,
    pub enabled: i64,
    pub note: String,
    pub created_at: String,
    pub last_triggered_at: Option<String>,
}

fn map_alert_rule(r: &Row<'_>) -> rusqlite::Result<AlertRule> {
    Ok(AlertRule {
        id: r.get("id")?,
        market_hash_name: r.get("market_hash_name")?,
        name_cn: r.get("name_cn")?,
        rule_type: r.get("rule_type")?,
        platform: r.get("platform")?,
        threshold: r.get("threshold")?,
        enabled: r.get("enabled")?,
        note: r.get::<_, Option<String>>("note")?.unwrap_or_default(),
        created_at: r.get("created_at")?,
        last_triggered_at: r.get("last_triggered_at")?,
    })
}

pub fn list_alert_rules() -> rusqlite::Result<Vec<AlertRule>> {
    let conn = open_conn()?;
    let mut stmt = conn.prepare(
        "SELECT r.*, COALESCE(i.name_cn, r.market_hash_name) AS name_cn
         FROM alert_rules r LEFT JOIN items i ON r.market_hash_name = i.market_hash_name
         ORDER BY r.id DESC",
    )?;
    let rows = stmt.query_map([], map_alert_rule)?;
    rows.collect()
}

pub fn get_alert_rule(id: i64) -> rusqlite::Result<Option<AlertRule>> {
    let conn = open_conn()?;
    conn.query_row(
        "SELECT r.*, COALESCE(i.name_cn, r.market_hash_name) AS name_cn
         FROM alert_rules r LEFT JOIN items i ON r.market_hash_name = i.market_hash_name
         WHERE r.id = ?1",
        params![id],
        map_alert_rule,
    )
    .optional()
}

pub fn create_alert_rule(
    market_hash_name: &str,
    rule_type: &str,
    platform: &str,
    threshold: f64,
    note: &str,
    enabled: bool,
) -> rusqlite::Result<AlertRule> {
    let conn = open_conn()?;
    conn.execute(
        "INSERT INTO alert_rules (market_hash_name, rule_type, platform, threshold, enabled, note, created_at)
         VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7)",
        params![market_hash_name, rule_type, platform, threshold, if enabled { 1 } else { 0 }, note, utc_now_iso()],
    )?;
    let id = conn.last_insert_rowid();
    Ok(get_alert_rule(id)?.unwrap())
}

pub fn update_alert_rule(
    id: i64,
    enabled: Option<bool>,
    threshold: Option<f64>,
    platform: Option<&str>,
    note: Option<&str>,
    last_triggered_at: Option<&str>,
) -> rusqlite::Result<Option<AlertRule>> {
    let conn = open_conn()?;
    if let Some(v) = enabled {
        conn.execute("UPDATE alert_rules SET enabled = ?1 WHERE id = ?2", params![if v { 1 } else { 0 }, id])?;
    }
    if let Some(v) = threshold {
        conn.execute("UPDATE alert_rules SET threshold = ?1 WHERE id = ?2", params![v, id])?;
    }
    if let Some(v) = platform {
        conn.execute("UPDATE alert_rules SET platform = ?1 WHERE id = ?2", params![v, id])?;
    }
    if let Some(v) = note {
        conn.execute("UPDATE alert_rules SET note = ?1 WHERE id = ?2", params![v, id])?;
    }
    if let Some(v) = last_triggered_at {
        conn.execute("UPDATE alert_rules SET last_triggered_at = ?1 WHERE id = ?2", params![v, id])?;
    }
    get_alert_rule(id)
}

pub fn delete_alert_rule(id: i64) -> rusqlite::Result<bool> {
    let conn = open_conn()?;
    Ok(conn.execute("DELETE FROM alert_rules WHERE id = ?1", params![id])? > 0)
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct AlertEvent {
    pub id: i64,
    pub rule_id: Option<i64>,
    pub market_hash_name: String,
    pub name_cn: String,
    pub title: String,
    pub message: String,
    pub metric_value: Option<f64>,
    pub is_read: i64,
    pub created_at: String,
}

pub fn create_alert_event(
    rule_id: Option<i64>,
    market_hash_name: &str,
    title: &str,
    message: &str,
    metric_value: Option<f64>,
) -> rusqlite::Result<AlertEvent> {
    let conn = open_conn()?;
    let now = utc_now_iso();
    conn.execute(
        "INSERT INTO alert_events (rule_id, market_hash_name, title, message, metric_value, is_read, created_at)
         VALUES (?1, ?2, ?3, ?4, ?5, 0, ?6)",
        params![rule_id, market_hash_name, title, message, metric_value, now],
    )?;
    let id = conn.last_insert_rowid();
    conn.query_row(
        "SELECT e.*, COALESCE(i.name_cn, e.market_hash_name) AS name_cn
         FROM alert_events e LEFT JOIN items i ON e.market_hash_name = i.market_hash_name WHERE e.id = ?1",
        params![id],
        |r| {
            Ok(AlertEvent {
                id: r.get("id")?,
                rule_id: r.get("rule_id")?,
                market_hash_name: r.get("market_hash_name")?,
                name_cn: r.get("name_cn")?,
                title: r.get("title")?,
                message: r.get("message")?,
                metric_value: r.get("metric_value")?,
                is_read: r.get("is_read")?,
                created_at: r.get("created_at")?,
            })
        },
    )
}

pub fn list_alert_events(limit: i64) -> rusqlite::Result<Vec<AlertEvent>> {
    let conn = open_conn()?;
    let mut stmt = conn.prepare(
        "SELECT e.*, COALESCE(i.name_cn, e.market_hash_name) AS name_cn
         FROM alert_events e LEFT JOIN items i ON e.market_hash_name = i.market_hash_name
         ORDER BY e.id DESC LIMIT ?1",
    )?;
    let rows = stmt.query_map(params![limit], |r| {
        Ok(AlertEvent {
            id: r.get("id")?,
            rule_id: r.get("rule_id")?,
            market_hash_name: r.get("market_hash_name")?,
            name_cn: r.get("name_cn")?,
            title: r.get("title")?,
            message: r.get("message")?,
            metric_value: r.get("metric_value")?,
            is_read: r.get("is_read")?,
            created_at: r.get("created_at")?,
        })
    })?;
    rows.collect()
}

pub fn count_unread_alerts() -> i64 {
    open_conn()
        .and_then(|c| c.query_row("SELECT COUNT(*) FROM alert_events WHERE is_read = 0", [], |r| r.get(0)))
        .unwrap_or(0)
}

pub fn mark_all_alerts_read() -> rusqlite::Result<usize> {
    let conn = open_conn()?;
    conn.execute("UPDATE alert_events SET is_read = 1 WHERE is_read = 0", [])
}

