use crate::config::round4;
use crate::db::ItemSnapshotRow;
use chrono::{DateTime, NaiveDateTime, Utc};

pub fn tier_rank(tier: &str) -> i32 {
    match tier {
        "S" => 4,
        "A" => 3,
        "B" => 2,
        "C" => 1,
        _ => 0,
    }
}

pub fn platform_label(plat: &str) -> &'static str {
    match plat {
        "uuyp" => "悠悠有品",
        "eco" => "ECO",
        "buff" => "BUFF",
        "c5" => "C5",
        _ => "--",
    }
}

pub fn is_high_risk_tag(tag: &str) -> bool {
    matches!(
        tag,
        "纪念品冷门风险"
            | "高磨损低流通"
            | "冷门杂项慢周转"
            | "崭新卡磨损溢价陷阱"
            | "高价饰品Steam成交慢"
            | "Steam实测低成交"
            | "低流动性"
            | "买卖价差大"
            | "Steam倒挂异常价"
            | "缺少Steam求购价"
            | "跨平台异常低价"
            | "持续阴跌"
            | "第三方急跌滞后风险"
            | "单日异动风险"
            | "Steam短期虚高"
            | "高位偏贵"
            | "短线暴涨防回落"
            | "高波动风险"
            | "低价分币税损耗"
    )
}

#[inline]
pub fn clamp(val: f64, lo: f64, hi: f64) -> f64 {
    val.max(lo).min(hi)
}

pub fn quantile(sorted_vals: &[f64], q: f64) -> f64 {
    if sorted_vals.is_empty() {
        return 0.0;
    }
    let pos = q.clamp(0.0, 1.0) * (sorted_vals.len() - 1) as f64;
    let lo = pos.floor() as usize;
    let hi = pos.ceil() as usize;
    if lo == hi {
        sorted_vals[lo]
    } else {
        sorted_vals[lo] * (hi as f64 - pos) + sorted_vals[hi] * (pos - lo as f64)
    }
}

pub fn max_drawdown_pct(vals: &[f64]) -> f64 {
    if vals.is_empty() {
        return 0.0;
    }
    let mut peak = vals[0];
    let mut max_dd = 0.0_f64;
    for &p in vals {
        if p > peak {
            peak = p;
        }
        if peak > 0.0 {
            let dd = (peak - p) / peak;
            if dd > max_dd {
                max_dd = dd;
            }
        }
    }
    max_dd
}

pub fn median_in_place(vals: &mut [f64]) -> f64 {
    if vals.is_empty() {
        return 0.0;
    }
    vals.sort_by(|a, b| a.total_cmp(b));
    let n = vals.len();
    if n % 2 == 1 {
        vals[n / 2]
    } else {
        (vals[n / 2 - 1] + vals[n / 2]) / 2.0
    }
}

pub fn calc_cv(values: &[f64]) -> f64 {
    let clean: Vec<f64> = values.iter().copied().filter(|&v| v > 0.0).collect();
    if clean.len() < 2 {
        return 0.0;
    }
    let n = clean.len() as f64;
    let mean = clean.iter().sum::<f64>() / n;
    if mean <= 0.0 {
        return 0.0;
    }
    let var = clean.iter().map(|x| (x - mean) * (x - mean)).sum::<f64>() / n;
    round4(var.max(0.0).sqrt() / mean)
}

pub fn linear_regression_stats(values: &[f64]) -> (f64, f64) {
    let clean: Vec<f64> = values.iter().copied().filter(|&v| v > 0.0).collect();
    let n = clean.len();
    if n < 2 {
        return (0.0, 0.0);
    }
    let nf = n as f64;
    let mean_y = clean.iter().sum::<f64>() / nf;
    if mean_y <= 0.0 {
        return (0.0, 0.0);
    }
    let mean_x = (nf - 1.0) / 2.0;
    let mut ss_xx = 0.0;
    let mut ss_yy = 0.0;
    let mut ss_xy = 0.0;
    for (i, &y) in clean.iter().enumerate() {
        let dx = i as f64 - mean_x;
        let dy = y - mean_y;
        ss_xx += dx * dx;
        ss_yy += dy * dy;
        ss_xy += dx * dy;
    }
    if ss_xx <= 0.0 || ss_yy <= 1e-12 {
        return (0.0, 0.0);
    }
    let slope = ss_xy / ss_xx;
    let r = ss_xy / (ss_xx * ss_yy).sqrt();
    let r_sq = (r * r).clamp(0.0, 1.0);
    (round4((slope / mean_y) * 100.0), round4(r_sq))
}

