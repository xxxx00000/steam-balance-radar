use crate::autostart;
use crate::backtest;
use crate::config::{round1, round2, round4, trim_working_set, utc_now_iso};
use crate::db;
use crate::notifier;
use crate::providers::{
    enrich_item_from_steamdt, enrich_single_item_from_csqaq, fetch_price_overview, CSQAQClient,
    SteamDTClient,
};
use crate::scheduler::AppScheduler;
use crate::scoring::{
    build_smart_picks_with_macro, compute_listing_guidance, goal_to_strategy, latest_market_regime,
    score_item, score_item_with_regime, snapshot_clearing_price, tier_rank,
};
use crate::steam_fee::{calc_knife_ratio, calc_steam_net_proceeds};
use crate::ui_host::UiLauncher;
use axum::{
    extract::{Path, Query, State},
    http::{header, StatusCode},
    response::{IntoResponse, Response},
    routing::{delete, get, patch, post},
    Json, Router,
};
use chrono::{DateTime, Duration, NaiveDateTime, Utc};
use serde::Deserialize;
use serde_json::{json, Value};
use std::collections::HashMap;
use std::sync::atomic::Ordering;
use std::sync::Arc;

const STATIC_INDEX: &[u8] = include_bytes!("../../app/static/index.html");
const STATIC_CSS: &[u8] = include_bytes!("../../app/static/styles.css");
const STATIC_JS: &[u8] = include_bytes!("../../app/static/app.js");
const STATIC_ICO: &[u8] = include_bytes!("../../app/static/assets/app_icon.ico");
const STATIC_PNG: &[u8] = include_bytes!("../../app/static/assets/app_icon.png");

const MASKED_PLACEHOLDER: &str = "********";

#[derive(Clone)]
pub struct AppState {
    pub sched: Arc<AppScheduler>,
    pub ui: Arc<UiLauncher>,
}

fn static_resp(content_type: &'static str, body: &'static [u8]) -> Response {
    ([(header::CONTENT_TYPE, content_type)], body).into_response()
}

fn mask_secret(s: &str) -> String {
    let clean = s.trim();
    if clean.is_empty() {
        return String::new();
    }
    if clean.chars().count() <= 6 {
        return MASKED_PLACEHOLDER.to_string();
    }
    let chars: Vec<char> = clean.chars().collect();
    let head: String = chars[..3].iter().collect();
    let tail: String = chars[chars.len() - 3..].iter().collect();
    format!("{head}***{tail}")
}

fn parse_dt_utc(ts: &str) -> DateTime<Utc> {
    if let Ok(dt) = DateTime::parse_from_rfc3339(ts) {
        return dt.with_timezone(&Utc);
    }
    let cleaned = ts.replace('Z', "");
    NaiveDateTime::parse_from_str(&cleaned, "%Y-%m-%dT%H:%M:%S")
        .ok()
        .map(|ndt| DateTime::<Utc>::from_naive_utc_and_offset(ndt, Utc))
        .unwrap_or_else(Utc::now)
}

fn sync_progress_summary(settings: &HashMap<String, String>, sched: &AppScheduler) -> Value {
    let target = settings.get("catalog_target_items").and_then(|s| s.parse::<i64>().ok()).unwrap_or(2000).max(100);
    let batch = settings.get("sync_batch_size").and_then(|s| s.parse::<i64>().ok()).unwrap_or(500).max(100);
    let base_pages = ((target + batch - 1) / batch).max(1);
    let stored = settings.get("total_sync_pages").and_then(|s| s.parse::<i64>().ok()).unwrap_or(base_pages);
    let total_pages = stored.clamp(base_pages, base_pages + 3);
    let mut next_page = settings.get("csqaq_page_cursor").and_then(|s| s.parse::<i64>().ok()).unwrap_or(1);
    if next_page < 1 || next_page > total_pages {
        next_page = 1;
    }
    let last_page = settings.get("last_synced_page").and_then(|s| s.parse::<i64>().ok()).unwrap_or(0);
    let mut rt = sched.runtime_status();
    if let Some(m) = rt.as_object_mut() {
        m.insert("provider_mode".to_string(), json!(settings.get("provider_mode").cloned().unwrap_or_else(|| "demo".to_string())));
        m.insert("last_sync_at".to_string(), json!(settings.get("last_sync_at").cloned().unwrap_or_default()));
        m.insert("last_sync_status".to_string(), json!(settings.get("last_sync_status").cloned().unwrap_or_else(|| "idle".to_string())));
        m.insert("last_sync_message".to_string(), json!(settings.get("last_sync_message").cloned().unwrap_or_default()));
        m.insert("catalog_target_items".to_string(), json!(target));
        m.insert("last_synced_page".to_string(), json!(last_page));
        m.insert("total_sync_pages".to_string(), json!(total_pages));
        m.insert("next_sync_page".to_string(), json!(next_page));
    }
    rt
}

