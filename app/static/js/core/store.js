/** Lightweight reactive state store for cross-view coordination. */

const state = {
  activeTab: "smart",
  budget: 500,
  goal: "safe",
  maxRatio: 0.80,
  platform: "best",
  includeCheapCases: false,
  marketPage: 1,
  marketPageSize: 50,
  marketSortBy: "total_score",
  marketSortDir: "desc",
  lastSmartPicks: [],
  lastMarketItems: [],
  lastSettings: null,
  lastHoldings: [],
  lastBtCohort: "recommended",
  lastBtData: null,
  detailItem: null,
  detailCandles: [],
};

const listeners = new Set();

export function getState() {
  return state;
}

export function setState(patch) {
  Object.assign(state, patch);
  for (const fn of listeners) {
    try {
      fn(state, patch);
    } catch {
      // Keep other subscribers healthy
    }
  }
}

export function subscribe(fn) {
  listeners.add(fn);
  return () => listeners.delete(fn);
}
