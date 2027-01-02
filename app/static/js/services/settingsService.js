/** Headless Settings & Provider Diagnostics service (zero DOM access). */

import { apiFetch } from "../core/api.js";
import { setLoading, setState } from "../core/store.js";

export async function fetchSettings() {
  setLoading("settings", true);
  try {
    const res = await apiFetch("/api/settings");
    const settings = res.settings || res;
    setState({ lastSettings: settings, syncSummary: settings });
    return settings;
  } finally {
    setLoading("settings", false);
  }
}

export async function updateSettings(payload) {
  return await apiFetch("/api/settings", { method: "PUT", body: payload });
}

export async function testProvider(provider, token = "") {
  return await apiFetch("/api/settings/test-provider", {
    method: "POST",
    body: { provider, token },
  });
}

export async function bindCsqaqIp() {
  return await apiFetch("/api/settings/bind-csqaq-ip", { method: "POST" });
}
