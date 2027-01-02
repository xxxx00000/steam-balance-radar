/** Settings view — theme, providers, IP whitelist bind, sync targets, webhook & desktop tray. */

import { apiFetch } from "../core/api.js";
import { setState } from "../core/store.js";
import { applyTheme, getThemePref } from "../core/theme.js";
import { showToast } from "../components/toast.js";

export async function loadSettings(callbacks = {}) {
  try {
    const res = await apiFetch("/api/settings");
    const st = res.settings || res;
    setState({ lastSettings: st });

    const setVal = (id, v) => {
      const el = document.getElementById(id);
      if (el && v !== undefined && v !== null) el.value = String(v);
    };
    const setChk = (id, v) => {
      const el = document.getElementById(id);
      if (el) el.checked = Boolean(v);
    };

    setVal("settingThemePref", getThemePref());
    setVal("settingProviderMode", st.provider_mode || "demo");
    setVal("settingPollMinutes", st.poll_interval_minutes ?? 15);
    setVal("settingCatalogTarget", st.catalog_target_items ?? 2000);
    setVal("settingSyncBatchSize", st.sync_batch_size ?? 500);
    setVal("settingHistoryTarget", st.history_target_items ?? 300);
    setVal("settingWebhookUrl", st.webhook_url || "");
    setChk("settingHistoryAutoEnrich", st.history_auto_enrich !== false);
    setChk("settingAutoStart", Boolean(st.auto_start));
    setChk("settingMinimizeToTray", st.minimize_to_tray !== false);

    const cMask = document.getElementById("csqaqMaskHint");
    const sMask = document.getElementById("steamdtMaskHint");
    const ipEl = document.getElementById("csqaqIpStatusText");
    if (cMask) cMask.textContent = st.has_csqaq_token ? `已保存：${st.csqaq_token_masked}` : "未配置";
    if (sMask) sMask.textContent = st.has_steamdt_api_key ? `已保存：${st.steamdt_api_key_masked}` : "未配置";
    if (ipEl) ipEl.textContent = st.csqaq_ip_status || "未绑定（若报 401 请点刷新 IP 白名单）";

    callbacks.onSyncSummary?.(st);
  } catch (err) {
    showToast(`设置加载失败：${err.message}`, "danger");
  }
}

export async function saveSettings(callbacks = {}) {
  const payload = {
    provider_mode: document.getElementById("settingProviderMode")?.value,
    poll_interval_minutes: Number(document.getElementById("settingPollMinutes")?.value || 15),
    catalog_target_items: Number(document.getElementById("settingCatalogTarget")?.value || 2000),
    sync_batch_size: Number(document.getElementById("settingSyncBatchSize")?.value || 500),
    history_target_items: Number(document.getElementById("settingHistoryTarget")?.value || 300),
    webhook_url: document.getElementById("settingWebhookUrl")?.value || "",
    history_auto_enrich: Boolean(document.getElementById("settingHistoryAutoEnrich")?.checked),
    auto_start: Boolean(document.getElementById("settingAutoStart")?.checked),
    minimize_to_tray: Boolean(document.getElementById("settingMinimizeToTray")?.checked),
  };
  const cTok = document.getElementById("settingCsqaqToken")?.value?.trim();
  const sKey = document.getElementById("settingSteamdtKey")?.value?.trim();
  if (cTok) payload.csqaq_token = cTok;
  if (sKey) payload.steamdt_api_key = sKey;

  try {
    await apiFetch("/api/settings", { method: "PUT", body: payload });
    if (cTok) document.getElementById("settingCsqaqToken").value = "";
    if (sKey) document.getElementById("settingSteamdtKey").value = "";
    showToast("设置已保存", "good");
    await loadSettings(callbacks);
  } catch (err) {
    showToast(`保存失败：${err.message}`, "danger");
  }
}

export function bindSettingsEvents(callbacks = {}) {
  document.getElementById("settingThemePref")?.addEventListener("change", (e) => {
    applyTheme(e.target.value, true);
  });

  document.getElementById("settingsForm")?.addEventListener("submit", (e) => {
    e.preventDefault();
    saveSettings(callbacks);
  });

  document.getElementById("btnTestCsqaq")?.addEventListener("click", async () => {
    const token = document.getElementById("settingCsqaqToken")?.value?.trim() || "";
    try {
      const res = await apiFetch("/api/settings/test-provider", {
        method: "POST",
        body: { provider: "csqaq", token },
      });
      showToast(res.message || (res.ok ? "CSQAQ 连接成功" : "CSQAQ 连接失败"), res.ok ? "good" : "danger");
    } catch (err) {
      showToast(`测试失败：${err.message}`, "danger");
    }
  });

  document.getElementById("btnTestSteamdt")?.addEventListener("click", async () => {
    const token = document.getElementById("settingSteamdtKey")?.value?.trim() || "";
    try {
      const res = await apiFetch("/api/settings/test-provider", {
        method: "POST",
        body: { provider: "steamdt", token },
      });
      showToast(res.message || (res.ok ? "SteamDT 连接成功" : "SteamDT 连接失败"), res.ok ? "good" : "danger");
    } catch (err) {
      showToast(`测试失败：${err.message}`, "danger");
    }
  });

  document.getElementById("btnBindCsqaqIp")?.addEventListener("click", async () => {
    const btn = document.getElementById("btnBindCsqaqIp");
    if (btn) btn.disabled = true;
    try {
      const res = await apiFetch("/api/settings/bind-csqaq-ip", { method: "POST" });
      showToast(res.message || "IP 白名单已刷新", res.ok ? "good" : "danger");
      loadSettings(callbacks);
    } catch (err) {
      showToast(`绑定失败：${err.message}`, "danger");
    } finally {
      if (btn) btn.disabled = false;
    }
  });

  document.getElementById("btnSettingsSync")?.addEventListener("click", () => callbacks.onManualSync?.());
}