fn public_settings_view(sched: &AppScheduler) -> Value {
    let raw = db::get_all_settings();
    let target = raw.get("catalog_target_items").and_then(|s| s.parse::<i64>().ok()).unwrap_or(2000).clamp(100, 5000);
    let batch = raw.get("sync_batch_size").and_then(|s| s.parse::<i64>().ok()).unwrap_or(500).clamp(100, 500);
    let base_pages = ((target + batch - 1) / batch).max(1);
    let stored = raw.get("total_sync_pages").and_then(|s| s.parse::<i64>().ok()).unwrap_or(base_pages);
    let total_pages = stored.clamp(base_pages, base_pages + 3);
    let mut cursor = raw.get("csqaq_page_cursor").and_then(|s| s.parse::<i64>().ok()).unwrap_or(1);
    if cursor < 1 || cursor > total_pages { cursor = 1; }
    let last_page = raw.get("last_synced_page").and_then(|s| s.parse::<i64>().ok()).unwrap_or(0);
    let c_tok = raw.get("csqaq_token").map(|s| s.as_str()).unwrap_or("");
    let s_key = raw.get("steamdt_api_key").map(|s| s.as_str()).unwrap_or("");
    let rt = sched.runtime_status();
    let mut obj = json!({
        "provider_mode": raw.get("provider_mode").cloned().unwrap_or_else(|| "demo".to_string()),
        "csqaq_token_masked": mask_secret(c_tok),
        "has_csqaq_token": !c_tok.trim().is_empty(),
        "steamdt_api_key_masked": mask_secret(s_key),
        "has_steamdt_api_key": !s_key.trim().is_empty(),
        "poll_interval_minutes": raw.get("poll_interval_minutes").and_then(|s| s.parse::<i64>().ok()).unwrap_or(15),
        "webhook_url": raw.get("webhook_url").cloned().unwrap_or_default(),
        "steam_verify_enabled": raw.get("steam_verify_enabled").map(|s| s == "true").unwrap_or(true),
        "last_sync_at": raw.get("last_sync_at").cloned().unwrap_or_default(),
        "last_sync_status": raw.get("last_sync_status").cloned().unwrap_or_else(|| "idle".to_string()),
        "last_sync_message": raw.get("last_sync_message").cloned().unwrap_or_default(),
        "auto_start": autostart::is_autostart_enabled(),
        "minimize_to_tray": raw.get("minimize_to_tray").map(|s| s == "true").unwrap_or(true),
        "catalog_target_items": target,
        "sync_batch_size": batch,
        "csqaq_page_cursor": cursor,
        "last_synced_page": last_page,
        "total_sync_pages": total_pages,
        "cached_items_count": db::count_items(),
        "history_auto_enrich": raw.get("history_auto_enrich").map(|s| s == "true").unwrap_or(true),
        "history_target_items": raw.get("history_target_items").and_then(|s| s.parse::<i64>().ok()).unwrap_or(300).clamp(50, 1000),
        "history_deep_items": db::count_deep_history_items(30),
        "history_15d_items": db::count_deep_history_items(15),
        "last_history_enrich_at": raw.get("last_history_enrich_at").cloned().unwrap_or_default(),
        "last_history_enrich_msg": raw.get("last_history_enrich_msg").cloned().unwrap_or_default(),
        "csqaq_ip_status": raw.get("csqaq_ip_status").cloned().unwrap_or_default(),
    });
    if let (Some(om), Some(rm)) = (obj.as_object_mut(), rt.as_object()) {
        for (k, v) in rm {
            om.insert(k.clone(), v.clone());
        }
    }
    obj
}

pub fn build_router(state: AppState) -> Router {
    Router::new()
        .route("/", get(|| async { static_resp("text/html; charset=utf-8", STATIC_INDEX) }))
        .route("/static/styles.css", get(|| async { static_resp("text/css; charset=utf-8", STATIC_CSS) }))
        .route("/static/app.js", get(|| async { static_resp("application/javascript; charset=utf-8", STATIC_JS) }))
        .route("/static/assets/app_icon.ico", get(|| async { static_resp("image/x-icon", STATIC_ICO) }))
        .route("/static/assets/app_icon.png", get(|| async { static_resp("image/png", STATIC_PNG) }))
        .route("/api/health", get(health))
        .route("/api/internal/close-action", get(internal_close_action))
        .route("/api/internal/show-window", post(internal_show_window))
        .route("/api/internal/quit", post(internal_quit))
        .route("/api/market/smart-picks", get(get_smart_picks))
        .route("/api/market/recommendations", get(get_recommendations))
        .route("/api/market/items/*market_hash_name", get(item_get_or_verify).post(item_verify_steam))
        .route("/api/alerts/rules", get(get_alert_rules).post(create_alert_rule))
        .route("/api/alerts/rules/:id", patch(patch_alert_rule).delete(delete_alert_rule))
        .route("/api/alerts/events", get(get_alert_events))
        .route("/api/alerts/events/read-all", post(read_all_alerts))
        .route("/api/alerts/evaluate", post(evaluate_alerts_now))
        .route("/api/holdings", get(get_holdings).post(add_holding))
        .route("/api/holdings/:id", patch(patch_holding).delete(delete_holding))
        .route("/api/holdings/:id/sell", post(sell_holding))
        .route("/api/backtest/cases", get(get_cases).post(add_case))
        .route("/api/backtest/cases/capture-top", post(capture_top))
        .route("/api/backtest/cases/settle-due", post(settle_due))
        .route("/api/backtest/cases/:id/settle", post(settle_one))
        .route("/api/backtest/cases/:id", delete(remove_case))
        .route("/api/backtest/historical", post(historical_backtest))
        .route("/api/backtest/enrich-history", post(enrich_history))
        .route("/api/settings", get(get_settings).put(put_settings))
        .route("/api/settings/test-provider", post(test_provider))
        .route("/api/settings/bind-csqaq-ip", post(bind_csqaq_ip))
        .route("/api/settings/sync", post(trigger_sync))
        .with_state(state)
}

async fn health() -> Json<Value> {
    Json(json!({
        "status": "ok",
        "engine": "rust-v3",
        "items_count": db::count_items(),
        "provider_mode": db::get_setting("provider_mode", "demo"),
    }))
}

async fn internal_close_action(State(st): State<AppState>) -> Json<Value> {
    if st.sched.force_quit.load(Ordering::Relaxed) {
        return Json(json!({"action": "quit"}));
    }
    let min_to_tray = db::get_setting("minimize_to_tray", "true") == "true";
    if min_to_tray {
        tokio::spawn(async {
            tokio::time::sleep(std::time::Duration::from_millis(250)).await;
            trim_working_set();
        });
        Json(json!({"action": "minimize"}))
    } else {
        Json(json!({"action": "quit"}))
    }
}

async fn internal_show_window(State(st): State<AppState>) -> Json<Value> {
    st.ui.open_or_focus();
    Json(json!({"ok": true}))
}

async fn internal_quit(State(st): State<AppState>) -> Json<Value> {
    st.sched.force_quit.store(true, Ordering::Relaxed);
    st.sched.quit_notify.notify_one();
    Json(json!({"ok": true}))
}

#[derive(Deserialize)]
struct SmartPicksQuery {
    budget: Option<f64>,
    goal: Option<String>,
    platform: Option<String>,
    max_ratio: Option<f64>,
    include_cheap_cases: Option<bool>,
}

