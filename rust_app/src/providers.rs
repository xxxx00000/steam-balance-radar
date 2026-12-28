use crate::catalog::{generate_demo_quotes, load_curated_catalog, HistoryPoint, MarketItemQuote};
use crate::config::{round2, utc_now_iso};
use crate::db::{self, CandleRow, ItemSnapshotRow, ItemUpsert, SnapshotUpsert};
use crate::steam_fee::calc_knife_ratio;
use chrono::{DateTime, NaiveDate, Utc};
use regex::Regex;
use reqwest::Client;
use serde_json::{json, Value};
use std::collections::{BTreeSet, HashMap};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::OnceLock;
use std::time::{Duration, SystemTime, UNIX_EPOCH};

static LAST_STEAMDT_BATCH_MS: AtomicU64 = AtomicU64::new(0);
static LAST_CSQAQ_IP_BIND_MS: AtomicU64 = AtomicU64::new(0);
const STEAMDT_COOLDOWN_MS: u64 = 65_000;
const CSQAQ_IP_BIND_COOLDOWN_MS: u64 = 300_000;

fn http_client(timeout_sec: u64) -> Client {
    Client::builder()
        .timeout(Duration::from_secs(timeout_sec))
        .user_agent("SteamBalanceRadar/3.0")
        .build()
        .unwrap_or_else(|_| Client::new())
}

fn now_ms() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_millis() as u64)
        .unwrap_or(0)
}

fn to_f64_pos(v: Option<&Value>) -> Option<f64> {
    let v = v?;
    let n = if let Some(f) = v.as_f64() {
        f
    } else if let Some(s) = v.as_str() {
        s.trim().parse::<f64>().ok()?
    } else {
        return None;
    };
    if n.is_finite() && n > 0.0 {
        Some(round2(n))
    } else {
        None
    }
}

fn to_f64_signed(v: Option<&Value>) -> Option<f64> {
    let v = v?;
    let n = if let Some(f) = v.as_f64() {
        f
    } else if let Some(s) = v.as_str() {
        s.trim().parse::<f64>().ok()?
    } else {
        return None;
    };
    if n.is_finite() {
        Some(round2(n))
    } else {
        None
    }
}

fn to_i64_nn(v: Option<&Value>) -> Option<i64> {
    let v = v?;
    let n = if let Some(i) = v.as_i64() {
        i
    } else if let Some(f) = v.as_f64() {
        f as i64
    } else if let Some(s) = v.as_str() {
        s.trim().parse::<f64>().ok()? as i64
    } else {
        return None;
    };
    if n >= 0 {
        Some(n)
    } else {
        None
    }
}

fn to_str_opt(v: Option<&Value>) -> Option<String> {
    let v = v?;
    let s = if let Some(st) = v.as_str() {
        st.trim().to_string()
    } else if let Some(i) = v.as_i64() {
        i.to_string()
    } else {
        return None;
    };
    if s.is_empty() {
        None
    } else {
        Some(s)
    }
}

fn infer_category(hash_name: &str, name_cn: &str) -> String {
    let lower = hash_name.to_lowercase();
    if lower.contains("case") || name_cn.contains("武器箱") {
        "武器箱".to_string()
    } else if lower.contains("music kit") || name_cn.contains("音乐盒") {
        "音乐盒".to_string()
    } else if hash_name.starts_with('★') && (lower.contains("gloves") || lower.contains("wraps") || name_cn.contains("手套")) {
        "手套".to_string()
    } else if hash_name.starts_with('★') {
        "匕首".to_string()
    } else if lower.contains("ak-47") || lower.contains("m4a") || lower.contains("famas") || lower.contains("galil") || lower.contains("aug") || lower.contains("sg 553") {
        "步枪".to_string()
    } else if lower.contains("awp") || lower.contains("ssg 08") || lower.contains("scar-20") || lower.contains("g3sg1") {
        "狙击枪".to_string()
    } else if lower.contains("usp-s") || lower.contains("glock") || lower.contains("desert eagle") || lower.contains("p250") || lower.contains("five-seven") || lower.contains("tec-9") || lower.contains("cz75") || lower.contains("p2000") || lower.contains("r8") || lower.contains("dual berettas") {
        "手枪".to_string()
    } else {
        "其他饰品".to_string()
    }
}

pub fn parse_rmb_price(text: Option<&str>) -> Option<f64> {
    static RE: OnceLock<Regex> = OnceLock::new();
    let t = text?;
    let cleaned = RE.get_or_init(|| Regex::new(r"[^\d.,]").unwrap()).replace_all(t, "").replace(',', "");
    let v = cleaned.parse::<f64>().ok()?;
    if v > 0.0 && v.is_finite() {
        Some(round2(v))
    } else {
        None
    }
}

pub fn parse_volume(text: Option<&str>) -> Option<i64> {
    static RE: OnceLock<Regex> = OnceLock::new();
    let t = text?;
    let digits = RE.get_or_init(|| Regex::new(r"[^\d]").unwrap()).replace_all(t, "");
    digits.parse::<i64>().ok()
}

pub async fn fetch_price_overview(market_hash_name: &str) -> Value {
    let url = "https://steamcommunity.com/market/priceoverview/";
    let client = http_client(4);
    let resp = client
        .get(url)
        .query(&[
            ("appid", "730"),
            ("currency", "23"),
            ("market_hash_name", market_hash_name),
        ])
        .header("Accept-Language", "zh-CN,zh;q=0.9,en;q=0.8")
        .send()
        .await;
    let resp = match resp {
        Ok(r) => r,
        Err(e) => return json!({"ok": false, "error": format!("请求 Steam 市场失败: {e}")}),
    };
    if resp.status().as_u16() == 429 {
        return json!({"ok": false, "error": "Steam 公开接口触发频率限制 (HTTP 429)，请稍后再试"});
    }
    if !resp.status().is_success() {
        return json!({"ok": false, "error": format!("Steam 市场返回 HTTP {}", resp.status())});
    }
    let data: Value = match resp.json().await {
        Ok(v) => v,
        Err(e) => return json!({"ok": false, "error": format!("解析 Steam 响应失败: {e}")}),
    };
    if data.get("success").and_then(|v| v.as_bool()) != Some(true) {
        return json!({"ok": false, "error": "Steam 市场暂无该饰品的实时报价"});
    }
    let lowest = parse_rmb_price(data.get("lowest_price").and_then(|v| v.as_str()));
    let median = parse_rmb_price(data.get("median_price").and_then(|v| v.as_str()));
    let vol = parse_volume(data.get("volume").and_then(|v| v.as_str()));
    json!({
        "ok": true,
        "lowest_price": lowest,
        "median_price": median,
        "volume": vol,
        "raw": {
            "lowest_price": data.get("lowest_price"),
            "median_price": data.get("median_price"),
            "volume": data.get("volume"),
        }
    })
}

pub struct CSQAQClient {
    token: String,
    client: Client,
}

impl CSQAQClient {
    pub fn new(token: &str) -> Self {
        Self {
            token: token.trim().to_string(),
            client: http_client(18),
        }
    }

    pub async fn bind_local_ip(&self) -> Value {
        if self.token.is_empty() {
            return json!({"ok": false, "message": "未配置 CSQAQ ApiToken"});
        }
        LAST_CSQAQ_IP_BIND_MS.store(now_ms(), Ordering::Relaxed);
        let resp = self
            .client
            .post("https://api.csqaq.com/api/v1/sys/bind_local_ip")
            .header("ApiToken", &self.token)
            .json(&json!({}))
            .send()
            .await;
        let stamp = Utc::now().format("%Y-%m-%d %H:%M").to_string();
        match resp {
            Ok(r) => {
                let status = r.status().as_u16();
                let v = r.json::<Value>().await.unwrap_or_else(|_| json!({}));
                let code = v.get("code").and_then(|c| c.as_i64()).unwrap_or(status as i64);
                let ok = status == 200 && (code == 200 || code == 0);
                let msg = if ok {
                    format!("已自动绑定当前宽带IP ({stamp})")
                } else {
                    let m = v.get("msg").and_then(|x| x.as_str()).unwrap_or("请检查 Token");
                    format!("IP白名单绑定失败 (HTTP {status}): {m}")
                };
                let _ = db::update_settings(&[("csqaq_ip_status", &msg)]);
                json!({"ok": ok, "message": msg})
            }
            Err(e) => {
                let msg = format!("IP白名单绑定异常: {e}");
                json!({"ok": false, "message": msg})
            }
        }
    }

    async fn maybe_rebind_ip(&self, status: u16, body: &Value) -> bool {
        let code = body.get("code").and_then(|c| c.as_i64()).unwrap_or(0);
        let msg = body.get("msg").and_then(|m| m.as_str()).unwrap_or("");
        let is_ip_err = (status == 401 || code == 401)
            && (status == 401 || msg.contains("IP") || msg.contains("ip") || msg.contains("绑定") || msg.contains("白名单"));
        if !is_ip_err {
            return false;
        }
        let last = LAST_CSQAQ_IP_BIND_MS.load(Ordering::Relaxed);
        let cur = now_ms();
        if last > 0 && cur.saturating_sub(last) < CSQAQ_IP_BIND_COOLDOWN_MS {
            return false;
        }
        let res = self.bind_local_ip().await;
        if res.get("ok").and_then(|v| v.as_bool()) == Some(true) {
            tokio::time::sleep(Duration::from_millis(1400)).await;
            return true;
        }
        false
    }

