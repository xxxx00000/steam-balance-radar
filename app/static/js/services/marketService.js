/** Headless Market & Recommendation service (zero DOM access). */

import { apiFetch } from "../core/api.js";
import { getState, setLoading, setState } from "../core/store.js";

export async function fetchSmartPicks() {
  const s = getState();
  setLoading("smart", true);
  try {
    const qs = new URLSearchParams({
      budget: String(s.budget),
      goal: s.goal,
      platform: s.platform,
      max_ratio: s.maxRatio.toFixed(2),
      include_cheap_cases: String(Boolean(s.includeCheapCases)),
    });
    const res = await apiFetch(`/api/market/smart-picks?${qs.toString()}`, { abortKey: "smart" });
    const picks = res.picks || [];
    const nearMiss = res.near_miss_picks || [];
    setState({
      lastSmartPicks: [...picks, ...nearMiss],
      smartMeta: {
        thermometer: res.market_thermometer || {},
        tierCounts: res.discount_tier_counts || [],
        budgetPlan: res.budget_plan || null,
        nearMissPicks: nearMiss,
      },
      ...(res.sync_summary ? { syncSummary: res.sync_summary } : {}),
    });
    return { ...res, picks, near_miss_picks: nearMiss };
  } finally {
    setLoading("smart", false);
  }
}

export async function fetchMarketPage(filters = {}) {
  const s = getState();
  setLoading("market", true);
  try {
    const p = new URLSearchParams();
    p.set("page", String(s.marketPage));
    p.set("page_size", String(s.marketPageSize));
    p.set("sort_by", s.marketSortBy);
    p.set("sort_dir", s.marketSortDir);
    if (filters.platform) p.set("platform", filters.platform);
    if (filters.min_price) p.set("min_price", filters.min_price);
    if (filters.max_price) p.set("max_price", filters.max_price);
    if (filters.max_ratio) p.set("max_ratio", filters.max_ratio);
    if (filters.min_liquidity_tier) p.set("min_liquidity_tier", filters.min_liquidity_tier);
    if (filters.min_volume) p.set("min_volume", filters.min_volume);
    if (filters.search) p.set("search", filters.search);
    if (filters.hide_high_risk) p.set("hide_high_risk", "true");

    const res = await apiFetch(`/api/market/recommendations?${p.toString()}`, { abortKey: "market" });
    const items = res.items || [];
    setState({
      lastMarketItems: items,
      marketPagination: res.pagination || { page: s.marketPage, total_pages: 1, total: items.length },
      ...(res.sync_summary ? { syncSummary: res.sync_summary } : {}),
    });
    return res;
  } finally {
    setLoading("market", false);
  }
}

export async function fetchWarmCatalogOptions(pageSize = 60) {
  const res = await apiFetch(`/api/market/recommendations?page=1&page_size=${pageSize}`);
  return res.items || [];
}

export async function fetchItemDetail(marketHashName) {
  const res = await apiFetch(`/api/market/items/${encodeURIComponent(marketHashName)}`);
  setState({
    detailItem: res.item || null,
    detailCandles: res.candles || [],
  });
  return res;
}

export async function verifyItemSteam(marketHashName) {
  const res = await apiFetch(`/api/market/items/${encodeURIComponent(marketHashName)}/verify-steam`, {
    method: "POST",
  });
  const current = getState();
  setState({
    detailItem: res.item || current.detailItem,
    detailCandles: res.candles || current.detailCandles,
  });
  return res;
}

export async function triggerManualSync() {
  setLoading("sync", true);
  try {
    return await apiFetch("/api/settings/sync", { method: "POST" });
  } finally {
    setLoading("sync", false);
  }
}