async fn get_smart_picks(State(st): State<AppState>, Query(q): Query<SmartPicksQuery>) -> Json<Value> {
    let budget = q.budget.unwrap_or(500.0).clamp(1.0, 100_000.0);
    let goal = q.goal.unwrap_or_else(|| "safe".to_string());
    let platform = q.platform.unwrap_or_else(|| "best".to_string());
    let max_ratio = q.max_ratio.unwrap_or(0.80).clamp(0.50, 0.95);
    let inc_cases = q.include_cheap_cases.unwrap_or(false);
    let strategy = goal_to_strategy(&goal);

    let rows = db::fetch_all_items_with_snapshots().unwrap_or_default();
    let candles = db::fetch_candles_grouped(60).unwrap_or_default();
    let mkt_regime = latest_market_regime(&candles);
    let settings = db::get_all_settings();
    let macro_json = settings.get("macro_market_json").map(|s| s.as_str()).unwrap_or("");
    let scored: Vec<_> = rows
        .iter()
        .map(|r| {
            let cs = candles.get(&r.market_hash_name).map(|v| v.as_slice()).unwrap_or(&[]);
            score_item_with_regime(r, cs, strategy, &platform, true, mkt_regime)
        })
        .collect();
    let smart = build_smart_picks_with_macro(&scored, budget, &goal, 9, max_ratio, 12.0, inc_cases, macro_json);
    let mut sum = sync_progress_summary(&settings, &st.sched);
    if let Some(m) = sum.as_object_mut() {
        m.insert("total_items".to_string(), json!(scored.len()));
        m.insert("unread_alerts".to_string(), json!(db::count_unread_alerts()));
    }
    let mut val = serde_json::to_value(smart).unwrap_or_else(|_| json!({}));
    if let Some(m) = val.as_object_mut() {
        m.insert("summary".to_string(), sum);
    }
    Json(val)
}

#[derive(Deserialize)]
struct RecQuery {
    strategy: Option<String>,
    platform: Option<String>,
    min_price: Option<f64>,
    max_price: Option<f64>,
    max_ratio: Option<f64>,
    min_volume: Option<i64>,
    max_cv: Option<f64>,
    hide_high_risk: Option<bool>,
    min_tier: Option<String>,
    search: Option<String>,
    sort_by: Option<String>,
    sort_dir: Option<String>,
    page: Option<usize>,
    page_size: Option<usize>,
}

async fn get_recommendations(State(st): State<AppState>, Query(q): Query<RecQuery>) -> Json<Value> {
    let strategy = q.strategy.unwrap_or_else(|| "balanced".to_string());
    let platform = q.platform.unwrap_or_else(|| "best".to_string());
    let rows = db::fetch_all_items_with_snapshots().unwrap_or_default();
    let candles = db::fetch_candles_grouped(60).unwrap_or_default();
    let mkt_regime = latest_market_regime(&candles);
    let all_scored: Vec<_> = rows
        .iter()
        .map(|r| {
            let cs = candles.get(&r.market_hash_name).map(|v| v.as_slice()).unwrap_or(&[]);
            score_item_with_regime(r, cs, &strategy, &platform, true, mkt_regime)
        })
        .collect();

    let kw = q.search.unwrap_or_default().trim().to_lowercase();
    let min_tr = q
        .min_tier
        .as_deref()
        .map(|s| s.trim().to_uppercase())
        .filter(|s| matches!(s.as_str(), "S" | "A" | "B" | "C"))
        .map(|s| tier_rank(&s))
        .unwrap_or(0);
    let hide_hr = q.hide_high_risk.unwrap_or(false);

    let mut filtered: Vec<_> = all_scored
        .iter()
        .filter(|it| {
            if let Some(mp) = q.min_price { if it.best_buy_price.map(|p| p < mp).unwrap_or(true) { return false; } }
            if let Some(xp) = q.max_price { if it.best_buy_price.map(|p| p > xp).unwrap_or(true) { return false; } }
            let r = it.ratio_clearing.or(it.ratio_sell);
            if let Some(mr) = q.max_ratio { if r.map(|rv| rv > mr).unwrap_or(true) { return false; } }
            if let Some(mv) = q.min_volume { if it.steam_volume_24h < mv { return false; } }
            if let Some(mc) = q.max_cv { if it.cv_14d > mc { return false; } }
            if min_tr > 0 && tier_rank(&it.liquidity_tier) < min_tr { return false; }
            if hide_hr && it.risk_level == "high" { return false; }
            if !kw.is_empty() {
                let hay = format!("{} {} {}", it.market_hash_name, it.name_cn, it.category).to_lowercase();
                if !hay.contains(&kw) { return false; }
            }
            true
        })
        .collect();

    let reverse = q.sort_dir.as_deref().unwrap_or("desc").to_lowercase() != "asc";
    let key_name = q.sort_by.as_deref().unwrap_or("total_score");
    let get_val = |it: &crate::scoring::ScoredItem| -> Option<f64> {
        match key_name {
            "ratio_clearing" => it.ratio_clearing,
            "ratio_sell" => it.ratio_sell,
            "ratio_buy" => it.ratio_buy,
            "best_buy_price" => it.best_buy_price,
            "steam_sell_price" => it.steam_sell_price,
            "steam_volume_24h" => Some(it.steam_volume_24h as f64),
            "liquidity_score" => Some(it.liquidity_score),
            "cv_14d" => Some(it.cv_14d),
            "change_7d_pct" => Some(it.change_7d_pct),
            "price_percentile_30d" => Some(it.price_percentile_30d),
            _ => Some(it.total_score),
        }
    };
    filtered.sort_by(|a, b| {
        if matches!(key_name, "ratio_clearing" | "ratio_sell" | "ratio_buy") && !reverse {
            let ka = (if get_val(a).is_none() { 1 } else { 0 }, get_val(a).unwrap_or(999.0));
            let kb = (if get_val(b).is_none() { 1 } else { 0 }, get_val(b).unwrap_or(999.0));
            return ka.0.cmp(&kb.0).then(ka.1.total_cmp(&kb.1));
        }
        let ka = get_val(a).unwrap_or(if reverse { -1e9 } else { 1e9 });
        let kb = get_val(b).unwrap_or(if reverse { -1e9 } else { 1e9 });
        if reverse { kb.total_cmp(&ka) } else { ka.total_cmp(&kb) }
    });

    let lowest_ratio = filtered
        .iter()
        .filter(|it| it.risk_level != "high")
        .filter_map(|it| it.ratio_clearing.or(it.ratio_sell))
        .reduce(f64::min);
    let low_risk_good_count = filtered
        .iter()
        .filter(|it| {
            it.risk_level != "high"
                && matches!(it.liquidity_tier.as_str(), "S" | "A" | "B")
                && it.ratio_clearing.or(it.ratio_sell).map(|r| r <= 0.80).unwrap_or(false)
        })
        .count();

    let page_size = q.page_size.unwrap_or(100).clamp(20, 500);
    let total_filtered = filtered.len();
    let total_pages = ((total_filtered + page_size - 1) / page_size).max(1);
    let safe_page = q.page.unwrap_or(1).max(1).min(total_pages);
    let start = (safe_page - 1) * page_size;
    let end = (start + page_size).min(total_filtered);
    let paged: Vec<_> = filtered[start..end].to_vec();

    let settings = db::get_all_settings();
    let mut sum = sync_progress_summary(&settings, &st.sched);
    if let Some(m) = sum.as_object_mut() {
        m.insert("total_items".to_string(), json!(all_scored.len()));
        m.insert("matched_items".to_string(), json!(total_filtered));
        m.insert("lowest_ratio".to_string(), json!(lowest_ratio));
        m.insert("low_risk_good_count".to_string(), json!(low_risk_good_count));
        m.insert("unread_alerts".to_string(), json!(db::count_unread_alerts()));
    }
    Json(json!({
        "items": paged,
        "pagination": {
            "page": safe_page,
            "page_size": page_size,
            "total_filtered": total_filtered,
            "total_pages": total_pages,
        },
        "summary": sum,
    }))
}

