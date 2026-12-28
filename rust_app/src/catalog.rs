use crate::config::round2;
use chrono::{Duration, Utc};
use rand::{Rng, SeedableRng};
use serde::Deserialize;

#[derive(Debug, Clone, Deserialize)]
pub struct CatalogEntry {
    pub market_hash_name: String,
    pub name_cn: String,
    pub category: String,
    pub rarity: String,
    pub base_steam: f64,
    pub uuyp_ratio: f64,
    pub eco_ratio: f64,
    pub buff_ratio: f64,
    pub steam_spread: f64,
    pub base_vol: i64,
    pub profile: String,
}

#[derive(Debug, Clone)]
pub struct HistoryPoint {
    pub candle_date: String,
    pub steam_price: Option<f64>,
    pub steam_high: Option<f64>,
    pub steam_low: Option<f64>,
    pub uuyp_price: Option<f64>,
    pub eco_price: Option<f64>,
    pub buff_price: Option<f64>,
    pub c5_price: Option<f64>,
    pub volume: Option<i64>,
}

#[derive(Debug, Clone)]
pub struct MarketItemQuote {
    pub market_hash_name: String,
    pub name_cn: String,
    pub category: String,
    pub rarity: String,
    pub csqaq_good_id: Option<i64>,
    pub uuyp_id: Option<String>,
    pub buff_id: Option<String>,
    pub c5_id: Option<String>,
    pub image_url: Option<String>,
    pub steam_sell_price: Option<f64>,
    pub steam_buy_price: Option<f64>,
    pub steam_volume_24h: i64,
    pub steam_turnover_24h: Option<i64>,
    pub steam_buy_num: Option<i64>,
    pub steam_sell_num: Option<i64>,
    pub steam_avg_7d: Option<f64>,
    pub buff_avg_7d: Option<f64>,
    pub uuyp_avg_7d: Option<f64>,
    pub c5_avg_7d: Option<f64>,
    pub uuyp_sell_price: Option<f64>,
    pub uuyp_buy_price: Option<f64>,
    pub uuyp_sell_num: Option<i64>,
    pub eco_sell_price: Option<f64>,
    pub eco_sell_num: Option<i64>,
    pub buff_sell_price: Option<f64>,
    pub buff_sell_num: Option<i64>,
    pub c5_sell_price: Option<f64>,
    pub c5_sell_num: Option<i64>,
    pub change_1d_hint: Option<f64>,
    pub change_7d_hint: Option<f64>,
    pub change_30d_hint: Option<f64>,
    pub source: String,
    pub candles: Vec<HistoryPoint>,
}

impl MarketItemQuote {
    pub fn empty(market_hash_name: String, name_cn: String, source: &str) -> Self {
        Self {
            market_hash_name,
            name_cn,
            category: String::new(),
            rarity: String::new(),
            csqaq_good_id: None,
            uuyp_id: None,
            buff_id: None,
            c5_id: None,
            image_url: None,
            steam_sell_price: None,
            steam_buy_price: None,
            steam_volume_24h: 0,
            steam_turnover_24h: None,
            steam_buy_num: None,
            steam_sell_num: None,
            steam_avg_7d: None,
            buff_avg_7d: None,
            uuyp_avg_7d: None,
            c5_avg_7d: None,
            uuyp_sell_price: None,
            uuyp_buy_price: None,
            uuyp_sell_num: None,
            eco_sell_price: None,
            eco_sell_num: None,
            buff_sell_price: None,
            buff_sell_num: None,
            c5_sell_price: None,
            c5_sell_num: None,
            change_1d_hint: None,
            change_7d_hint: None,
            change_30d_hint: None,
            source: source.to_string(),
            candles: Vec::new(),
        }
    }
}

pub fn load_curated_catalog() -> Vec<CatalogEntry> {
    serde_json::from_str(include_str!("catalog.json")).unwrap_or_default()
}