    pub async fn fetch_macro_current_data(&self) -> Option<Value> {
        if self.token.is_empty() {
            return None;
        }
        for attempt in 0..2 {
            let resp = self
                .client
                .get("https://api.csqaq.com/api/v1/current_data")
                .header("ApiToken", &self.token)
                .send()
                .await
                .ok()?;
            let status = resp.status().as_u16();
            let v: Value = resp.json().await.ok()?;
            if attempt == 0 && self.maybe_rebind_ip(status, &v).await {
                continue;
            }
            let d = v.get("data")?;
            let sub = d.get("sub_index_data").and_then(|x| x.as_array());
            let main_idx = sub.and_then(|arr| {
                arr.iter().find(|x| {
                    x.get("name_key").and_then(|s| s.as_str()) == Some("init")
                        || x.get("name").and_then(|s| s.as_str()) == Some("饰品指数")
                })
            });
            let rate = d.get("rate_data");
            let pos7 = rate.and_then(|r| r.get("count_positive_7")).and_then(|x| x.as_i64()).unwrap_or(0);
            let neg7 = rate.and_then(|r| r.get("count_negative_7")).and_then(|x| x.as_i64()).unwrap_or(0);
            let greedy_score = d
                .get("greedy")
                .and_then(|g| g.as_array())
                .and_then(|arr| arr.last())
                .and_then(|last| last.as_array())
                .and_then(|pair| pair.get(1))
                .and_then(|x| x.as_f64());
            let greedy_label = d
                .get("greedy_status")
                .and_then(|g| g.get("label"))
                .and_then(|x| x.as_str())
                .unwrap_or("");
            let breadth = if pos7 + neg7 > 0 {
                Some(round2(pos7 as f64 / (pos7 + neg7) as f64 * 100.0))
            } else {
                None
            };
            return Some(json!({
                "csqaq_index": main_idx.and_then(|x| x.get("market_index")).and_then(|x| x.as_f64()),
                "csqaq_chg_1d_pct": main_idx.and_then(|x| x.get("chg_rate")).and_then(|x| x.as_f64()),
                "pos_7d_count": pos7,
                "neg_7d_count": neg7,
                "breadth_7d_pct": breadth,
                "greedy_score": greedy_score,
                "greedy_label": greedy_label,
            }));
        }
        None
    }

    pub async fn test_connection(&self) -> Value {
        if self.token.is_empty() {
            return json!({"ok": false, "provider": "csqaq", "message": "请先填写 CSQAQ ApiToken"});
        }
        for attempt in 0..2 {
            let resp = self
                .client
                .post("https://api.csqaq.com/api/v1/info/get_good_id")
                .header("ApiToken", &self.token)
                .json(&json!({"page_index": 1, "page_size": 1, "search": "Redline"}))
                .send()
                .await;
            match resp {
                Ok(r) => {
                    let status = r.status().as_u16();
                    let v = r.json::<Value>().await.unwrap_or_else(|_| json!({}));
                    if attempt == 0 && self.maybe_rebind_ip(status, &v).await {
                        continue;
                    }
                    if status == 200 && v.get("code").and_then(|c| c.as_i64()) == Some(200) {
                        return json!({"ok": true, "provider": "csqaq", "message": "CSQAQ 连接成功，ApiToken 验证通过"});
                    }
                    let msg = v.get("msg").and_then(|m| m.as_str()).unwrap_or("CSQAQ 返回异常");
                    return json!({"ok": false, "provider": "csqaq", "message": msg});
                }
                Err(e) => return json!({"ok": false, "provider": "csqaq", "message": e.to_string()}),
            }
        }
        json!({"ok": false, "provider": "csqaq", "message": "CSQAQ 连接异常"})
    }

    pub async fn resolve_good_id(&self, hash_name: &str, name_cn: &str) -> Option<i64> {
        for q in [hash_name, name_cn] {
            if q.trim().is_empty() {
                continue;
            }
            let Ok(resp) = self
                .client
                .post("https://api.csqaq.com/api/v1/info/get_good_id")
                .header("ApiToken", &self.token)
                .json(&json!({"page_index": 1, "page_size": 10, "search": q}))
                .send()
                .await
            else {
                continue;
            };
            let Ok(v) = resp.json::<Value>().await else {
                continue;
            };
            if let Some(data_map) = v.get("data").and_then(|d| d.get("data")).and_then(|m| m.as_object()) {
                for entry in data_map.values() {
                    if entry.get("market_hash_name").and_then(|x| x.as_str()) == Some(hash_name) {
                        if let Some(gid) = to_i64_nn(entry.get("id")) {
                            return Some(gid);
                        }
                    }
                }
                if let Some(first) = data_map.values().next() {
                    if let Some(gid) = to_i64_nn(first.get("id")) {
                        return Some(gid);
                    }
                }
            }
        }
        None
    }

    pub async fn fetch_good_detail(&self, good_id: i64) -> Option<MarketItemQuote> {
        let resp = self
            .client
            .get("https://api.csqaq.com/api/v1/info/good")
            .header("ApiToken", &self.token)
            .query(&[("id", good_id.to_string())])
            .send()
            .await
            .ok()?;
        let v: Value = resp.json().await.ok()?;
        let info = v.get("data")?.get("goods_info")?;
        let mhn = to_str_opt(info.get("market_hash_name"))?;
        let name_cn = to_str_opt(info.get("name")).unwrap_or_else(|| mhn.clone());
        let s_sell_num = to_i64_nn(info.get("steam_sell_num"));
        let s_buy_num = to_i64_nn(info.get("steam_buy_num"));
        let turnover = to_i64_nn(info.get("turnover_number"));
        let real_turnover = turnover.filter(|&x| x > 0);
        let mut q = MarketItemQuote::empty(mhn, name_cn, "csqaq");
        q.category = to_str_opt(info.get("type_localized_name")).unwrap_or_default();
        q.rarity = to_str_opt(info.get("rarity_localized_name")).unwrap_or_default();
        q.csqaq_good_id = to_i64_nn(info.get("id")).or(Some(good_id));
        q.uuyp_id = to_str_opt(info.get("yyyp_id"));
        q.buff_id = to_str_opt(info.get("buff_id"));
        q.image_url = to_str_opt(info.get("img"));
        q.steam_sell_price = to_f64_pos(info.get("steam_sell_price"));
        q.steam_buy_price = to_f64_pos(info.get("steam_buy_price"));
        q.steam_volume_24h = real_turnover.unwrap_or(0);
        q.steam_turnover_24h = real_turnover;
        q.steam_buy_num = s_buy_num;
        q.steam_sell_num = s_sell_num;
        q.uuyp_sell_price = to_f64_pos(info.get("yyyp_sell_price"));
        q.uuyp_buy_price = to_f64_pos(info.get("yyyp_buy_price"));
        q.uuyp_sell_num = to_i64_nn(info.get("yyyp_sell_num"));
        q.buff_sell_price = to_f64_pos(info.get("buff_sell_price"));
        q.buff_sell_num = to_i64_nn(info.get("buff_sell_num"));
        q.change_1d_hint = to_f64_signed(info.get("sell_price_rate_1").or_else(|| info.get("yyyp_sell_price_rate_1")));
        q.change_7d_hint = to_f64_signed(info.get("sell_price_rate_7").or_else(|| info.get("yyyp_sell_price_rate_7")));
        q.change_30d_hint = to_f64_signed(info.get("sell_price_rate_30").or_else(|| info.get("yyyp_sell_price_rate_30")));
        Some(q)
    }

    async fn fetch_chart_series(&self, good_id: i64, platform: i64, days: i64) -> HashMap<String, (Option<f64>, Option<i64>)> {
        let mut by_date = HashMap::new();
        let Ok(resp) = self
            .client
            .post("https://api.csqaq.com/api/v1/info/chart")
            .header("ApiToken", &self.token)
            .json(&json!({
                "good_id": good_id.to_string(),
                "key": "sell_price",
                "platform": platform,
                "period": days,
                "style": "all_style"
            }))
            .send()
            .await
        else {
            return by_date;
        };
        let Ok(v) = resp.json::<Value>().await else {
            return by_date;
        };
        let raw = match v.get("data") {
            Some(d) => d,
            None => return by_date,
        };
        let ts_arr = raw.get("timestamp").and_then(|x| x.as_array());
        let pr_arr = raw.get("main_data").and_then(|x| x.as_array());
        let vo_arr = raw.get("num_data").and_then(|x| x.as_array());
        let Some(ts_arr) = ts_arr else { return by_date };
        for (idx, ts_v) in ts_arr.iter().enumerate() {
            let p_val = pr_arr.and_then(|a| a.get(idx)).and_then(|x| to_f64_pos(Some(x)));
            let v_val = vo_arr.and_then(|a| a.get(idx)).and_then(|x| to_i64_nn(Some(x)));
            let Some(mut ts_num) = ts_v.as_f64() else { continue };
            if p_val.is_none() {
                continue;
            }
            if ts_num > 1e12 {
                ts_num /= 1000.0;
            }
            if let Some(dt) = DateTime::<Utc>::from_timestamp(ts_num as i64, 0) {
                let d_str = dt.format("%Y-%m-%d").to_string();
                by_date.insert(d_str, (p_val, v_val));
            }
        }
        by_date
    }

