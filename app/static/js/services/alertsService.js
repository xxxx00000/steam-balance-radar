/** Headless Price Alerts service (zero DOM access). */

import { apiFetch } from "../core/api.js";
import { setLoading, setState } from "../core/store.js";

export async function fetchAlerts(eventLimit = 80) {
  setLoading("alerts", true);
  try {
    const [rulesRes, eventsRes] = await Promise.all([
      apiFetch("/api/alerts/rules"),
      apiFetch(`/api/alerts/events?limit=${eventLimit}`),
    ]);
    const rules = rulesRes.rules || [];
    const events = eventsRes.events || [];
    const unread = Number(eventsRes.unread_count || 0);
    setState({
      alertRules: rules,
      alertEvents: events,
      unreadAlerts: unread,
    });
    return { rules, events, unread_count: unread };
  } finally {
    setLoading("alerts", false);
  }
}

export async function createAlertRule(payload) {
  return await apiFetch("/api/alerts/rules", { method: "POST", body: payload });
}

export async function toggleAlertRule(id, enabled) {
  return await apiFetch(`/api/alerts/rules/${id}`, { method: "PATCH", body: { enabled: Boolean(enabled) } });
}

export async function deleteAlertRule(id) {
  return await apiFetch(`/api/alerts/rules/${id}`, { method: "DELETE" });
}

export async function evaluateAlerts() {
  return await apiFetch("/api/alerts/evaluate", { method: "POST" });
}

export async function markAllAlertsRead() {
  return await apiFetch("/api/alerts/events/read-all", { method: "POST" });
}