#[derive(Deserialize)]
struct ItemDetailQuery {
    strategy: Option<String>,
    platform: Option<String>,
    enrich: Option<bool>,
}

async fn item_get_or_verify(Path(raw_name): Path<String>, Query(q): Query<ItemDetailQuery>) -> Response {
    let mhn = raw_name;
    let Ok(Some(mut row)) = db::fetch_item_detail(&mhn) else {
        return (StatusCode::NOT_FOUND, Json(json!({"detail": "未找到该饰品"}))).into_response();
    };
    if q.enrich.unwrap_or(true) {
        let sdt_key = db::get_setting("steamdt_api_key", "");
        if !sdt_key.trim().is_empty() {
            enrich_item_from_steamdt(&mhn, &sdt_key, 90).await;
        }
        enrich_single_item_from_csqaq(&mhn).await;
        if let Ok(Some(updated)) = db::fetch_item_detail(&mhn) {
            row = updated;
        }
    }
    let candles = db::fetch_item_candles(&mhn, 60).unwrap_or_default();
    let scored = score_item(
        &row,
        &candles,
        q.strategy.as_deref().unwrap_or("balanced"),
        q.platform.as_deref().unwrap_or("best"),
        true,
    );
    let enriched_candles: Vec<Value> = candles
        .iter()
        .map(|c| {
            let best_p = [c.uuyp_price, c.eco_price, c.buff_price]
                .into_iter()
                .flatten()
                .filter(|&p| p > 0.0)
                .reduce(f64::min);
            json!({
                "market_hash_name": c.market_hash_name,
                "candle_date": c.candle_date,
                "steam_price": c.steam_price,
                "uuyp_price": c.uuyp_price,
                "eco_price": c.eco_price,
                "buff_price": c.buff_price,
                "volume": c.volume,
                "source": c.source,
                "ratio_sell": calc_knife_ratio(best_p, c.steam_price),
            })
        })
        .collect();
    Json(json!({"item": scored, "candles": enriched_candles})).into_response()
}

async fn item_verify_steam(Path(raw_path): Path<String>) -> Response {
    let Some(trimmed) = raw_path.strip_suffix("/verify-steam") else {
        return (StatusCode::NOT_FOUND, Json(json!({"detail": "未找到接口"}))).into_response();
    };
    let mhn = trimmed.to_string();
    let Ok(Some(row)) = db::fetch_item_detail(&mhn) else {
        return (StatusCode::NOT_FOUND, Json(json!({"detail": "未找到该饰品"}))).into_response();
    };
    let mut res = fetch_price_overview(&mhn).await;
    if res.get("ok").and_then(|v| v.as_bool()) != Some(true) {
        let sdt_key = db::get_setting("steamdt_api_key", "");
        let csqaq_tok = db::get_setting("csqaq_token", "");
        let mut fallback_ok = false;
        if !sdt_key.trim().is_empty() {
            let sdt = SteamDTClient::new(&sdt_key);
            if let Some(q) = sdt.fetch_single_quote(&mhn, &row.name_cn).await {
                if let Some(sp) = q.steam_sell_price {
                    let (sa, ba, ua, ca) = sdt.fetch_avg_prices_parsed(&mhn).await;
                    let _ = db::update_snapshot_avg_7d(&mhn, sa, ba, ua, ca);
                    let _ = db::update_snapshot_steam_price(&mhn, Some(sp), None, sa);
                    res = json!({"ok": true, "source": "steamdt_live", "lowest_price": sp, "median_price": sa, "volume": null});
                    fallback_ok = true;
                }
            }
        }
        if !fallback_ok && !csqaq_tok.trim().is_empty() {
            if let Some(gid) = row.csqaq_good_id {
                if let Some(d) = CSQAQClient::new(&csqaq_tok).fetch_good_detail(gid).await {
                    if let Some(sp) = d.steam_sell_price {
                        let _ = db::update_snapshot_steam_price(&mhn, Some(sp), d.steam_turnover_24h, None);
                        res = json!({"ok": true, "source": "csqaq_live", "lowest_price": sp, "median_price": null, "volume": d.steam_turnover_24h});
                        fallback_ok = true;
                    }
                }
            }
        }
        if !fallback_ok {
            return Json(json!({"ok": false, "error": res.get("error").and_then(|v| v.as_str()).unwrap_or("校对失败"), "item": null})).into_response();
        }
    } else {
        let low = res.get("lowest_price").and_then(|v| v.as_f64());
        let med = res.get("median_price").and_then(|v| v.as_f64());
        let vol = res.get("volume").and_then(|v| v.as_i64());
        let _ = db::update_snapshot_steam_price(&mhn, low, vol, med);
        if let Some(m) = res.as_object_mut() { m.insert("source".to_string(), json!("steam_live")); }
    }
    let updated = db::fetch_item_detail(&mhn).ok().flatten().unwrap_or(row);
    let candles = db::fetch_item_candles(&mhn, 60).unwrap_or_default();
    let scored = score_item(&updated, &candles, "balanced", "best", true);
    Json(json!({"ok": true, "steam_overview": res, "item": scored})).into_response()
}

async fn get_alert_rules() -> Json<Value> {
    Json(json!({"rules": db::list_alert_rules().unwrap_or_default()}))
}

#[derive(Deserialize)]
struct AlertRuleCreate {
    market_hash_name: String,
    rule_type: String,
    platform: Option<String>,
    threshold: f64,
    note: Option<String>,
    enabled: Option<bool>,
}

