use crate::backtest::{enrich_history_for_backtest, settle_due_test_cases};
use crate::config::{trim_working_set, utc_now_iso};
use crate::db;
use crate::notifier::evaluate_alerts;
use crate::providers::sync_market_data;
use serde_json::{json, Value};
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::Arc;
use tokio::sync::{Mutex, Notify};
use tokio::time::{sleep, Duration};

pub const AUTOFILL_INTERVAL_SEC: u64 = 12;
pub const AUTOFILL_MAX_BATCHES_PER_RUN: usize = 15;
pub const HISTORY_ENRICH_INTERVAL_SEC: u64 = 180;
pub const HISTORY_ENRICH_FIRST_DELAY_SEC: u64 = 60;
pub const HISTORY_ENRICH_BATCH_SIZE: usize = 3;

pub struct AppScheduler {
    pub sync_lock: Mutex<()>,
    pub is_autofilling: AtomicBool,
    pub is_syncing: AtomicBool,
    pub is_history_enriching: AtomicBool,
    pub poll_minutes: AtomicU64,
    pub poll_notify: Notify,
    pub autofill_notify: Notify,
    pub force_quit: AtomicBool,
    pub quit_notify: Notify,
    #[allow(dead_code)]
    pub show_ui_notify: Notify,
}

impl AppScheduler {
    pub fn new() -> Arc<Self> {
        let pm = db::get_setting("poll_interval_minutes", "15")
            .parse::<u64>()
            .unwrap_or(15)
            .max(1);
        Arc::new(Self {
            sync_lock: Mutex::new(()),
            is_autofilling: AtomicBool::new(false),
            is_syncing: AtomicBool::new(false),
            is_history_enriching: AtomicBool::new(false),
            poll_minutes: AtomicU64::new(pm),
            poll_notify: Notify::new(),
            autofill_notify: Notify::new(),
            force_quit: AtomicBool::new(false),
            quit_notify: Notify::new(),
            show_ui_notify: Notify::new(),
        })
    }

    pub fn runtime_status(&self) -> Value {
        json!({
            "is_autofilling": self.is_autofilling.load(Ordering::Relaxed),
            "is_syncing": self.is_syncing.load(Ordering::Relaxed),
            "is_history_enriching": self.is_history_enriching.load(Ordering::Relaxed),
        })
    }

    pub fn reschedule(&self, minutes: u64) {
        self.poll_minutes.store(minutes.max(1), Ordering::Relaxed);
        self.poll_notify.notify_one();
    }

    pub fn trigger_autofill_if_needed(&self) {
        if needs_autofill() {
            self.autofill_notify.notify_one();
        }
    }

    pub async fn run_sync_now(&self, jitter: bool, enrich_limit: usize, allow_extend: bool) -> Value {
        let _guard = self.sync_lock.lock().await;
        self.is_syncing.store(true, Ordering::Relaxed);
        let mut res = sync_market_data(jitter, enrich_limit, allow_extend).await;
        let events = evaluate_alerts(false).await;
        let settled = settle_due_test_cases(false).await;
        if let Some(m) = res.as_object_mut() {
            m.insert("triggered_alerts".to_string(), json!(events.len()));
            m.insert("settled_test_cases".to_string(), json!(settled.len()));
        }
        self.is_syncing.store(false, Ordering::Relaxed);
        trim_working_set();
        res
    }