    pub async fn fetch_history_multi(&self, good_id: i64, days: i64) -> Vec<HistoryPoint> {
        if good_id <= 0 || self.token.is_empty() {
            return Vec::new();
        }
        let steam_map = self.fetch_chart_series(good_id, 3, days).await;
        let uuyp_map = self.fetch_chart_series(good_id, 2, days).await;
        let mut dates: BTreeSet<String> = BTreeSet::new();
        for k in steam_map.keys() { dates.insert(k.clone()); }
        for k in uuyp_map.keys() { dates.insert(k.clone()); }
        let sorted: Vec<String> = dates.into_iter().collect();
        let start = sorted.len().saturating_sub(days.max(1) as usize);
        sorted[start..]
            .iter()
            .map(|d| {
                let (s_p, s_v) = steam_map.get(d).copied().unwrap_or((None, None));
                let (u_p, _) = uuyp_map.get(d).copied().unwrap_or((None, None));
                HistoryPoint {
                    candle_date: d.clone(),
                    steam_price: s_p,
                    steam_high: None,
                    steam_low: None,
                    uuyp_price: u_p,
                    eco_price: None,
                    buff_price: None,
                    c5_price: None,
                    volume: s_v,
                }
            })
            .collect()
    }

    pub async fn fetch_good_id_page(&self, page_index: i64, page_size: i64) -> Vec<(i64, String, String)> {
        let mut out = Vec::new();
        let Ok(resp) = self
            .client
            .post("https://api.csqaq.com/api/v1/info/get_good_id")
            .header("ApiToken", &self.token)
            .json(&json!({"page_index": page_index, "page_size": page_size, "search": ""}))
            .send()
            .await
        else {
            return out;
        };
        let Ok(v) = resp.json::<Value>().await else { return out };
        if let Some(m) = v.get("data").and_then(|d| d.get("data")).and_then(|x| x.as_object()) {
            for entry in m.values() {
                if let (Some(gid), Some(mhn)) = (to_i64_nn(entry.get("id")), to_str_opt(entry.get("market_hash_name"))) {
                    let cn = to_str_opt(entry.get("name")).unwrap_or_default();
                    out.push((gid, mhn, cn));
                }
            }
        }
        out
    }

    pub async fn fetch_rank_page_raw(&self, page_index: i64, page_size: i64) -> Vec<Value> {
        let Ok(resp) = self
            .client
            .post("https://api.csqaq.com/api/v1/info/get_rank_list")
            .header("ApiToken", &self.token)
            .json(&json!({
                "page_index": page_index,
                "page_size": page_size,
                "show_recently_price": false,
                "filter": {}
            }))
            .send()
            .await
        else {
            return Vec::new();
        };
        let Ok(v) = resp.json::<Value>().await else { return Vec::new() };
        v.get("data")
            .and_then(|d| d.get("data"))
            .and_then(|a| a.as_array())
            .cloned()
            .unwrap_or_default()
    }

    pub fn parse_rank_row(row: &Value, mhn: &str) -> Option<MarketItemQuote> {
        if mhn.trim().is_empty() {
            return None;
        }
        let steam_sell = to_f64_pos(row.get("steam_sell_price"))?;
        if steam_sell <= 1.0 {
            return None;
        }
        let u_num = to_i64_nn(row.get("yyyp_sell_num"));
        let b_num = to_i64_nn(row.get("buff_sell_num"));
        let s_num = to_i64_nn(row.get("steam_sell_num"));
        let raw_u = to_f64_pos(row.get("yyyp_sell_price"));
        let raw_b = to_f64_pos(row.get("buff_sell_price"));
        let uuyp_p = if u_num.map(|n| n > 0).unwrap_or(true) { raw_u } else { None };
        let buff_p = if b_num.map(|n| n > 0).unwrap_or(true) { raw_b } else { None };
        if uuyp_p.is_none() && buff_p.is_none() {
            return None;
        }
        if s_num.unwrap_or(0) <= 0 && u_num.unwrap_or(0) <= 0 && b_num.unwrap_or(0) <= 0 {
            return None;
        }
        let name_cn = to_str_opt(row.get("name")).unwrap_or_else(|| mhn.to_string());
        let s_buy_num = to_i64_nn(row.get("steam_buy_num"));
        let turnover = to_i64_nn(row.get("turnover_number"));
        let real_turnover = turnover.filter(|&x| x > 0);
        let mut q = MarketItemQuote::empty(mhn.to_string(), name_cn.clone(), "csqaq");
        q.category = infer_category(mhn, &name_cn);
        q.rarity = to_str_opt(row.get("rarity_localized_name")).unwrap_or_default();
        q.csqaq_good_id = to_i64_nn(row.get("id"));
        q.image_url = to_str_opt(row.get("img"));
        q.steam_sell_price = Some(steam_sell);
        q.steam_buy_price = to_f64_pos(row.get("steam_buy_price"));
        q.steam_volume_24h = real_turnover.unwrap_or(0);
        q.steam_turnover_24h = real_turnover;
        q.steam_buy_num = s_buy_num;
        q.steam_sell_num = s_num;
        q.uuyp_sell_price = uuyp_p;
        q.uuyp_sell_num = u_num;
        q.buff_sell_price = buff_p;
        q.buff_sell_num = b_num;
        q.change_1d_hint = to_f64_signed(row.get("sell_price_rate_1"));
        q.change_7d_hint = to_f64_signed(row.get("sell_price_rate_7"));
        q.change_30d_hint = to_f64_signed(row.get("sell_price_rate_30"));
        Some(q)
    }
}

pub struct SteamDTClient {
    api_key: String,
    client: Client,
}

impl SteamDTClient {
    pub fn new(api_key: &str) -> Self {
        Self {
            api_key: api_key.trim().to_string(),
            client: http_client(20),
        }
    }

    pub async fn test_connection(&self) -> Value {
        if self.api_key.is_empty() {
            return json!({"ok": false, "provider": "steamdt", "message": "请先填写 SteamDT API_KEY"});
        }
        let resp = self
            .client
            .get("https://open.steamdt.com/open/cs2/v1/price/single")
            .header("Authorization", format!("Bearer {}", self.api_key))
            .query(&[("marketHashName", "AK-47 | Redline (Field-Tested)")])
            .send()
            .await;
        match resp {
            Ok(r) if matches!(r.status().as_u16(), 401 | 403) => {
                json!({"ok": false, "provider": "steamdt", "message": format!("SteamDT 鉴权失败 (HTTP {})，请检查 API_KEY", r.status())})
            }
            Ok(r) if r.status().is_success() => match r.json::<Value>().await {
                Ok(v) if v.get("success").and_then(|s| s.as_bool()) == Some(false) => {
                    let msg = v.get("errorMsg").or_else(|| v.get("msg")).and_then(|m| m.as_str()).unwrap_or("SteamDT 返回失败");
                    json!({"ok": false, "provider": "steamdt", "message": msg})
                }
                Ok(_) => json!({"ok": true, "provider": "steamdt", "message": "SteamDT 连接成功，已成功验证 Bearer Token 实时行情接口"}),
                Err(e) => json!({"ok": false, "provider": "steamdt", "message": e.to_string()}),
            },
            Ok(r) => json!({"ok": false, "provider": "steamdt", "message": format!("HTTP {}", r.status())}),
            Err(e) => json!({"ok": false, "provider": "steamdt", "message": e.to_string()}),
        }
    }

