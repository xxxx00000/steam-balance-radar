use crate::storage::schema::{default_settings, open_conn};
use rusqlite::{params, OptionalExtension};
use std::collections::HashMap;

pub fn get_all_settings() -> HashMap<String, String> {
    let mut map: HashMap<String, String> = default_settings()
        .into_iter()
        .map(|(k, v)| (k.to_string(), v))
        .collect();
    if let Ok(conn) = open_conn() {
        if let Ok(mut stmt) = conn.prepare("SELECT key, value FROM settings") {
            if let Ok(rows) = stmt.query_map([], |r| Ok((r.get::<_, String>(0)?, r.get::<_, String>(1)?))) {
                for row in rows.flatten() {
                    map.insert(row.0, row.1);
                }
            }
        }
    }
    map
}

pub fn get_setting(key: &str, default: &str) -> String {
    if let Ok(conn) = open_conn() {
        if let Ok(Some(v)) = conn
            .query_row("SELECT value FROM settings WHERE key = ?1", params![key], |r| {
                r.get::<_, String>(0)
            })
            .optional()
        {
            return v;
        }
    }
    default.to_string()
}

pub fn update_settings(updates: &[(&str, &str)]) -> rusqlite::Result<()> {
    let mut conn = open_conn()?;
    let tx = conn.transaction()?;
    for (k, v) in updates {
        tx.execute(
            "INSERT INTO settings (key, value) VALUES (?1, ?2)
             ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            params![k, v],
        )?;
    }
    tx.commit()
}