async fn create_alert_rule(Json(p): Json<AlertRuleCreate>) -> Response {
    let plat = p.platform.as_deref().unwrap_or("best");
    if p.market_hash_name.trim().is_empty()
        || !matches!(p.rule_type.as_str(), "ratio_below" | "drop_1d_above" | "percentile_below" | "price_below")
        || !matches!(plat, "best" | "uuyp" | "eco" | "buff" | "c5")
        || p.threshold <= 0.0
    {
        return (StatusCode::UNPROCESSABLE_ENTITY, Json(json!({"detail": "无效的预警参数"}))).into_response();
    }
    match db::create_alert_rule(&p.market_hash_name, &p.rule_type, plat, p.threshold, p.note.as_deref().unwrap_or(""), p.enabled.unwrap_or(true)) {
        Ok(rule) => Json(json!({"rule": rule})).into_response(),
        Err(e) => (StatusCode::INTERNAL_SERVER_ERROR, Json(json!({"detail": e.to_string()}))).into_response(),
    }
}

#[derive(Deserialize)]
struct AlertRulePatch {
    enabled: Option<bool>,
    threshold: Option<f64>,
    platform: Option<String>,
    note: Option<String>,
}

async fn patch_alert_rule(Path(id): Path<i64>, Json(p): Json<AlertRulePatch>) -> Response {
    if let Some(ref plat) = p.platform {
        if !matches!(plat.as_str(), "best" | "uuyp" | "eco" | "buff" | "c5") {
            return (StatusCode::UNPROCESSABLE_ENTITY, Json(json!({"detail": "无效平台"}))).into_response();
        }
    }
    if p.threshold.map(|t| t <= 0.0).unwrap_or(false) {
        return (StatusCode::UNPROCESSABLE_ENTITY, Json(json!({"detail": "阈值必须大于 0"}))).into_response();
    }
    match db::update_alert_rule(id, p.enabled, p.threshold, p.platform.as_deref(), p.note.as_deref(), None) {
        Ok(Some(rule)) => Json(json!({"rule": rule})).into_response(),
        Ok(None) => (StatusCode::NOT_FOUND, Json(json!({"detail": "未找到预警规则"}))).into_response(),
        Err(e) => (StatusCode::INTERNAL_SERVER_ERROR, Json(json!({"detail": e.to_string()}))).into_response(),
    }
}

async fn delete_alert_rule(Path(id): Path<i64>) -> Response {
    if db::delete_alert_rule(id).unwrap_or(false) {
        Json(json!({"ok": true})).into_response()
    } else {
        (StatusCode::NOT_FOUND, Json(json!({"detail": "未找到预警规则"}))).into_response()
    }
}

#[derive(Deserialize)]
struct LimitQuery { limit: Option<i64> }

async fn get_alert_events(Query(q): Query<LimitQuery>) -> Json<Value> {
    Json(json!({
        "events": db::list_alert_events(q.limit.unwrap_or(100)).unwrap_or_default(),
        "unread_count": db::count_unread_alerts(),
    }))
}

async fn read_all_alerts() -> Json<Value> {
    let n = db::mark_all_alerts_read().unwrap_or(0);
    Json(json!({"ok": true, "marked_read": n, "unread_count": 0}))
}

async fn evaluate_alerts_now() -> Json<Value> {
    let evs = notifier::evaluate_alerts(true).await;
    let ev_json: Vec<Value> = evs.iter().map(notifier::event_to_json).collect();
    Json(json!({"ok": true, "triggered_count": ev_json.len(), "events": ev_json, "unread_count": db::count_unread_alerts()}))
}

fn enrich_holding_row(
    h: &db::HoldingRow,
    snap: Option<&db::ItemSnapshotRow>,
    candles: Option<&[db::CandleRow]>,
    now: DateTime<Utc>,
) -> (Value, f64, Option<f64>, bool, f64) {
    let bdt = parse_dt_utc(&h.bought_at);
    let ld = if h.trade_lock_days <= 0 { 7 } else { h.trade_lock_days };
    let udt = bdt + Duration::days(ld);
    let total_sec = (ld.max(1) * 86400) as f64;
    let elap = (now - bdt).num_seconds().max(0) as f64;
    let rem = (udt - now).num_seconds().max(0) as f64;
    let is_un = rem <= 0.0;
    let rem_h = round1(rem / 3600.0);
    let qty = h.quantity.max(1);
    let total_cost = round2(h.buy_price * qty as f64);
    let cur_ss = snap.and_then(|s| s.steam_sell_price);
    let cur_sb = snap.and_then(|s| s.steam_buy_price);
    let valid_b = matches!((cur_ss, cur_sb), (Some(ss), Some(sb)) if sb > 0.0 && sb <= ss);
    let cur_clr = snap.and_then(snapshot_clearing_price);
    let cur_net = cur_clr.map(|c| calc_steam_net_proceeds(c).net_proceeds);
    let est_tot_net = cur_net.map(|n| round2(n * qty as f64));
    let est_ratio = calc_knife_ratio(Some(h.buy_price), cur_clr);
    let highs: Vec<f64> = candles
        .unwrap_or(&[])
        .iter()
        .filter_map(|c| c.steam_high.or(c.steam_price).filter(|&v| v > 0.0))
        .collect();
    let (inst_p, inst_net, list_p, list_net) = compute_listing_guidance(
        cur_ss,
        if valid_b { cur_sb } else { None },
        valid_b,
        cur_clr,
        snap.and_then(|s| s.steam_avg_7d),
        &highs,
    );
    let inst_ratio = calc_knife_ratio(Some(h.buy_price), inst_p);
    let list_ratio = calc_knife_ratio(Some(h.buy_price), list_p);
    let realized = if h.status == "sold" {
        h.sold_net_proceeds.filter(|&sn| sn > 0.0 && total_cost > 0.0).map(|sn| round4(total_cost / sn))
    } else {
        None
    };
    let mut obj = serde_json::to_value(h).unwrap_or_else(|_| json!({}));
    if let Some(m) = obj.as_object_mut() {
        m.insert("unlock_at".to_string(), json!(udt.format("%Y-%m-%dT%H:%M:%S+00:00").to_string()));
        m.insert("remaining_hours".to_string(), json!(rem_h));
        m.insert("is_unlocked".to_string(), json!(is_un));
        m.insert("lock_progress_pct".to_string(), json!(round1((elap / total_sec * 100.0).min(100.0))));
        m.insert("total_cost".to_string(), json!(total_cost));
        m.insert("current_steam_sell".to_string(), json!(cur_ss));
        m.insert("current_clearing_sell".to_string(), json!(cur_clr));
        m.insert("current_steam_net".to_string(), json!(cur_net));
        m.insert("est_total_steam_net".to_string(), json!(est_tot_net));
        m.insert("est_ratio".to_string(), json!(est_ratio));
        m.insert("instant_sell_price".to_string(), json!(inst_p));
        m.insert("instant_net_proceeds".to_string(), json!(inst_net));
        m.insert("instant_ratio".to_string(), json!(inst_ratio));
        m.insert("recommended_list_price".to_string(), json!(list_p));
        m.insert("recommended_list_net".to_string(), json!(list_net));
        m.insert("recommended_list_ratio".to_string(), json!(list_ratio));
        m.insert("realized_ratio".to_string(), json!(realized));
    }
    (obj, total_cost, est_tot_net, is_un, rem_h)
}