    pub async fn fetch_quotes(&self, watch_items: Option<&[(String, String, String, String)]>) -> Result<Vec<MarketItemQuote>, String> {
        if self.api_key.is_empty() {
            return Err("未配置 SteamDT API_KEY".to_string());
        }
        let last = LAST_STEAMDT_BATCH_MS.load(Ordering::Relaxed);
        let cur = now_ms();
        if last > 0 && cur.saturating_sub(last) < STEAMDT_COOLDOWN_MS {
            let wait_s = ((STEAMDT_COOLDOWN_MS - cur.saturating_sub(last)) / 1000) + 1;
            return Err(format!("RATE_LIMIT:SteamDT 批量接口冷却中，请 {wait_s} 秒后再试（已保留本地最新缓存）"));
        }

        let default_targets: Vec<(String, String, String, String)>;
        let targets = match watch_items {
            Some(w) if !w.is_empty() => w,
            _ => {
                default_targets = load_curated_catalog()
                    .into_iter()
                    .map(|c| (c.market_hash_name, c.name_cn, c.category, c.rarity))
                    .collect();
                &default_targets
            }
        };
        let mut meta_map = HashMap::new();
        let mut names = Vec::new();
        for t in targets.iter().take(100) {
            meta_map.insert(t.0.clone(), t);
            names.push(t.0.clone());
        }

        let resp = self
            .client
            .post("https://open.steamdt.com/open/cs2/v1/price/batch")
            .header("Authorization", format!("Bearer {}", self.api_key))
            .json(&json!({"marketHashNames": names}))
            .send()
            .await
            .map_err(|e| e.to_string())?;
        LAST_STEAMDT_BATCH_MS.store(now_ms(), Ordering::Relaxed);
        if !resp.status().is_success() {
            return Err(format!("SteamDT HTTP {}", resp.status()));
        }
        let payload: Value = resp.json().await.map_err(|e| e.to_string())?;
        if payload.get("success").and_then(|s| s.as_bool()) == Some(false) {
            let code = payload.get("errorCode").and_then(|c| c.as_i64()).unwrap_or(0);
            let msg = payload.get("errorMsg").and_then(|m| m.as_str()).unwrap_or("SteamDT 批量查询失败");
            if code == 4005 {
                return Err(format!("RATE_LIMIT:SteamDT 批量接口频控（约每分钟1次），请 1 分钟后再刷新: {msg}"));
            }
            return Err(msg.to_string());
        }

        let mut quotes = Vec::new();
        if let Some(arr) = payload.get("data").and_then(|d| d.as_array()) {
            for row in arr {
                let Some(h_name) = to_str_opt(row.get("marketHashName").or_else(|| row.get("market_hash_name"))) else {
                    continue;
                };
                let meta = meta_map.get(&h_name);
                let mut q = MarketItemQuote::empty(
                    h_name.clone(),
                    meta.map(|m| m.1.clone()).unwrap_or_else(|| h_name.clone()),
                    "steamdt",
                );
                if let Some(m) = meta {
                    q.category = m.2.clone();
                    q.rarity = m.3.clone();
                }
                let mut s_sell_c = 0;
                let mut s_buy_c = 0;
                if let Some(plats) = row.get("dataList").or_else(|| row.get("platforms")).and_then(|x| x.as_array()) {
                    for e in plats {
                        let plat = e.get("platform").or_else(|| e.get("platformName")).and_then(|x| x.as_str()).unwrap_or("").to_uppercase();
                        let item_id = to_str_opt(e.get("platformItemId"));
                        let sell_p = to_f64_pos(e.get("sellPrice").or_else(|| e.get("sell_price")));
                        let buy_p = to_f64_pos(e.get("biddingPrice").or_else(|| e.get("buyPrice")).or_else(|| e.get("buy_price")));
                        let sell_n = to_i64_nn(e.get("sellCount").or_else(|| e.get("sellNum")));
                        let buy_n = to_i64_nn(e.get("biddingCount").or_else(|| e.get("buyCount")));
                        if plat.contains("STEAM") {
                            q.steam_sell_price = sell_p;
                            q.steam_buy_price = buy_p;
                            q.steam_buy_num = buy_n;
                            q.steam_sell_num = sell_n;
                            s_sell_c = sell_n.unwrap_or(0);
                            s_buy_c = buy_n.unwrap_or(0);
                        } else if plat.contains("YOUPIN") || plat.contains("UUYP") || plat.contains("悠悠") {
                            q.uuyp_id = item_id.or(q.uuyp_id);
                            q.uuyp_sell_price = sell_p;
                            q.uuyp_buy_price = buy_p;
                            q.uuyp_sell_num = sell_n;
                        } else if plat.contains("BUFF") {
                            q.buff_id = item_id.or(q.buff_id);
                            q.buff_sell_price = sell_p;
                            q.buff_sell_num = sell_n;
                        } else if plat.contains("C5") {
                            q.c5_id = item_id.or(q.c5_id);
                            q.c5_sell_price = sell_p;
                            q.c5_sell_num = sell_n;
                        } else if plat.contains("ECO") {
                            q.eco_sell_price = sell_p;
                            q.eco_sell_num = sell_n;
                        }
                    }
                }
                // Never fabricate daily sales volume from listing/buy-order counts.
                let _ = (s_buy_c, s_sell_c);
                q.steam_turnover_24h = None;
                q.steam_volume_24h = 0;
                quotes.push(q);
            }
        }
        Ok(quotes)
    }

    pub async fn fetch_avg_prices_parsed(&self, market_hash_name: &str) -> (Option<f64>, Option<f64>, Option<f64>, Option<f64>) {
        if self.api_key.is_empty() || market_hash_name.is_empty() {
            return (None, None, None, None);
        }
        let Ok(resp) = self
            .client
            .get("https://open.steamdt.com/open/cs2/v1/price/avg")
            .header("Authorization", format!("Bearer {}", self.api_key))
            .query(&[("marketHashName", market_hash_name)])
            .send()
            .await
        else {
            return (None, None, None, None);
        };
        let Ok(v) = resp.json::<Value>().await else {
            return (None, None, None, None);
        };
        let (mut sa, mut ba, mut ua, mut ca) = (None, None, None, None);
        if let Some(arr) = v.get("data").and_then(|d| d.get("dataList")).and_then(|x| x.as_array()) {
            for e in arr {
                let p = e.get("platform").and_then(|x| x.as_str()).unwrap_or("").to_uppercase();
                let val = to_f64_pos(e.get("avgPrice"));
                if p.contains("STEAM") { sa = val; }
                else if p.contains("BUFF") { ba = val; }
                else if p.contains("YOUPIN") || p.contains("UUYP") { ua = val; }
                else if p.contains("C5") { ca = val; }
            }
        }
        (sa, ba, ua, ca)
    }

    pub async fn fetch_single_quote(&self, market_hash_name: &str, name_cn: &str) -> Option<MarketItemQuote> {
        if self.api_key.is_empty() || market_hash_name.is_empty() {
            return None;
        }
        let resp = self
            .client
            .get("https://open.steamdt.com/open/cs2/v1/price/single")
            .header("Authorization", format!("Bearer {}", self.api_key))
            .query(&[("marketHashName", market_hash_name)])
            .send()
            .await
            .ok()?;
        let v: Value = resp.json().await.ok()?;
        if v.get("success").and_then(|s| s.as_bool()) == Some(false) {
            return None;
        }
        let plats = v.get("data")?.as_array()?;
        let mut q = MarketItemQuote::empty(
            market_hash_name.to_string(),
            if name_cn.is_empty() { market_hash_name.to_string() } else { name_cn.to_string() },
            "steamdt",
        );
        for e in plats {
            let plat = e.get("platform").and_then(|x| x.as_str()).unwrap_or("").to_uppercase();
            let item_id = to_str_opt(e.get("platformItemId"));
            let sell_p = to_f64_pos(e.get("sellPrice"));
            let buy_p = to_f64_pos(e.get("biddingPrice"));
            let sell_n = to_i64_nn(e.get("sellCount"));
            let buy_n = to_i64_nn(e.get("biddingCount"));
            if plat.contains("STEAM") {
                q.steam_sell_price = sell_p;
                q.steam_buy_price = buy_p;
                q.steam_sell_num = sell_n;
                q.steam_buy_num = buy_n;
            } else if plat.contains("YOUPIN") || plat.contains("UUYP") {
                q.uuyp_id = item_id.or(q.uuyp_id);
                q.uuyp_sell_price = sell_p;
                q.uuyp_buy_price = buy_p;
                q.uuyp_sell_num = sell_n;
            } else if plat.contains("BUFF") {
                q.buff_id = item_id.or(q.buff_id);
                q.buff_sell_price = sell_p;
                q.buff_sell_num = sell_n;
            } else if plat.contains("C5") {
                q.c5_id = item_id.or(q.c5_id);
                q.c5_sell_price = sell_p;
                q.c5_sell_num = sell_n;
            }
        }
        Some(q)
    }

    async fn fetch_kline_platform(
        &self,
        market_hash_name: &str,
        platform: &str,
        days: usize,
    ) -> HashMap<String, (Option<f64>, Option<f64>, Option<f64>)> {
        let mut out = HashMap::new();
        let Ok(resp) = self
            .client
            .post("https://open.steamdt.com/open/cs2/item/v1/kline")
            .header("Authorization", format!("Bearer {}", self.api_key))
            .json(&json!({"marketHashName": market_hash_name, "type": 2, "platform": platform}))
            .send()
            .await
        else {
            return out;
        };
        let Ok(v) = resp.json::<Value>().await else {
            return out;
        };
        let Some(arr) = v.get("data").and_then(|d| d.as_array()) else {
            return out;
        };
        let start = arr.len().saturating_sub(days.max(120) + 5);
        for row in &arr[start..] {
            let Some(cols) = row.as_array() else { continue };
            if cols.len() < 5 { continue; }
            let ts_f = cols[0].as_str().and_then(|s| s.parse::<f64>().ok()).or_else(|| cols[0].as_f64());
            let Some(mut ts) = ts_f else { continue };
            if ts > 1e12 { ts /= 1000.0; }
            let close_p = to_f64_pos(cols.get(2));
            let high_p = to_f64_pos(cols.get(3));
            let low_p = to_f64_pos(cols.get(4));
            if close_p.is_none() { continue; }
            if let Some(dt) = DateTime::<Utc>::from_timestamp(ts as i64, 0) {
                out.insert(dt.format("%Y-%m-%d").to_string(), (close_p, high_p, low_p));
            }
        }
        out
    }

    pub async fn fetch_item_klines_multi(&self, market_hash_name: &str, days: usize) -> Vec<HistoryPoint> {
        if self.api_key.is_empty() || market_hash_name.is_empty() {
            return Vec::new();
        }
        let s_map = self.fetch_kline_platform(market_hash_name, "STEAM", days).await;
        let u_map = self.fetch_kline_platform(market_hash_name, "YOUPIN", days).await;
        let b_map = self.fetch_kline_platform(market_hash_name, "BUFF", days).await;
        let c_map = self.fetch_kline_platform(market_hash_name, "C5", days).await;
        let mut dates: BTreeSet<String> = BTreeSet::new();
        for k in s_map.keys() { dates.insert(k.clone()); }
        for k in u_map.keys() { dates.insert(k.clone()); }
        for k in b_map.keys() { dates.insert(k.clone()); }
        for k in c_map.keys() { dates.insert(k.clone()); }
        let sorted: Vec<String> = dates.into_iter().collect();
        let start = sorted.len().saturating_sub(days.max(1));
        sorted[start..]
            .iter()
            .map(|d| {
                let (sc, sh, sl) = s_map.get(d).copied().unwrap_or((None, None, None));
                let uc = u_map.get(d).map(|t| t.0).unwrap_or(None);
                let bc = b_map.get(d).map(|t| t.0).unwrap_or(None);
                let cc = c_map.get(d).map(|t| t.0).unwrap_or(None);
                HistoryPoint {
                    candle_date: d.clone(),
                    steam_price: sc,
                    steam_high: sh,
                    steam_low: sl,
                    uuyp_price: uc,
                    eco_price: None,
                    buff_price: bc,
                    c5_price: cc,
                    volume: None,
                }
            })
            .collect()
    }

