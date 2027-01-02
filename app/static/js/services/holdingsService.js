/** Headless Holdings T+7 Cooldown Ledger service (zero DOM access). */

import { apiFetch } from "../core/api.js";
import { setLoading, setState } from "../core/store.js";

export async function fetchHoldings() {
  setLoading("holdings", true);
  try {
    const res = await apiFetch("/api/holdings");
    const holdings = res.holdings || [];
    const summary = res.summary || {};
    setState({ lastHoldings: holdings, holdingsSummary: summary });
    return { holdings, summary };
  } finally {
    setLoading("holdings", false);
  }
}

export async function createHolding(payload) {
  return await apiFetch("/api/holdings", { method: "POST", body: payload });
}

export async function updateHolding(id, payload) {
  return await apiFetch(`/api/holdings/${id}`, { method: "PATCH", body: payload });
}

export async function sellHolding(id, payload) {
  return await apiFetch(`/api/holdings/${id}/sell`, { method: "POST", body: payload });
}

export async function deleteHolding(id) {
  return await apiFetch(`/api/holdings/${id}`, { method: "DELETE" });
}
