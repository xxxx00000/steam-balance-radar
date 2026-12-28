use crate::config::utc_now_iso;
use crate::db;
use crate::scoring::score_item;
use chrono::{DateTime, NaiveDateTime, Utc};
use reqwest::Client;
use serde_json::{json, Value};
use std::collections::HashMap;
use std::time::Duration;

fn parse_iso(ts: &str) -> Option<DateTime<Utc>> {
    if let Ok(dt) = DateTime::parse_from_rfc3339(ts) {
        return Some(dt.with_timezone(&Utc));
    }
    let cleaned = ts.replace('Z', "");
    NaiveDateTime::parse_from_str(&cleaned, "%Y-%m-%dT%H:%M:%S")
        .ok()
        .map(|ndt| DateTime::<Utc>::from_naive_utc_and_offset(ndt, Utc))
}

async fn send_webhook(url: &str, title: &str, message: &str) {
    let clean = url.trim();
    if clean.is_empty() {
        return;
    }
    let payload = json!({
        "msg_type": "text",
        "content": {"text": format!("[{title}] {message}")},
        "text": format!("[{title}] {message}"),
        "title": title,
        "message": message,
    });
    if let Ok(client) = Client::builder().timeout(Duration::from_secs(6)).build() {
        let _ = client.post(clean).json(&payload).send().await;
    }
}

pub async fn evaluate_alerts(bypass_cooldown: bool) -> Vec<db::AlertEvent> {
    let rules: Vec<db::AlertRule> = db::list_alert_rules()
        .unwrap_or_default()
        .into_iter()
        .filter(|r| r.enabled != 0)
        .collect();
    if rules.is_empty() {
        return Vec::new();
    }
    let rows = db::fetch_all_items_with_snapshots().unwrap_or_default();
    let candles_map = db::fetch_candles_grouped(60).unwrap_or_default();
    let by_name: HashMap<String, db::ItemSnapshotRow> = rows
        .into_iter()
        .map(|r| (r.market_hash_name.clone(), r))
        .collect();
    let webhook_url = db::get_setting("webhook_url", "");
    let now_dt = Utc::now();
    let now_iso = utc_now_iso();
    let mut triggered = Vec::new();

    for rule in rules {
        let Some(row) = by_name.get(&rule.market_hash_name) else { continue };
        if !bypass_cooldown {
            if let Some(last_s) = rule.last_triggered_at.as_deref() {
                if let Some(last_dt) = parse_iso(last_s) {
                    if (now_dt - last_dt).num_seconds() < 3600 {
                        continue;
                    }
                }
            }
        }
        let candles = candles_map.get(&rule.market_hash_name).map(|v| v.as_slice()).unwrap_or(&[]);
        let scored = score_item(row, candles, "balanced", &rule.platform, true);
        let plat = rule.platform.as_str();
        let thr = rule.threshold;

        let disp_name = if scored.name_cn.trim().is_empty() {
            &scored.market_hash_name
        } else {
            &scored.name_cn
        };
        let matched: Option<(f64, String)> = match rule.rule_type.as_str() {
            "ratio_below" => {
                let val = if matches!(plat, "uuyp" | "eco" | "buff" | "c5") {
                    scored.ratio_by_platform.get(plat).copied().flatten()
                } else {
                    scored.ratio_clearing.or(scored.ratio_sell)
                };
                val.filter(|&v| v <= thr).map(|v| {
                    (v, format!("{} 当前可成交挂刀比例为 {:.4} ({:.2} 折)，已低于设定阈值 {:.4}", disp_name, v, v * 10.0, thr))
                })
            }
            "drop_1d_above" => {
                let drop = -scored.change_1d_pct;
                if drop >= thr {
                    Some((drop, format!("{} 近1日跌幅达 {:.2}%，超过预警阈值 {:.2}%", disp_name, drop, thr)))
                } else {
                    None
                }
            }
            "percentile_below" => {
                let pct = scored.price_percentile_30d;
                if pct <= thr {
                    Some((pct, format!("{} 当前处于近30日 {:.1}% 低位分位（阈值 <= {:.1}%）", disp_name, pct, thr)))
                } else {
                    None
                }
            }
            "price_below" => {
                let price = match plat {
                    "uuyp" => scored.uuyp_sell_price,
                    "eco" => scored.eco_sell_price,
                    "buff" => scored.buff_sell_price,
                    "c5" => scored.c5_sell_price,
                    _ => scored.best_buy_price,
                };
                price.filter(|&p| p <= thr).map(|p| {
                    (p, format!("{} 当前买入价 ¥{:.2}，已低于设定阈值 ¥{:.2}", disp_name, p, thr))
                })
            }
            _ => None,
        };

        let Some((metric, msg)) = matched else { continue };
        let title = format!("价格/比例预警 · {}", disp_name);
        if let Ok(evt) = db::create_alert_event(Some(rule.id), &rule.market_hash_name, &title, &msg, Some(metric)) {
            let _ = db::update_alert_rule(rule.id, None, None, None, None, Some(&now_iso));
            if !webhook_url.is_empty() {
                send_webhook(&webhook_url, &title, &msg).await;
            }
            triggered.push(evt);
        }
    }
    triggered
}

pub fn event_to_json(e: &db::AlertEvent) -> Value {
    serde_json::to_value(e).unwrap_or_else(|_| json!({}))
}