    pub async fn fetch_broad_market_overview(&self) -> Option<Value> {
        if self.api_key.is_empty() {
            return None;
        }
        let r_idx = self
            .client
            .get("https://open.steamdt.com/open/cs2/broad/v1/index")
            .header("Authorization", format!("Bearer {}", self.api_key))
            .send()
            .await
            .ok()?;
        let v_idx: Value = r_idx.json().await.ok()?;
        let idx_data = v_idx.get("data")?;
        let broad_idx = to_f64_pos(idx_data.get("broadMarketIndex"));
        let chg_1d = idx_data.get("diffYesterdayRatio").and_then(|x| x.as_f64()).map(round2);

        let mut by_day: std::collections::BTreeMap<String, f64> = std::collections::BTreeMap::new();
        if let Ok(r_kl) = self
            .client
            .post("https://open.steamdt.com/open/cs2/broad/v1/kline")
            .header("Authorization", format!("Bearer {}", self.api_key))
            .json(&json!({"type": 1}))
            .send()
            .await
        {
            if let Ok(v_kl) = r_kl.json::<Value>().await {
                if let Some(arr) = v_kl.get("data").and_then(|d| d.as_array()) {
                    for row in arr {
                        if let Some(cols) = row.as_array() {
                            if cols.len() >= 3 {
                                let ts_f = cols[0].as_str().and_then(|s| s.parse::<f64>().ok()).or_else(|| cols[0].as_f64());
                                if let (Some(mut ts), Some(val)) = (ts_f, to_f64_pos(cols.get(2))) {
                                    if ts > 1e12 { ts /= 1000.0; }
                                    if let Some(dt) = DateTime::<Utc>::from_timestamp(ts as i64, 0) {
                                        by_day.insert(dt.format("%Y-%m-%d").to_string(), val);
                                    }
                                }
                            }
                        }
                    }
                }
            }
        }
        let vals: Vec<f64> = by_day.values().copied().collect();
        let bi = broad_idx.or_else(|| vals.last().copied())?;
        let chg_7d = if vals.len() >= 8 && vals[vals.len() - 8] > 0.0 {
            Some(round2((bi - vals[vals.len() - 8]) / vals[vals.len() - 8] * 100.0))
        } else { None };
        let chg_14d = if vals.len() >= 15 && vals[vals.len() - 15] > 0.0 {
            Some(round2((bi - vals[vals.len() - 15]) / vals[vals.len() - 15] * 100.0))
        } else { None };
        Some(json!({
            "broad_index": bi,
            "chg_1d_pct": chg_1d,
            "chg_7d_pct": chg_7d,
            "chg_14d_pct": chg_14d,
        }))
    }
}

fn merge_quote(base: &mut MarketItemQuote, extra: MarketItemQuote) {
    base.csqaq_good_id = extra.csqaq_good_id.or(base.csqaq_good_id);
    base.uuyp_id = base.uuyp_id.take().or(extra.uuyp_id);
    base.buff_id = base.buff_id.take().or(extra.buff_id);
    base.c5_id = base.c5_id.take().or(extra.c5_id);
    base.image_url = extra.image_url.or_else(|| base.image_url.take());
    if base.category.is_empty() { base.category = extra.category; }
    if base.rarity.is_empty() { base.rarity = extra.rarity; }
    let prefer_extra = extra.source == "steamdt";
    if prefer_extra {
        if extra.steam_sell_price.is_some() { base.steam_sell_price = extra.steam_sell_price; }
        if extra.steam_buy_price.is_some() { base.steam_buy_price = extra.steam_buy_price; }
        if extra.steam_sell_num.is_some() { base.steam_sell_num = extra.steam_sell_num; }
        if extra.c5_sell_price.is_some() { base.c5_sell_price = extra.c5_sell_price; }
        if extra.c5_sell_num.is_some() { base.c5_sell_num = extra.c5_sell_num; }
    } else {
        base.steam_sell_price = base.steam_sell_price.or(extra.steam_sell_price);
        base.steam_buy_price = base.steam_buy_price.or(extra.steam_buy_price);
        base.steam_sell_num = base.steam_sell_num.or(extra.steam_sell_num);
        base.c5_sell_price = base.c5_sell_price.or(extra.c5_sell_price);
        base.c5_sell_num = base.c5_sell_num.or(extra.c5_sell_num);
    }
    base.steam_buy_num = base.steam_buy_num.or(extra.steam_buy_num);
    if let Some(rt) = extra.steam_turnover_24h.filter(|&x| x > 0) {
        base.steam_turnover_24h = Some(rt);
        base.steam_volume_24h = rt;
    } else if extra.steam_volume_24h > 0 && base.steam_turnover_24h.is_none() {
        base.steam_volume_24h = extra.steam_volume_24h;
    }
    if extra.steam_avg_7d.is_some() { base.steam_avg_7d = extra.steam_avg_7d; }
    if extra.buff_avg_7d.is_some() { base.buff_avg_7d = extra.buff_avg_7d; }
    if extra.uuyp_avg_7d.is_some() { base.uuyp_avg_7d = extra.uuyp_avg_7d; }
    if extra.c5_avg_7d.is_some() { base.c5_avg_7d = extra.c5_avg_7d; }
    base.uuyp_sell_price = base.uuyp_sell_price.or(extra.uuyp_sell_price);
    base.uuyp_buy_price = base.uuyp_buy_price.or(extra.uuyp_buy_price);
    base.uuyp_sell_num = base.uuyp_sell_num.or(extra.uuyp_sell_num);
    base.buff_sell_price = base.buff_sell_price.or(extra.buff_sell_price);
    base.buff_sell_num = base.buff_sell_num.or(extra.buff_sell_num);
    base.eco_sell_price = base.eco_sell_price.or(extra.eco_sell_price);
    base.eco_sell_num = base.eco_sell_num.or(extra.eco_sell_num);
    if extra.change_1d_hint.is_some() { base.change_1d_hint = extra.change_1d_hint; }
    if extra.change_7d_hint.is_some() { base.change_7d_hint = extra.change_7d_hint; }
    if extra.change_30d_hint.is_some() { base.change_30d_hint = extra.change_30d_hint; }
    if !extra.candles.is_empty() { base.candles = extra.candles; }
    if prefer_extra && base.source == "csqaq" {
        base.source = "steamdt+csqaq".to_string();
    } else if !base.source.contains(&extra.source) {
        base.source = format!("{}+{}", base.source, extra.source);
    }
}

fn persist_quotes(quotes: &[MarketItemQuote]) -> usize {
    let now = utc_now_iso();
    let today = Utc::now().format("%Y-%m-%d").to_string();
    let mut items = Vec::with_capacity(quotes.len());
    let mut snaps = Vec::with_capacity(quotes.len());
    let mut candles = Vec::new();
    for q in quotes {
        items.push(ItemUpsert {
            market_hash_name: q.market_hash_name.clone(),
            name_cn: if q.name_cn.is_empty() { q.market_hash_name.clone() } else { q.name_cn.clone() },
            category: q.category.clone(),
            rarity: q.rarity.clone(),
            csqaq_good_id: q.csqaq_good_id,
            uuyp_id: q.uuyp_id.clone(),
            buff_id: q.buff_id.clone(),
            c5_id: q.c5_id.clone(),
            image_url: q.image_url.clone(),
            updated_at: now.clone(),
        });
        let steam_src = if q.steam_sell_price.is_some() {
            Some(if q.source.contains("steamdt") { "steamdt".to_string() } else { q.source.clone() })
        } else {
            None
        };
        let has_avg7 = q.steam_avg_7d.is_some() || q.buff_avg_7d.is_some() || q.uuyp_avg_7d.is_some() || q.c5_avg_7d.is_some();
        snaps.push(SnapshotUpsert {
            market_hash_name: q.market_hash_name.clone(),
            steam_sell_price: q.steam_sell_price,
            steam_buy_price: q.steam_buy_price,
            steam_volume_24h: Some(q.steam_volume_24h),
            steam_buy_num: q.steam_buy_num,
            steam_sell_num: q.steam_sell_num,
            steam_median_price: None,
            steam_live_volume_24h: None,
            steam_turnover_24h: q.steam_turnover_24h,
            steam_avg_7d: q.steam_avg_7d,
            buff_avg_7d: q.buff_avg_7d,
            uuyp_avg_7d: q.uuyp_avg_7d,
            c5_avg_7d: q.c5_avg_7d,
            avg_7d_updated_at: if has_avg7 { Some(now.clone()) } else { None },
            steam_buy_updated_at: if q.steam_buy_price.is_some() { Some(now.clone()) } else { None },
            uuyp_updated_at: if q.uuyp_sell_price.is_some() { Some(now.clone()) } else { None },
            buff_updated_at: if q.buff_sell_price.is_some() { Some(now.clone()) } else { None },
            steam_verified_at: None,
            steam_price_source: steam_src,
            steam_price_updated_at: if q.steam_sell_price.is_some() { Some(now.clone()) } else { None },
            uuyp_sell_price: q.uuyp_sell_price,
            uuyp_buy_price: q.uuyp_buy_price,
            uuyp_sell_num: q.uuyp_sell_num,
            eco_sell_price: q.eco_sell_price,
            eco_sell_num: q.eco_sell_num,
            buff_sell_price: q.buff_sell_price,
            buff_sell_num: q.buff_sell_num,
            c5_sell_price: q.c5_sell_price,
            c5_sell_num: q.c5_sell_num,
            c5_updated_at: if q.c5_sell_price.is_some() { Some(now.clone()) } else { None },
            change_1d_hint: q.change_1d_hint,
            change_7d_hint: q.change_7d_hint,
            change_30d_hint: q.change_30d_hint,
            source: q.source.clone(),
            updated_at: now.clone(),
        });
        if !q.candles.is_empty() {
            for c in &q.candles {
                candles.push(CandleRow {
                    market_hash_name: q.market_hash_name.clone(),
                    candle_date: c.candle_date.clone(),
                    steam_price: c.steam_price,
                    steam_high: c.steam_high,
                    steam_low: c.steam_low,
                    uuyp_price: c.uuyp_price,
                    eco_price: c.eco_price,
                    buff_price: c.buff_price,
                    c5_price: c.c5_price,
                    volume: c.volume,
                    source: Some(q.source.clone()),
                });
            }
        } else {
            candles.push(CandleRow {
                market_hash_name: q.market_hash_name.clone(),
                candle_date: today.clone(),
                steam_price: q.steam_sell_price,
                steam_high: None,
                steam_low: None,
                uuyp_price: q.uuyp_sell_price,
                eco_price: q.eco_sell_price,
                buff_price: q.buff_sell_price,
                c5_price: q.c5_sell_price,
                volume: q.steam_turnover_24h,
                source: Some("snapshot".to_string()),
            });
        }
    }
    let _ = db::upsert_items_and_snapshots(&items, &snaps);
    let _ = db::upsert_candles(&candles);
    quotes.len()
}