fn enrich_single_holding(h: &db::HoldingRow) -> Value {
    let snap = db::fetch_item_detail(&h.market_hash_name).ok().flatten();
    let cs = db::fetch_item_candles(&h.market_hash_name, 14).unwrap_or_default();
    enrich_holding_row(h, snap.as_ref(), Some(&cs), Utc::now()).0
}

async fn get_holdings() -> Json<Value> {
    let raw = db::list_holdings().unwrap_or_default();
    let snaps: HashMap<String, db::ItemSnapshotRow> = db::fetch_all_items_with_snapshots()
        .unwrap_or_default()
        .into_iter()
        .map(|r| (r.market_hash_name.clone(), r))
        .collect();
    let candles_map = db::fetch_candles_grouped(14).unwrap_or_default();
    let now = Utc::now();
    let mut enriched = Vec::with_capacity(raw.len());
    let mut active_count = 0usize;
    let mut active_cost = 0.0;
    let mut est_steam_net = 0.0;
    let mut unlocked_count = 0usize;
    let mut unlocking_soon = 0usize;
    let mut sold_count = 0usize;
    let mut sold_cost = 0.0;
    let mut sold_net = 0.0;

    for h in &raw {
        let cs = candles_map.get(&h.market_hash_name).map(|v| v.as_slice());
        let (obj, total_cost, est_tot_net, is_un, rem_h) =
            enrich_holding_row(h, snaps.get(&h.market_hash_name), cs, now);
        if h.status == "holding" {
            active_count += 1;
            active_cost += total_cost;
            est_steam_net += est_tot_net.unwrap_or(0.0);
            if is_un { unlocked_count += 1; } else if rem_h <= 24.0 { unlocking_soon += 1; }
        } else if h.status == "sold" {
            sold_count += 1;
            sold_cost += total_cost;
            sold_net += h.sold_net_proceeds.unwrap_or(0.0);
        }
        enriched.push(obj);
    }
    Json(json!({
        "holdings": enriched,
        "summary": {
            "active_count": active_count,
            "active_cost": round2(active_cost),
            "est_steam_net": round2(est_steam_net),
            "active_avg_ratio": if est_steam_net > 0.0 { Some(round4(active_cost / est_steam_net)) } else { None },
            "unlocked_count": unlocked_count,
            "unlocking_soon_count": unlocking_soon,
            "sold_count": sold_count,
            "sold_cost": round2(sold_cost),
            "sold_net": round2(sold_net),
            "sold_avg_ratio": if sold_net > 0.0 { Some(round4(sold_cost / sold_net)) } else { None },
        }
    }))
}

#[derive(Deserialize)]
struct HoldingCreate {
    market_hash_name: String,
    name_cn: Option<String>,
    buy_platform: String,
    buy_price: f64,
    quantity: Option<i64>,
    bought_at: Option<String>,
    trade_lock_days: Option<i64>,
    note: Option<String>,
}

async fn add_holding(Json(p): Json<HoldingCreate>) -> Response {
    if p.market_hash_name.trim().is_empty() || p.buy_price <= 0.0 {
        return (StatusCode::UNPROCESSABLE_ENTITY, Json(json!({"detail": "无效的持仓参数"}))).into_response();
    }
    let name_cn = p.name_cn.as_deref().map(|s| s.trim()).filter(|s| !s.is_empty())
        .map(|s| s.to_string())
        .or_else(|| db::fetch_item_detail(&p.market_hash_name).ok().flatten().map(|d| d.name_cn))
        .unwrap_or_else(|| p.market_hash_name.clone());
    let bought_at = p.bought_at.unwrap_or_else(utc_now_iso);
    match db::create_holding(&p.market_hash_name, &name_cn, &p.buy_platform, round2(p.buy_price), p.quantity.unwrap_or(1).max(1), &bought_at, p.trade_lock_days.unwrap_or(7).clamp(0, 30), p.note.as_deref().unwrap_or("")) {
        Ok(h) => Json(json!({"holding": enrich_single_holding(&h)})).into_response(),
        Err(e) => (StatusCode::INTERNAL_SERVER_ERROR, Json(json!({"detail": e.to_string()}))).into_response(),
    }
}

#[derive(Deserialize)]
struct HoldingPatch {
    buy_platform: Option<String>,
    buy_price: Option<f64>,
    quantity: Option<i64>,
    bought_at: Option<String>,
    trade_lock_days: Option<i64>,
    note: Option<String>,
}

async fn patch_holding(Path(id): Path<i64>, Json(p): Json<HoldingPatch>) -> Response {
    if p.buy_price.map(|v| v <= 0.0).unwrap_or(false) {
        return (StatusCode::UNPROCESSABLE_ENTITY, Json(json!({"detail": "买入价必须大于 0"}))).into_response();
    }
    let bp = p.buy_price.map(round2);
    let qty = p.quantity.map(|q| q.max(1));
    let ld = p.trade_lock_days.map(|d| d.clamp(0, 30));
    match db::update_holding(id, p.buy_platform.as_deref(), bp, qty, p.bought_at.as_deref(), ld, None, None, None, None, p.note.as_deref()) {
        Ok(Some(h)) => Json(json!({"holding": enrich_single_holding(&h)})).into_response(),
        Ok(None) => (StatusCode::NOT_FOUND, Json(json!({"detail": "未找到持仓记录"}))).into_response(),
        Err(e) => (StatusCode::INTERNAL_SERVER_ERROR, Json(json!({"detail": e.to_string()}))).into_response(),
    }
}

async fn delete_holding(Path(id): Path<i64>) -> Response {
    if db::delete_holding(id).unwrap_or(false) {
        Json(json!({"ok": true})).into_response()
    } else {
        (StatusCode::NOT_FOUND, Json(json!({"detail": "未找到持仓记录"}))).into_response()
    }
}