pub fn generate_demo_quotes(jitter: bool) -> Vec<MarketItemQuote> {
    let catalog = load_curated_catalog();
    let days = 30usize;
    let today = Utc::now().date_naive();
    let mut quotes = Vec::with_capacity(catalog.len());

    for (idx, spec) in catalog.iter().enumerate() {
        let mut seed_val = 202612u64 + (idx as u64) * 31;
        for b in spec.market_hash_name.bytes() {
            seed_val = seed_val.wrapping_mul(131).wrapping_add(b as u64);
        }
        let mut rng = rand::rngs::StdRng::seed_from_u64(seed_val);
        let mut candles = Vec::with_capacity(days);

        for i in 0..days {
            let d = today - Duration::days((days - 1 - i) as i64);
            let t = i as f64 / ((days - 1) as f64);
            let noise = rng.gen_range(-0.006..0.006);
            let mut factor = match spec.profile.as_str() {
                "steady_gem" => 1.0 + (i as f64 * 0.45).sin() * 0.008 + noise * 0.7,
                "mild_uptrend" => 0.96 + 0.06 * t + (i as f64 * 0.35).sin() * 0.009 + noise,
                "low_dip_rebound" => {
                    if i < 20 {
                        1.03 - 0.06 * (i as f64 / 20.0) + noise
                    } else {
                        0.97 + 0.015 * ((i - 20) as f64 / 9.0) + noise * 0.7
                    }
                }
                "overheated_spike" => {
                    if i < 26 {
                        0.96 + 0.02 * t + noise
                    } else {
                        1.04 + 0.045 * (i - 25) as f64
                    }
                }
                "steep_downtrend" => 1.18 - 0.22 * t + noise,
                "high_volatility" => {
                    let spike = if i % 4 == 0 {
                        0.11
                    } else if i % 4 == 2 {
                        -0.09
                    } else {
                        0.0
                    };
                    1.0 + spike + rng.gen_range(-0.06..0.06)
                }
                "illiquid_trap" => 1.0 + (i as f64 * 0.8).sin() * 0.07 + rng.gen_range(-0.04..0.04),
                _ => 1.0 + noise,
            };
            if jitter && i == days - 1 {
                factor *= rand::thread_rng().gen_range(0.988..1.012);
            }
            let sp = round2((spec.base_steam * factor).max(0.5));
            let up = round2((sp * spec.uuyp_ratio * (1.0 + rng.gen_range(-0.005..0.005))).max(0.3));
            let ep = round2((sp * spec.eco_ratio * (1.0 + rng.gen_range(-0.005..0.005))).max(0.3));
            let bp = round2((sp * spec.buff_ratio * (1.0 + rng.gen_range(-0.005..0.005))).max(0.3));
            let vol = ((spec.base_vol as f64) * rng.gen_range(0.82..1.18)).round() as i64;
            candles.push(HistoryPoint {
                candle_date: d.format("%Y-%m-%d").to_string(),
                steam_price: Some(sp),
                steam_high: Some(round2(sp * 1.012)),
                steam_low: Some(round2((sp * 0.988).max(0.3))),
                uuyp_price: Some(up),
                eco_price: Some(ep),
                buff_price: Some(bp),
                c5_price: Some(round2(up * 1.005)),
                volume: Some(vol.max(5)),
            });
        }

        let latest = candles.last().unwrap();
        let steam_sell = latest.steam_price.unwrap_or(spec.base_steam);
        let steam_buy = round2((steam_sell * (1.0 - spec.steam_spread)).max(0.1));
        let mut q = MarketItemQuote::empty(
            spec.market_hash_name.clone(),
            spec.name_cn.clone(),
            "demo",
        );
        q.category = spec.category.clone();
        q.rarity = spec.rarity.clone();
        q.steam_sell_price = Some(steam_sell);
        q.steam_buy_price = Some(steam_buy);
        q.steam_volume_24h = latest.volume.unwrap_or(spec.base_vol);
        q.steam_buy_num = Some((spec.base_vol as f64 * 0.8).round().max(10.0) as i64);
        q.steam_sell_num = Some((spec.base_vol as f64 * 0.6).round().max(10.0) as i64);
        q.uuyp_sell_price = latest.uuyp_price;
        q.uuyp_buy_price = Some(round2(latest.uuyp_price.unwrap_or(steam_sell * 0.6) * 0.94));
        q.uuyp_sell_num = Some((spec.base_vol as f64 * 0.35).round().max(8.0) as i64);
        q.eco_sell_price = latest.eco_price;
        q.eco_sell_num = Some((spec.base_vol as f64 * 0.18).round().max(5.0) as i64);
        q.buff_sell_price = latest.buff_price;
        q.buff_sell_num = Some((spec.base_vol as f64 * 0.45).round().max(10.0) as i64);
        q.c5_sell_price = Some(round2(latest.uuyp_price.unwrap_or(steam_sell * 0.6) * 1.005));
        q.c5_sell_num = Some((spec.base_vol as f64 * 0.25).round().max(5.0) as i64);
        q.candles = candles;
        quotes.push(q);
    }

    quotes
}