pub fn ensure_seeded_demo() {
    if db::count_items() == 0 {
        let quotes = generate_demo_quotes(false);
        let cnt = persist_quotes(&quotes);
        let msg = format!("已初始化 {cnt} 个演示饰品及 30 日历史趋势");
        let _ = db::update_settings(&[
            ("last_sync_at", &utc_now_iso()),
            ("last_sync_status", "ok"),
            ("last_sync_message", &msg),
        ]);
    }
}

pub async fn enrich_single_item_from_csqaq(market_hash_name: &str) -> bool {
    let token = db::get_setting("csqaq_token", "").trim().to_string();
    let mode = db::get_setting("provider_mode", "demo");
    if token.is_empty() || mode == "demo" {
        return false;
    }
    let Ok(Some(row)) = db::fetch_item_detail(market_hash_name) else {
        return false;
    };
    let candles = db::fetch_item_candles(market_hash_name, 90).unwrap_or_default();
    if candles.len() >= 5 && row.image_url.as_deref().map(|s| !s.is_empty()).unwrap_or(false) {
        return false;
    }
    let client = CSQAQClient::new(&token);
    let gid = match row.csqaq_good_id {
        Some(g) => Some(g),
        None => client.resolve_good_id(market_hash_name, &row.name_cn).await,
    };
    let Some(good_id) = gid else { return false };
    let Some(detail) = client.fetch_good_detail(good_id).await else { return false };
    let hist = client.fetch_history_multi(good_id, 90).await;
    let _ = db::mark_item_history_90d_fetched(market_hash_name);

    let now = utc_now_iso();
    let mut src = row.source.clone().unwrap_or_else(|| "csqaq".to_string());
    if !src.contains("csqaq") {
        src = format!("{src}+csqaq");
    }
    let has_steam = row.steam_sell_price.is_some();
    let item_up = ItemUpsert {
        market_hash_name: market_hash_name.to_string(),
        name_cn: if row.name_cn.is_empty() { detail.name_cn.clone() } else { row.name_cn.clone() },
        category: if row.category.is_empty() { detail.category.clone() } else { row.category.clone() },
        rarity: if row.rarity.is_empty() { detail.rarity.clone() } else { row.rarity.clone() },
        csqaq_good_id: detail.csqaq_good_id.or(row.csqaq_good_id),
        uuyp_id: row.uuyp_id.clone().or(detail.uuyp_id),
        buff_id: row.buff_id.clone().or(detail.buff_id),
        c5_id: row.c5_id.clone(),
        image_url: detail.image_url.or_else(|| row.image_url.clone()),
        updated_at: now.clone(),
    };
    let snap_up = SnapshotUpsert {
        market_hash_name: market_hash_name.to_string(),
        steam_sell_price: if has_steam { row.steam_sell_price } else { detail.steam_sell_price },
        steam_buy_price: row.steam_buy_price.or(detail.steam_buy_price),
        steam_volume_24h: row.steam_volume_24h.or(Some(detail.steam_volume_24h)),
        steam_buy_num: row.steam_buy_num.or(detail.steam_buy_num),
        steam_sell_num: row.steam_sell_num.or(detail.steam_sell_num),
        steam_median_price: row.steam_median_price,
        steam_live_volume_24h: row.steam_live_volume_24h,
        steam_turnover_24h: row.steam_turnover_24h.or(detail.steam_turnover_24h),
        steam_avg_7d: row.steam_avg_7d,
        buff_avg_7d: row.buff_avg_7d,
        uuyp_avg_7d: row.uuyp_avg_7d,
        c5_avg_7d: row.c5_avg_7d,
        avg_7d_updated_at: row.avg_7d_updated_at.clone(),
        steam_buy_updated_at: if detail.steam_buy_price.is_some() { Some(now.clone()) } else { row.steam_buy_updated_at.clone() },
        uuyp_updated_at: row.uuyp_updated_at.clone(),
        buff_updated_at: row.buff_updated_at.clone(),
        steam_verified_at: row.steam_verified_at.clone(),
        steam_price_source: if has_steam {
            row.steam_price_source.clone()
        } else if detail.steam_sell_price.is_some() {
            Some("csqaq".to_string())
        } else {
            None
        },
        steam_price_updated_at: if has_steam {
            row.steam_price_updated_at.clone()
        } else if detail.steam_sell_price.is_some() {
            Some(now.clone())
        } else {
            None
        },
        uuyp_sell_price: row.uuyp_sell_price.or(detail.uuyp_sell_price),
        uuyp_buy_price: row.uuyp_buy_price.or(detail.uuyp_buy_price),
        uuyp_sell_num: row.uuyp_sell_num.or(detail.uuyp_sell_num),
        eco_sell_price: row.eco_sell_price,
        eco_sell_num: row.eco_sell_num,
        buff_sell_price: row.buff_sell_price.or(detail.buff_sell_price),
        buff_sell_num: row.buff_sell_num.or(detail.buff_sell_num),
        c5_sell_price: row.c5_sell_price,
        c5_sell_num: row.c5_sell_num,
        c5_updated_at: row.c5_updated_at.clone(),
        change_1d_hint: detail.change_1d_hint,
        change_7d_hint: detail.change_7d_hint,
        change_30d_hint: detail.change_30d_hint,
        source: src,
        updated_at: row.snapshot_updated_at.unwrap_or(now),
    };
    let _ = db::upsert_items_and_snapshots(&[item_up], &[snap_up]);
    if !hist.is_empty() {
        let rows: Vec<CandleRow> = hist
            .into_iter()
            .map(|c| CandleRow {
                market_hash_name: market_hash_name.to_string(),
                candle_date: c.candle_date,
                steam_price: c.steam_price,
                steam_high: c.steam_high,
                steam_low: c.steam_low,
                uuyp_price: c.uuyp_price,
                eco_price: c.eco_price,
                buff_price: c.buff_price,
                c5_price: c.c5_price,
                volume: c.volume,
                source: Some("csqaq".to_string()),
            })
            .collect();
        let _ = db::upsert_candles(&rows);
    }
    true
}

pub async fn refresh_macro_market_snapshot(steamdt_key: &str, csqaq_token: &str) {
    let mut map = serde_json::Map::new();
    map.insert("updated_at".to_string(), json!(utc_now_iso()));
    if !steamdt_key.trim().is_empty() {
        if let Some(Value::Object(b)) = SteamDTClient::new(steamdt_key).fetch_broad_market_overview().await {
            for (k, v) in b { map.insert(k, v); }
        }
    }
    if !csqaq_token.trim().is_empty() {
        if let Some(Value::Object(c)) = CSQAQClient::new(csqaq_token).fetch_macro_current_data().await {
            for (k, v) in c { map.insert(k, v); }
        }
    }
    if map.len() > 1 {
        let s = Value::Object(map).to_string();
        let _ = db::update_settings(&[("macro_market_json", &s)]);
    }
}

pub async fn enrich_item_from_steamdt(market_hash_name: &str, sdt_key: &str, days: i64) -> bool {
    if sdt_key.trim().is_empty() || market_hash_name.is_empty() {
        return false;
    }
    let sdt = SteamDTClient::new(sdt_key);
    let (sa, ba, ua, ca) = sdt.fetch_avg_prices_parsed(market_hash_name).await;
    if sa.is_some() || ba.is_some() || ua.is_some() || ca.is_some() {
        let _ = db::update_snapshot_avg_7d(market_hash_name, sa, ba, ua, ca);
    }
    let pts = sdt.fetch_item_klines_multi(market_hash_name, days.max(15) as usize).await;
    if days >= 60 {
        let _ = db::mark_item_history_90d_fetched(market_hash_name);
    }
    if pts.len() < 10 {
        return sa.is_some() || ba.is_some() || ua.is_some() || ca.is_some();
    }
    let rows: Vec<CandleRow> = pts
        .into_iter()
        .map(|p| CandleRow {
            market_hash_name: market_hash_name.to_string(),
            candle_date: p.candle_date,
            steam_price: p.steam_price,
            steam_high: p.steam_high,
            steam_low: p.steam_low,
            uuyp_price: p.uuyp_price,
            eco_price: p.eco_price,
            buff_price: p.buff_price,
            c5_price: p.c5_price,
            volume: p.volume,
            source: Some("steamdt_kline".to_string()),
        })
        .collect();
    db::upsert_candles(&rows).is_ok()
}

