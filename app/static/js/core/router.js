/** URL query synchronization for tabs and key filters. */

export const VALID_TABS = new Set(["smart", "recommendations", "alerts", "holdings", "backtest", "settings"]);

export function readQueryState() {
  const qs = new URLSearchParams(window.location.search);
  const tabRaw = qs.get("tab") || "smart";
  const tab = VALID_TABS.has(tabRaw) ? tabRaw : "smart";
  const goal = qs.get("goal") || null;
  const maxRatio = qs.get("max_ratio") ? Number(qs.get("max_ratio")) : null;
  const budget = qs.get("budget") ? Number(qs.get("budget")) : null;
  const platform = qs.get("platform") || null;
  const page = qs.get("page") ? Math.max(1, Number(qs.get("page")) || 1) : 1;
  return { tab, goal, maxRatio, budget, platform, page };
}

export function writeQueryState(patch, replace = true) {
  const qs = new URLSearchParams(window.location.search);
  for (const [key, val] of Object.entries(patch)) {
    if (val === null || val === undefined || val === "") {
      qs.delete(key);
    } else {
      qs.set(key, String(val));
    }
  }
  const next = `${window.location.pathname}${qs.toString() ? `?${qs.toString()}` : ""}`;
  if (replace) {
    window.history.replaceState(null, "", next);
  } else {
    window.history.pushState(null, "", next);
  }
}
