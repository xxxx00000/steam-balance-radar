/** Headless Backtest & 7d Live Case Tracking service (zero DOM access). */

import { apiFetch } from "../core/api.js";
import { getState, setLoading, setState } from "../core/store.js";

export async function fetchTestCases() {
  const res = await apiFetch("/api/backtest/cases");
  const cases = res.cases || [];
  const summary = res.summary || {};
  setState({ testCases: cases, testCasesSummary: summary });
  return { cases, summary };
}

export async function createTestCase(payload) {
  return await apiFetch("/api/backtest/cases", { method: "POST", body: payload });
}

export async function captureTopCases(topN = 3) {
  const s = getState();
  return await apiFetch("/api/backtest/cases/capture-top", {
    method: "POST",
    body: {
      top_n: topN,
      budget: s.budget,
      goal: s.goal,
      platform: s.platform,
      max_ratio: s.maxRatio,
    },
  });
}

export async function settleTestCase(id, verifyLiveSteam = true) {
  return await apiFetch(`/api/backtest/cases/${id}/settle`, {
    method: "POST",
    body: { verify_live_steam: verifyLiveSteam },
  });
}

export async function settleDueCases() {
  return await apiFetch("/api/backtest/cases/settle-due", { method: "POST" });
}

export async function deleteTestCase(id) {
  return await apiFetch(`/api/backtest/cases/${id}`, { method: "DELETE" });
}

export async function runRollingBacktest({ hold_days = 7, goal = "safe", max_success_ratio = 0.80 } = {}) {
  setLoading("backtest", true);
  try {
    const res = await apiFetch("/api/backtest/historical", {
      method: "POST",
      body: { hold_days, goal, max_success_ratio },
    });
    setState({ lastBtData: res });
    return res;
  } finally {
    setLoading("backtest", false);
  }
}

export async function enrichHistory(limit = 15) {
  return await apiFetch("/api/backtest/enrich-history", { method: "POST", body: { limit } });
}
