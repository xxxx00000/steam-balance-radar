/** Lightweight UI-agnostic reactive state store for cross-view coordination. */

const state = {
  // Appearance
  uiStyle: "apple",
  themePref: "system",
  effectiveTheme: "light",
  // Navigation & filters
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
  // Domain state
  syncSummary: null,
  lastSmartPicks: [],
  smartMeta: {
    thermometer: {},
    tierCounts: [],
    budgetPlan: null,
    nearMissPicks: [],
  },
  lastMarketItems: [],
  marketPagination: { page: 1, total_pages: 1, total: 0 },
  alertRules: [],
  alertEvents: [],
  unreadAlerts: 0,
  lastHoldings: [],
  holdingsSummary: {},
  testCases: [],
  testCasesSummary: {},
  lastBtCohort: "recommended",
  lastBtData: null,
  lastSettings: null,
  detailItem: null,
  detailCandles: [],
  // Loading flags
  loading: {
    smart: false,
    market: false,
    alerts: false,
    holdings: false,
    backtest: false,
    settings: false,
    sync: false,
  },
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

export function setLoading(key, flag) {
  setState({ loading: { ...state.loading, [key]: Boolean(flag) } });
}

export function subscribe(fn) {
  listeners.add(fn);
  return () => listeners.delete(fn);
}