#[derive(Deserialize)]
struct HoldingSell {
    sold_steam_price: f64,
    sold_net_proceeds: Option<f64>,
    sold_at: Option<String>,
    note: Option<String>,
}

async fn sell_holding(Path(id): Path<i64>, Json(p): Json<HoldingSell>) -> Response {
    if p.sold_steam_price <= 0.0 {
        return (StatusCode::UNPROCESSABLE_ENTITY, Json(json!({"detail": "卖出价必须大于 0"}))).into_response();
    }
    let Ok(Some(h)) = db::get_holding(id) else {
        return (StatusCode::NOT_FOUND, Json(json!({"detail": "未找到持仓记录"}))).into_response();
    };
    let sold_price = round2(p.sold_steam_price);
    let net = round2(p.sold_net_proceeds.unwrap_or_else(|| {
        calc_steam_net_proceeds(sold_price).net_proceeds * h.quantity.max(1) as f64
    }));
    let sold_at = p.sold_at.unwrap_or_else(utc_now_iso);
    match db::update_holding(id, None, None, None, None, None, Some("sold"), Some(sold_price), Some(net), Some(&sold_at), p.note.as_deref()) {
        Ok(Some(u)) => Json(json!({"holding": enrich_single_holding(&u)})).into_response(),
        _ => (StatusCode::INTERNAL_SERVER_ERROR, Json(json!({"detail": "更新失败"}))).into_response(),
    }
}

async fn get_cases() -> Json<Value> {
    Json(backtest::build_test_cases_view())
}

#[derive(Deserialize)]
struct TestCaseCreate {
    market_hash_name: String,
    buy_platform: Option<String>,
    buy_price: Option<f64>,
    quantity: Option<i64>,
    hold_days: Option<i64>,
    goal: Option<String>,
    max_ratio: Option<f64>,
    note: Option<String>,
}

async fn add_case(Json(p): Json<TestCaseCreate>) -> Response {
    match backtest::create_single_test_case(
        &p.market_hash_name,
        p.buy_platform.as_deref(),
        p.buy_price,
        p.quantity.unwrap_or(1),
        p.hold_days.unwrap_or(7),
        p.goal.as_deref().unwrap_or("safe"),
        p.max_ratio.unwrap_or(0.78),
        p.note.as_deref().unwrap_or(""),
    ) {
        Ok(c) => Json(json!({"ok": true, "case": c})).into_response(),
        Err(e) => (StatusCode::BAD_REQUEST, Json(json!({"detail": e}))).into_response(),
    }
}

#[derive(Deserialize)]
struct CaptureTopReq {
    top_n: Option<usize>,
    budget: Option<f64>,
    goal: Option<String>,
    platform: Option<String>,
    hold_days: Option<i64>,
    max_ratio: Option<f64>,
    note: Option<String>,
}

async fn capture_top(Json(p): Json<CaptureTopReq>) -> Json<Value> {
    let cases = backtest::capture_top_recommendations_as_cases(
        p.top_n.unwrap_or(3),
        p.budget.unwrap_or(500.0),
        p.goal.as_deref().unwrap_or("safe"),
        p.platform.as_deref().unwrap_or("best"),
        p.hold_days.unwrap_or(7),
        p.max_ratio.unwrap_or(0.75),
        p.note.as_deref().unwrap_or(""),
    );
    Json(json!({"ok": true, "captured_count": cases.len(), "cases": cases}))
}

async fn settle_due() -> Json<Value> {
    let settled = backtest::settle_due_test_cases(true).await;
    Json(json!({"ok": true, "settled_count": settled.len(), "cases": settled}))
}

#[derive(Deserialize, Default)]
struct SettleReq {
    actual_steam_price: Option<f64>,
    verify_live_steam: Option<bool>,
}

async fn settle_one(Path(id): Path<i64>, body: Option<Json<SettleReq>>) -> Response {
    let req = body.map(|b| b.0).unwrap_or_default();
    match backtest::settle_test_case(id, req.actual_steam_price, req.verify_live_steam.unwrap_or(true)).await {
        Ok(Some(u)) => Json(json!({"ok": true, "case": u})).into_response(),
        Ok(None) => (StatusCode::NOT_FOUND, Json(json!({"detail": "未找到测试案例"}))).into_response(),
        Err(e) => (StatusCode::BAD_REQUEST, Json(json!({"detail": e}))).into_response(),
    }
}

async fn remove_case(Path(id): Path<i64>) -> Response {
    if db::delete_test_case(id).unwrap_or(false) {
        Json(json!({"ok": true})).into_response()
    } else {
        (StatusCode::NOT_FOUND, Json(json!({"detail": "未找到测试案例"}))).into_response()
    }
}

#[derive(Deserialize, Default)]
struct HistBtReq {
    hold_days: Option<i64>,
    goal: Option<String>,
    max_success_ratio: Option<f64>,
    max_drift: Option<f64>,
    max_price_drop_pct: Option<f64>,
    cohort_filter: Option<String>,
    sample_limit: Option<usize>,
}

async fn historical_backtest(State(st): State<AppState>, body: Option<Json<HistBtReq>>) -> Json<Value> {
    let req = body.map(|b| b.0).unwrap_or_default();
    let enriching = st.sched.is_history_enriching.load(Ordering::Relaxed);
    let res = tokio::task::spawn_blocking(move || {
        backtest::run_historical_backtest(
            req.hold_days.unwrap_or(7).clamp(1, 21),
            req.goal.as_deref().unwrap_or("safe"),
            req.max_success_ratio.unwrap_or(0.75).clamp(0.50, 1.0),
            req.max_drift.unwrap_or(0.03).clamp(0.0, 0.3),
            req.max_price_drop_pct.unwrap_or(5.0).clamp(0.0, 50.0),
            req.cohort_filter.as_deref().unwrap_or("recommended"),
            req.sample_limit.unwrap_or(100),
            enriching,
        )
    })
    .await
    .unwrap_or_else(|_| json!({"error": "回测任务异常"}));
    trim_working_set();
    Json(res)
}

#[derive(Deserialize, Default)]
struct EnrichReq { limit: Option<usize> }

async fn enrich_history(body: Option<Json<EnrichReq>>) -> Json<Value> {
    let lim = body.and_then(|b| b.0.limit).unwrap_or(20).clamp(1, 50);
    let res = backtest::enrich_history_for_backtest(lim).await;
    trim_working_set();
    Json(res)
}

async fn get_settings(State(st): State<AppState>) -> Json<Value> {
    Json(json!({"settings": public_settings_view(&st.sched)}))
}