pub async fn enrich_item_history_only(market_hash_name: &str, days: i64) -> bool {
    let token = db::get_setting("csqaq_token", "").trim().to_string();
    let sdt_key = db::get_setting("steamdt_api_key", "").trim().to_string();
    let mode = db::get_setting("provider_mode", "demo");
    if (token.is_empty() && sdt_key.is_empty()) || mode == "demo" {
        return false;
    }
    let Ok(Some(row)) = db::fetch_item_detail(market_hash_name) else {
        return false;
    };
    if !sdt_key.is_empty() {
        let sdt = SteamDTClient::new(&sdt_key);
        let (sa, ba, ua, ca) = sdt.fetch_avg_prices_parsed(market_hash_name).await;
        if sa.is_some() || ba.is_some() || ua.is_some() || ca.is_some() {
            let _ = db::update_snapshot_avg_7d(market_hash_name, sa, ba, ua, ca);
        }
        let pts = sdt.fetch_item_klines_multi(market_hash_name, days.max(15) as usize).await;
        if days >= 60 {
            let _ = db::mark_item_history_90d_fetched(market_hash_name);
        }
        if pts.len() >= 10 {
            let rows: Vec<CandleRow> = pts
                .into_iter()
                .map(|p| CandleRow {
                    market_hash_name: market_hash_name.to_string(),
                    candle_date: p.candle_date,
                    steam_price: p.steam_price,
                    steam_high: p.steam_high,
                    steam_low: p.steam_low,
                    uuyp_price: p.uuyp_price,
                    eco_price: p.eco_price,
                    buff_price: p.buff_price,
                    c5_price: p.c5_price,
                    volume: p.volume,
                    source: Some("steamdt_kline".to_string()),
                })
                .collect();
            return db::upsert_candles(&rows).is_ok();
        }
    }
    if token.is_empty() {
        return false;
    }
    let client = CSQAQClient::new(&token);
    let gid = match row.csqaq_good_id {
        Some(g) => Some(g),
        None => client.resolve_good_id(market_hash_name, &row.name_cn).await,
    };
    let Some(good_id) = gid else { return false };
    let pts = client.fetch_history_multi(good_id, days).await;
    if days >= 60 {
        let _ = db::mark_item_history_90d_fetched(market_hash_name);
    }
    if pts.len() < 10 {
        return false;
    }
    let rows: Vec<CandleRow> = pts
        .into_iter()
        .map(|p| CandleRow {
            market_hash_name: market_hash_name.to_string(),
            candle_date: p.candle_date,
            steam_price: p.steam_price,
            steam_high: p.steam_high,
            steam_low: p.steam_low,
            uuyp_price: p.uuyp_price,
            eco_price: p.eco_price,
            buff_price: p.buff_price,
            c5_price: p.c5_price,
            volume: p.volume,
            source: Some("csqaq".to_string()),
        })
        .collect();
    db::upsert_candles(&rows).is_ok()
}

fn parse_int_setting(settings: &HashMap<String, String>, key: &str, default: i64, lo: i64, hi: i64) -> i64 {
    settings
        .get(key)
        .and_then(|s| s.trim().parse::<f64>().ok())
        .map(|v| (v as i64).clamp(lo, hi))
        .unwrap_or(default)
}

async fn fetch_csqaq_rolling_batch(token: &str, page_index: i64, batch_size: i64) -> Vec<MarketItemQuote> {
    let client = CSQAQClient::new(token);
    let raw_rows = client.fetch_rank_page_raw(page_index, batch_size).await;
    if raw_rows.is_empty() {
        return Vec::new();
    }
    let gids: Vec<i64> = raw_rows.iter().filter_map(|r| to_i64_nn(r.get("id"))).collect();
    let mut id_map = db::get_csqaq_id_map(&gids);
    if gids.iter().any(|g| !id_map.contains_key(g)) {
        let id_rows = client.fetch_good_id_page(page_index, batch_size).await;
        if !id_rows.is_empty() {
            let _ = db::upsert_csqaq_id_cache(&id_rows);
            for (g, mhn, _) in id_rows {
                id_map.insert(g, mhn);
            }
        }
    }
    raw_rows
        .iter()
        .filter_map(|row| {
            let gid = to_i64_nn(row.get("id"))?;
            let mhn = id_map.get(&gid)?;
            CSQAQClient::parse_rank_row(row, mhn)
        })
        .collect()
}

async fn enrich_quotes_with_csqaq(quotes: &mut [MarketItemQuote], token: &str, steamdt_key: &str, limit: usize) -> usize {
    if (token.is_empty() && steamdt_key.is_empty()) || limit == 0 {
        return 0;
    }
    let client = if !token.is_empty() { Some(CSQAQClient::new(token)) } else { None };
    let sdt = if !steamdt_key.is_empty() { Some(SteamDTClient::new(steamdt_key)) } else { None };
    let existing: HashMap<String, ItemSnapshotRow> = db::fetch_all_items_with_snapshots()
        .unwrap_or_default()
        .into_iter()
        .map(|r| (r.market_hash_name.clone(), r))
        .collect();
    let candles_map = db::fetch_candles_grouped(90).unwrap_or_default();

    let mut ranked: Vec<(f64, i64, usize)> = quotes
        .iter()
        .enumerate()
        .filter_map(|(idx, q)| {
            let mhn = q.market_hash_name.as_str();
            let cn = q.name_cn.as_str();
            if mhn.contains("Souvenir") || cn.contains("纪念品")
                || mhn.contains("(Battle-Scarred)") || mhn.contains("(Well-Worn)")
                || mhn.starts_with("Sticker |") || mhn.contains("Graffiti")
                || mhn.contains("Patch |") || mhn.contains("Sticker Capsule") || mhn.contains("Autograph")
            {
                return None;
            }
            let buys = [q.uuyp_sell_price, q.buff_sell_price, q.c5_sell_price, q.eco_sell_price];
            let best = buys.into_iter().flatten().filter(|&p| p >= 12.0).reduce(f64::min)?;
            let tp = q.uuyp_sell_num.unwrap_or(0) + q.buff_sell_num.unwrap_or(0) + q.c5_sell_num.unwrap_or(0);
            if tp < 80 {
                return None;
            }
            let r = calc_knife_ratio(Some(best), q.steam_sell_price)?;
            if (0.45..=0.90).contains(&r) { Some((r, -tp, idx)) } else { None }
        })
        .collect();
    ranked.sort_by(|a, b| a.0.total_cmp(&b.0).then_with(|| a.1.cmp(&b.1)));

    let mut enriched = 0;
    for (_, _, idx) in ranked {
        if enriched >= limit {
            break;
        }
        let q = &mut quotes[idx];
        let ex = existing.get(&q.market_hash_name);
        let ex_candles = candles_map.get(&q.market_hash_name);
        let has_img = ex.and_then(|r| r.image_url.as_deref()).map(|s| !s.is_empty()).unwrap_or(false)
            || q.image_url.as_deref().map(|s| !s.is_empty()).unwrap_or(false);
        let has_hist = ex_candles.map(|v| v.len() >= 15).unwrap_or(false);
        let has_avg7 = ex.and_then(|r| r.steam_avg_7d).map(|v| v > 0.0).unwrap_or(false)
            || q.steam_avg_7d.map(|v| v > 0.0).unwrap_or(false);
        let has_ohlc = ex_candles
            .map(|v| v.iter().rev().take(14).any(|c| c.steam_low.map(|l| l > 0.0).unwrap_or(false)))
            .unwrap_or(false);
        if has_img && has_hist && has_avg7 && has_ohlc {
            if let Some(r) = ex {
                q.csqaq_good_id = q.csqaq_good_id.or(r.csqaq_good_id);
                if q.image_url.is_none() {
                    q.image_url = r.image_url.clone();
                }
            }
            continue;
        }

        let mut did_any = false;
        if let Some(sp) = &sdt {
            if !has_avg7 || !has_hist || !has_ohlc {
                let (sa, ba, ua, ca) = sp.fetch_avg_prices_parsed(&q.market_hash_name).await;
                if sa.is_some() || ba.is_some() || ua.is_some() || ca.is_some() {
                    q.steam_avg_7d = sa;
                    q.buff_avg_7d = ba;
                    q.uuyp_avg_7d = ua;
                    q.c5_avg_7d = ca;
                    did_any = true;
                }
                let kls = sp.fetch_item_klines_multi(&q.market_hash_name, 90).await;
                if !kls.is_empty() {
                    q.candles = kls;
                    did_any = true;
                }
            }
        }
        if let Some(cq) = &client {
            if !has_img || q.steam_buy_price.is_none() || q.steam_turnover_24h.is_none() {
                let gid = match ex.and_then(|r| r.csqaq_good_id).or(q.csqaq_good_id) {
                    Some(g) => Some(g),
                    None => cq.resolve_good_id(&q.market_hash_name, &q.name_cn).await,
                };
                if let Some(good_id) = gid {
                    if let Some(mut detail) = cq.fetch_good_detail(good_id).await {
                        if q.candles.is_empty() && !has_hist {
                            detail.candles = cq.fetch_history_multi(good_id, 90).await;
                        }
                        merge_quote(q, detail);
                        did_any = true;
                    }
                }
            }
        }
        if did_any {
            enriched += 1;
        }
    }
    enriched
}