fn parse_iso_ts(raw: Option<&str>) -> Option<DateTime<Utc>> {
    let text = raw?.trim();
    if text.is_empty() {
        return None;
    }
    if let Ok(dt) = DateTime::parse_from_rfc3339(text) {
        return Some(dt.with_timezone(&Utc));
    }
    let normalized = text.replace('Z', "");
    NaiveDateTime::parse_from_str(&normalized, "%Y-%m-%dT%H:%M:%S")
        .ok()
        .map(|ndt| DateTime::<Utc>::from_naive_utc_and_offset(ndt, Utc))
}

pub fn is_platform_stale(plat_ts: Option<&str>, snap_ts: Option<&str>, max_age_sec: i64) -> bool {
    if let (Some(p_dt), Some(s_dt)) = (parse_iso_ts(plat_ts), parse_iso_ts(snap_ts)) {
        return (s_dt - p_dt).num_seconds() > max_age_sec;
    }
    false
}

pub fn is_c5_stale(snap: &ItemSnapshotRow) -> bool {
    let Some(c5p) = snap.c5_sell_price else {
        return false;
    };
    if c5p <= 0.0 {
        return false;
    }
    if snap.source.as_deref() == Some("csqaq")
        && snap.c5_updated_at.as_deref().unwrap_or("").is_empty()
    {
        return true;
    }
    is_platform_stale(
        snap.c5_updated_at.as_deref(),
        snap.snapshot_updated_at.as_deref(),
        129_600,
    )
}

pub fn is_valid_fresh_bid(snap: &ItemSnapshotRow, steam_sell: Option<f64>, steam_buy: Option<f64>) -> bool {
    let (Some(ss), Some(sb)) = (steam_sell, steam_buy) else {
        return false;
    };
    if ss <= 0.0 || sb <= 0.0 || sb > ss {
        return false;
    }
    if snap.source.as_deref() == Some("csqaq") {
        if let (Some(bt), Some(st)) = (snap.steam_buy_updated_at.as_deref(), snap.snapshot_updated_at.as_deref()) {
            if !bt.is_empty() && bt == st {
                return true;
            }
        }
    }
    let buy_dt = parse_iso_ts(snap.steam_buy_updated_at.as_deref());
    let sell_dt = parse_iso_ts(
        snap.steam_price_updated_at
            .as_deref()
            .or(snap.snapshot_updated_at.as_deref()),
    );
    if let (Some(b), Some(s)) = (buy_dt, sell_dt) {
        if (s - b).num_seconds().abs() > 21_600 {
            return false;
        }
    }
    if buy_dt.is_none() && snap.steam_price_source.as_deref() == Some("steamdt") && (ss - sb) / ss > 0.14 {
        return false;
    }
    true
}

pub fn is_toxic_structure(mhn: &str, name_cn: &str) -> (bool, bool, bool, bool) {
    let is_souvenir = mhn.contains("Souvenir") || name_cn.contains("纪念品");
    let is_bad_wear = mhn.contains("(Battle-Scarred)")
        || mhn.contains("(Well-Worn)")
        || name_cn.contains("战痕累累")
        || name_cn.contains("破损不堪");
    let is_container = mhn.contains("Case")
        || name_cn.contains("武器箱")
        || mhn.contains("Capsule")
        || name_cn.contains("胶囊");
    let is_misc_junk = mhn.starts_with("Sticker |")
        || name_cn.contains("印花 |")
        || mhn.contains("Sticker Capsule")
        || mhn.contains("Autograph")
        || name_cn.contains("印花胶囊")
        || name_cn.contains("签名胶囊")
        || name_cn.contains("涂鸦箱")
        || mhn.contains("Graffiti")
        || name_cn.contains("涂鸦")
        || mhn.contains("Patch |")
        || name_cn.contains("布章")
        || (mhn.starts_with("Pin") || (name_cn.contains("胸章") && !is_container))
        || (mhn.contains("StatTrak") && (mhn.contains("Music Kit") || name_cn.contains("音乐盒")));
    (is_souvenir, is_bad_wear, is_misc_junk, is_container)
}