    pub fn start_background_tasks(self: &Arc<Self>) {
        // 1. Periodic sync loop
        let s1 = Arc::clone(self);
        tokio::spawn(async move {
            loop {
                let mins = s1.poll_minutes.load(Ordering::Relaxed).max(1);
                tokio::select! {
                    _ = sleep(Duration::from_secs(mins * 60)) => {
                        let mode = db::get_setting("provider_mode", "demo");
                        let _ = s1.run_sync_now(mode == "demo", 6, false).await;
                    }
                    _ = s1.poll_notify.notified() => {}
                }
            }
        });

        // 2. Autofill loop
        let s2 = Arc::clone(self);
        tokio::spawn(async move {
            let mut first = true;
            loop {
                if !first {
                    s2.autofill_notify.notified().await;
                }
                first = false;
                if !needs_autofill() {
                    continue;
                }
                s2.is_autofilling.store(true, Ordering::Relaxed);
                let mut batches = 0usize;
                let mut fails = 0usize;
                while needs_autofill() && batches < AUTOFILL_MAX_BATCHES_PER_RUN {
                    let before = db::count_items();
                    let res = s2.run_sync_now(false, 2, true).await;
                    batches += 1;
                    let after = db::count_items();
                    let ok = res.get("ok").and_then(|v| v.as_bool()).unwrap_or(false);
                    let synced = res.get("synced_count").and_then(|v| v.as_i64()).unwrap_or(0);
                    let steamdt_cap = res.get("mode").and_then(|v| v.as_str()) == Some("steamdt") && after <= before;
                    if !ok || (synced == 0 && after <= before) || steamdt_cap {
                        fails += 1;
                        if fails >= 2 || steamdt_cap {
                            break;
                        }
                    } else {
                        fails = 0;
                    }
                    if !needs_autofill() {
                        break;
                    }
                    sleep(Duration::from_secs(AUTOFILL_INTERVAL_SEC)).await;
                }
                s2.is_autofilling.store(false, Ordering::Relaxed);
                trim_working_set();
            }
        });

        // 3. Slow idle 90-day history enrichment loop
        let s3 = Arc::clone(self);
        tokio::spawn(async move {
            sleep(Duration::from_secs(HISTORY_ENRICH_FIRST_DELAY_SEC)).await;
            loop {
                if needs_history_enrich() {
                    if let Ok(_g) = s3.sync_lock.try_lock() {
                        s3.is_history_enriching.store(true, Ordering::Relaxed);
                        let res = enrich_history_for_backtest(HISTORY_ENRICH_BATCH_SIZE).await;
                        let ec = res.get("enriched_count").and_then(|v| v.as_u64()).unwrap_or(0);
                        let ac = res.get("attempted_count").and_then(|v| v.as_u64()).unwrap_or(0);
                        if res.get("ok").and_then(|v| v.as_bool()).unwrap_or(false) && (ec > 0 || ac > 0) {
                            let msg = res.get("message").and_then(|v| v.as_str()).unwrap_or("");
                            let _ = db::update_settings(&[
                                ("last_history_enrich_at", &utc_now_iso()),
                                ("last_history_enrich_msg", msg),
                            ]);
                        }
                        s3.is_history_enriching.store(false, Ordering::Relaxed);
                        trim_working_set();
                    }
                }
                sleep(Duration::from_secs(HISTORY_ENRICH_INTERVAL_SEC)).await;
            }
        });
    }
}

pub fn needs_autofill() -> bool {
    let st = db::get_all_settings();
    let mode = st.get("provider_mode").map(|s| s.as_str()).unwrap_or("demo");
    if mode == "demo" {
        return false;
    }
    let has_c = !st.get("csqaq_token").map(|s| s.trim()).unwrap_or("").is_empty();
    let has_s = !st.get("steamdt_api_key").map(|s| s.trim()).unwrap_or("").is_empty();
    if (mode == "csqaq" && !has_c) || (mode == "steamdt" && !has_s) || (mode == "hybrid" && !has_c && !has_s) {
        return false;
    }
    let target = st
        .get("catalog_target_items")
        .and_then(|s| s.parse::<i64>().ok())
        .unwrap_or(2000)
        .clamp(100, 5000);
    db::count_items() < target
}

pub fn needs_history_enrich() -> bool {
    let st = db::get_all_settings();
    if st.get("provider_mode").map(|s| s.as_str()).unwrap_or("demo") == "demo" {
        return false;
    }
    if st.get("history_auto_enrich").map(|s| s.as_str()).unwrap_or("true") != "true" {
        return false;
    }
    if st.get("csqaq_token").map(|s| s.trim()).unwrap_or("").is_empty()
        && st.get("steamdt_api_key").map(|s| s.trim()).unwrap_or("").is_empty()
    {
        return false;
    }
    if needs_autofill() {
        return false;
    }
    let target = st
        .get("history_target_items")
        .and_then(|s| s.parse::<i64>().ok())
        .unwrap_or(300)
        .clamp(50, 1000);
    let has_sdt = !st.get("steamdt_api_key").map(|s| s.trim()).unwrap_or("").is_empty();
    db::count_deep_history_items(30) < target
        || (has_sdt && db::count_items_with_avg7d() < target.min(db::count_items()))
}