pub async fn sync_market_data(jitter: bool, enrich_limit: usize, allow_extend_pages: bool) -> Value {
    let settings = db::get_all_settings();
    let mode = settings.get("provider_mode").cloned().unwrap_or_else(|| "demo".to_string());
    let csqaq_token = settings.get("csqaq_token").cloned().unwrap_or_default().trim().to_string();
    let steamdt_key = settings.get("steamdt_api_key").cloned().unwrap_or_default().trim().to_string();
    let now = utc_now_iso();

    let catalog_target = parse_int_setting(&settings, "catalog_target_items", 2000, 100, 5000);
    let batch_size = parse_int_setting(&settings, "sync_batch_size", 500, 100, 500);
    let base_pages = ((catalog_target + batch_size - 1) / batch_size).max(1);
    let max_pages_cap = base_pages + 3;
    let stored_pages = parse_int_setting(&settings, "total_sync_pages", base_pages, base_pages, max_pages_cap);
    let raw_cursor = parse_int_setting(&settings, "csqaq_page_cursor", 1, 1, 1000);
    let pre_cached = db::count_items();

    let (mut current_page, mut total_pages) = if allow_extend_pages {
        let cp = if (1..=max_pages_cap).contains(&raw_cursor) { raw_cursor } else { 1 };
        let tp = if pre_cached >= catalog_target { stored_pages.max(cp) } else { base_pages.max(cp) };
        (cp, tp)
    } else {
        let tp = if pre_cached >= catalog_target { stored_pages } else { base_pages };
        let cp = if (1..=tp).contains(&raw_cursor) { raw_cursor } else { 1 };
        (cp, tp)
    };
    let mut next_page = current_page;
    let steamdt_cursor = parse_int_setting(&settings, "steamdt_batch_cursor", 0, 0, 1_000_000);
    let mut next_steamdt_cursor = steamdt_cursor;

    let mut quotes: Vec<MarketItemQuote> = Vec::new();
    let mut enriched = 0usize;
    let mut steamdt_note = String::new();
    let mut used_rolling = false;

    let run_res: Result<(), String> = async {
        match mode.as_str() {
            "demo" => {
                quotes = generate_demo_quotes(jitter);
            }
            "csqaq" => {
                quotes = fetch_csqaq_rolling_batch(&csqaq_token, current_page, batch_size).await;
                if quotes.is_empty() && current_page > 1 {
                    current_page = 1;
                    quotes = fetch_csqaq_rolling_batch(&csqaq_token, 1, batch_size).await;
                }
                next_page = if current_page >= total_pages { 1 } else { current_page + 1 };
                used_rolling = true;
                if !quotes.is_empty() {
                    enriched = enrich_quotes_with_csqaq(&mut quotes, &csqaq_token, &steamdt_key, enrich_limit).await;
                }
            }
            "steamdt" => {
                let db_total = db::count_items();
                let (slice, pool) = if db_total >= 100 {
                    db::fetch_steamdt_rotation_slice(steamdt_cursor, 100)
                } else {
                    (Vec::new(), db_total)
                };
                let client = SteamDTClient::new(&steamdt_key);
                quotes = client.fetch_quotes(if slice.is_empty() { None } else { Some(&slice) }).await?;
                if !quotes.is_empty() {
                    enriched = enrich_quotes_with_csqaq(&mut quotes, &csqaq_token, &steamdt_key, enrich_limit).await;
                }
                let step = if !slice.is_empty() { slice.len() as i64 } else { quotes.len() as i64 };
                if pool > 0 {
                    next_steamdt_cursor = (steamdt_cursor + step.max(1)) % pool;
                }
            }
            "hybrid" => {
                if steamdt_key.is_empty() && csqaq_token.is_empty() {
                    return Err("混合模式至少需要配置 CSQAQ ApiToken 或 SteamDT API_KEY".to_string());
                }
                let mut by_hash: HashMap<String, MarketItemQuote> = HashMap::new();
                if !csqaq_token.is_empty() {
                    let mut bq = fetch_csqaq_rolling_batch(&csqaq_token, current_page, batch_size).await;
                    if bq.is_empty() && current_page > 1 {
                        current_page = 1;
                        bq = fetch_csqaq_rolling_batch(&csqaq_token, 1, batch_size).await;
                    }
                    for q in bq {
                        by_hash.insert(q.market_hash_name.clone(), q);
                    }
                    next_page = if current_page >= total_pages { 1 } else { current_page + 1 };
                    used_rolling = true;
                }
                if !steamdt_key.is_empty() {
                    let db_total = db::count_items();
                    let (slice, pool) = if db_total >= 100 {
                        db::fetch_steamdt_rotation_slice(steamdt_cursor, 100)
                    } else {
                        (Vec::new(), db_total)
                    };
                    let client = SteamDTClient::new(&steamdt_key);
                    match client.fetch_quotes(if slice.is_empty() { None } else { Some(&slice) }).await {
                        Ok(sdt_q) => {
                            let sdt_len = sdt_q.len() as i64;
                            for sq in sdt_q {
                                if let Some(existing) = by_hash.get_mut(&sq.market_hash_name) {
                                    merge_quote(existing, sq);
                                } else {
                                    by_hash.insert(sq.market_hash_name.clone(), sq);
                                }
                            }
                            let step = if !slice.is_empty() { slice.len() as i64 } else { sdt_len };
                            let denom = pool.max(by_hash.len() as i64).max(1);
                            next_steamdt_cursor = (steamdt_cursor + step.max(1)) % denom;
                        }
                        Err(e) if e.starts_with("RATE_LIMIT:") => {
                            let msg = e.trim_start_matches("RATE_LIMIT:");
                            if !by_hash.is_empty() {
                                steamdt_note = "（SteamDT 冷却中，已优先完成本批 CSQAQ 缓存）".to_string();
                            } else if db::count_items() > 0 {
                                let _ = db::update_settings(&[
                                    ("last_sync_at", &now),
                                    ("last_sync_status", "ok"),
                                    ("last_sync_message", msg),
                                ]);
                                return Ok(());
                            } else {
                                return Err(msg.to_string());
                            }
                        }
                        Err(e) => return Err(e),
                    }
                }
                quotes = by_hash.into_values().collect();
                if (!csqaq_token.is_empty() || !steamdt_key.is_empty()) && !quotes.is_empty() {
                    enriched = enrich_quotes_with_csqaq(&mut quotes, &csqaq_token, &steamdt_key, enrich_limit).await;
                }
            }
            _ => {
                quotes = generate_demo_quotes(jitter);
            }
        }
        Ok(())
    }
    .await;

    if let Err(err) = run_res {
        let _ = db::update_settings(&[
            ("last_sync_at", &now),
            ("last_sync_status", "error"),
            ("last_sync_message", &err),
        ]);
        return json!({"ok": false, "mode": mode, "synced_count": 0, "message": err});
    }

    if mode != "demo" && !quotes.is_empty() {
        let _ = db::clear_demo_market_data();
        refresh_macro_market_snapshot(&steamdt_key, &csqaq_token).await;
    }
    let count = persist_quotes(&quotes);
    let cached_total = db::count_items();

    if used_rolling {
        if allow_extend_pages && cached_total < catalog_target && current_page < max_pages_cap && count > 0 {
            next_page = current_page + 1;
            total_pages = total_pages.max(next_page);
        } else {
            if cached_total >= catalog_target {
                total_pages = total_pages.max(current_page);
            }
            next_page = if current_page >= total_pages { 1 } else { current_page + 1 };
        }
    }

    let msg = if used_rolling {
        let kline = if enriched > 0 { format!("；已补全 {enriched} 件 90 日 K 线") } else { String::new() };
        format!("第 {current_page}/{total_pages} 批已缓存在本地：本次写入 {count} 件，累计 {cached_total} 件{kline}{steamdt_note}")
    } else {
        format!("同步完成：写入 {count} 件，累计缓存 {cached_total} 件{steamdt_note}")
    };

    let np_s = next_page.to_string();
    let cp_s = current_page.to_string();
    let tp_s = total_pages.to_string();
    let sc_s = next_steamdt_cursor.to_string();
    let mut updates = vec![
        ("last_sync_at", now.as_str()),
        ("last_sync_status", "ok"),
        ("steamdt_batch_cursor", sc_s.as_str()),
        ("total_sync_pages", tp_s.as_str()),
        ("last_sync_message", msg.as_str()),
    ];
    if used_rolling {
        updates.push(("csqaq_page_cursor", np_s.as_str()));
        updates.push(("last_synced_page", cp_s.as_str()));
    }
    let _ = db::update_settings(&updates);

    json!({
        "ok": true,
        "mode": mode,
        "synced_count": count,
        "cached_total": cached_total,
        "message": msg,
    })
}

#[allow(dead_code)]
pub fn format_date_offset(date_str: &str, days: i64) -> Option<String> {
    NaiveDate::parse_from_str(date_str, "%Y-%m-%d")
        .ok()
        .map(|d| (d + chrono::Duration::days(days)).format("%Y-%m-%d").to_string())
}