#[derive(Deserialize, Default)]
struct SettingsPatch {
    provider_mode: Option<String>,
    csqaq_token: Option<String>,
    steamdt_api_key: Option<String>,
    poll_interval_minutes: Option<i64>,
    webhook_url: Option<String>,
    steam_verify_enabled: Option<bool>,
    auto_start: Option<bool>,
    minimize_to_tray: Option<bool>,
    catalog_target_items: Option<i64>,
    sync_batch_size: Option<i64>,
    reset_sync_cursor: Option<bool>,
    history_auto_enrich: Option<bool>,
    history_target_items: Option<i64>,
}

async fn put_settings(State(st): State<AppState>, Json(p): Json<SettingsPatch>) -> Json<Value> {
    let mut updates: Vec<(String, String)> = Vec::new();
    let mut check_af = false;
    if let Some(m) = p.provider_mode {
        if matches!(m.as_str(), "demo" | "csqaq" | "steamdt" | "hybrid") {
            updates.push(("provider_mode".to_string(), m));
            check_af = true;
        }
    }
    if let Some(tok) = p.csqaq_token {
        if !tok.contains("***") && tok != MASKED_PLACEHOLDER {
            updates.push(("csqaq_token".to_string(), tok.trim().to_string()));
            check_af = true;
        }
    }
    if let Some(key) = p.steamdt_api_key {
        if !key.contains("***") && key != MASKED_PLACEHOLDER {
            updates.push(("steamdt_api_key".to_string(), key.trim().to_string()));
            check_af = true;
        }
    }
    if let Some(pm) = p.poll_interval_minutes {
        let clamped = pm.clamp(1, 1440);
        updates.push(("poll_interval_minutes".to_string(), clamped.to_string()));
        st.sched.reschedule(clamped as u64);
    }
    if let Some(wh) = p.webhook_url { updates.push(("webhook_url".to_string(), wh.trim().to_string())); }
    if let Some(sv) = p.steam_verify_enabled { updates.push(("steam_verify_enabled".to_string(), if sv { "true" } else { "false" }.to_string())); }
    if let Some(mt) = p.minimize_to_tray { updates.push(("minimize_to_tray".to_string(), if mt { "true" } else { "false" }.to_string())); }
    if let Some(as_flag) = p.auto_start {
        let (_ok, enabled, _msg) = autostart::set_autostart(as_flag);
        updates.push(("auto_start".to_string(), if enabled { "true" } else { "false" }.to_string()));
    }
    let raw_now = db::get_all_settings();
    let new_target = p.catalog_target_items.map(|v| v.clamp(100, 5000)).unwrap_or_else(|| raw_now.get("catalog_target_items").and_then(|s| s.parse().ok()).unwrap_or(2000));
    let new_batch = p.sync_batch_size.map(|v| v.clamp(100, 500)).unwrap_or_else(|| raw_now.get("sync_batch_size").and_then(|s| s.parse().ok()).unwrap_or(500));
    if p.catalog_target_items.is_some() { updates.push(("catalog_target_items".to_string(), new_target.to_string())); check_af = true; }
    if p.sync_batch_size.is_some() { updates.push(("sync_batch_size".to_string(), new_batch.to_string())); check_af = true; }
    let new_total_pages = ((new_target + new_batch - 1) / new_batch).max(1);
    if p.catalog_target_items.is_some() || p.sync_batch_size.is_some() {
        updates.push(("total_sync_pages".to_string(), new_total_pages.to_string()));
    }
    let cur_cursor = raw_now.get("csqaq_page_cursor").and_then(|s| s.parse::<i64>().ok()).unwrap_or(1);
    if p.reset_sync_cursor.unwrap_or(false) || cur_cursor > new_total_pages {
        updates.push(("csqaq_page_cursor".to_string(), "1".to_string()));
        check_af = true;
    }
    if let Some(ha) = p.history_auto_enrich { updates.push(("history_auto_enrich".to_string(), if ha { "true" } else { "false" }.to_string())); }
    if let Some(ht) = p.history_target_items { updates.push(("history_target_items".to_string(), ht.clamp(50, 1000).to_string())); }

    if !updates.is_empty() {
        let refs: Vec<(&str, &str)> = updates.iter().map(|(k, v)| (k.as_str(), v.as_str())).collect();
        let _ = db::update_settings(&refs);
    }
    if check_af {
        st.sched.trigger_autofill_if_needed();
    }
    Json(json!({"ok": true, "settings": public_settings_view(&st.sched)}))
}

#[derive(Deserialize)]
struct TestProviderReq { provider: String, token: Option<String> }

async fn test_provider(Json(p): Json<TestProviderReq>) -> Response {
    let res = match p.provider.as_str() {
        "demo" => json!({"ok": true, "provider": "demo", "message": "Demo 演示数据正常"}),
        "csqaq" => {
            let mut tok = p.token.unwrap_or_default().trim().to_string();
            if tok.is_empty() || tok.contains("***") || tok == MASKED_PLACEHOLDER {
                tok = db::get_setting("csqaq_token", "");
            }
            CSQAQClient::new(&tok).test_connection().await
        }
        "steamdt" => {
            let mut tok = p.token.unwrap_or_default().trim().to_string();
            if tok.is_empty() || tok.contains("***") || tok == MASKED_PLACEHOLDER {
                tok = db::get_setting("steamdt_api_key", "");
            }
            SteamDTClient::new(&tok).test_connection().await
        }
        _ => return (StatusCode::UNPROCESSABLE_ENTITY, Json(json!({"detail": "未知数据源"}))).into_response(),
    };
    Json(res).into_response()
}

async fn bind_csqaq_ip(State(st): State<AppState>) -> Json<Value> {
    let tok = db::get_setting("csqaq_token", "");
    if tok.trim().is_empty() {
        return Json(json!({"ok": false, "message": "请先保存 CSQAQ ApiToken", "settings": public_settings_view(&st.sched)}));
    }
    let mut res = CSQAQClient::new(&tok).bind_local_ip().await;
    if let Some(m) = res.as_object_mut() {
        m.insert("settings".to_string(), public_settings_view(&st.sched));
    }
    Json(res)
}

async fn trigger_sync(State(st): State<AppState>) -> Json<Value> {
    let mode = db::get_setting("provider_mode", "demo");
    let mut res = st.sched.run_sync_now(mode == "demo", 6, false).await;
    if let Some(m) = res.as_object_mut() {
        m.insert("settings".to_string(), public_settings_view(&st.sched));
    }
    Json(res)
}
