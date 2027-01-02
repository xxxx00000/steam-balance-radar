/** Application bootstrap, navigation, detail modal, Steam live verify & theme coordination. */

import { apiFetch } from "./core/api.js";
import { escapeHtml, fmtCny, fmtDateTime, fmtRatio, fmtZhe, ratioToneClass } from "./core/format.js";
import { readQueryState, VALID_TABS, writeQueryState } from "./core/router.js";
import { getState, setState } from "./core/store.js";
import { getThemePref, initTheme, onThemeChange, resolveEffectiveTheme, toggleTheme } from "./core/theme.js";
import { renderTrendChart } from "./components/chart.js";
import { iconSvg } from "./components/icons.js";
import { initModalHandlers, openModal } from "./components/modal.js";
import { showToast } from "./components/toast.js";
import { bindAlertEvents, loadAlerts } from "./views/alerts.js";
import { bindBacktestEvents, loadTestCases, runHistoricalBacktest } from "./views/backtest.js";
import { bindHoldingEvents, loadHoldings } from "./views/holdings.js";
import { bindMarketEvents, loadRecommendations } from "./views/market.js";
import { bindSettingsEvents, loadSettings } from "./views/settings.js";
import { bindSmartEvents, loadSmartPicks } from "./views/smart.js";

const TAB_TITLES = {
  smart: "智能推荐",
  recommendations: "全部行情",
  alerts: "价格预警",
  holdings: "冷却账本",
  backtest: "算法验证",
  settings: "偏好设置",
};

function updateThemeButton(effTheme) {
  const btn = document.getElementById("btnThemeToggle");
  if (!btn) return;
  const isDark = effTheme === "dark";
  btn.innerHTML = iconSvg(isDark ? "sun" : "moon");
  btn.setAttribute("aria-label", isDark ? "切换浅色主题" : "切换深色主题");
  btn.setAttribute("title", isDark ? "切换浅色主题" : "切换深色主题");
}

function updateTopbarSummary(s = {}) {
  const statusEl = document.getElementById("topbarStatus");
  const modeEl = document.getElementById("sidebarModeText");
  const dotEl = document.getElementById("sidebarStatusDot");
  if (modeEl && s.provider_mode) {
    modeEl.textContent = `数据源：${s.provider_mode}`;
  }
  if (dotEl) {
    dotEl.className = "status-dot";
    if (s.is_syncing || s.is_autofilling) dotEl.classList.add("syncing");
    else if (s.last_sync_status === "error") dotEl.classList.add("error");
  }
  if (statusEl) {
    const parts = [];
    if (s.cached_items_count != null) parts.push(`已缓存 ${s.cached_items_count} 件`);
    if (s.is_syncing) parts.push("同步中…");
    else if (s.is_history_enriching) parts.push("后台补 K 线…");
    else if (s.last_sync_at) parts.push(`更新于 ${fmtDateTime(s.last_sync_at)}`);
    statusEl.textContent = parts.join(" · ");
  }
}

function ensureSelectOption(selectEl, value, label) {
  if (!selectEl || !value) return;
  const exists = Array.from(selectEl.options).some((opt) => opt.value === value);
  if (!exists) {
    const opt = document.createElement("option");
    opt.value = value;
    opt.textContent = label || value;
    selectEl.appendChild(opt);
  }
}

function populateItemSelects(items = []) {
  const alertSel = document.getElementById("alertItemSelect");
  const holdSel = document.getElementById("holdingItemSelect");
  for (const it of items.slice(0, 120)) {
    ensureSelectOption(alertSel, it.market_hash_name, it.name_cn || it.market_hash_name);
    ensureSelectOption(holdSel, it.market_hash_name, it.name_cn || it.market_hash_name);
  }
}

function renderDetailModal(item, candles = []) {
  setState({ detailItem: item, detailCandles: candles });
  document.getElementById("modalItemTitle").textContent = item.name_cn || item.market_hash_name;
  document.getElementById("modalItemSub").textContent = item.market_hash_name;

  const metricsEl = document.getElementById("modalMetrics");
  if (metricsEl) {
    metricsEl.innerHTML = [
      ["买入底价", fmtCny(item.best_buy_price), item.best_platform_label || ""],
      ["Steam 挂单", fmtCny(item.steam_sell_price), item.steam_avg_7d ? `7日均 ${fmtCny(item.steam_avg_7d)}` : "无均价"],
      ["7日稳健折", fmtZhe(item.ratio_safe_7d), fmtRatio(item.ratio_safe_7d)],
      ["求购秒出折", item.ratio_buy != null ? fmtZhe(item.ratio_buy) : "--", item.steam_buy_price ? `求购 ${fmtCny(item.steam_buy_price)}` : "无求购"],
    ]
      .map(
        ([l, v, sub]) => `
          <div class="kpi-card">
            <span class="kpi-label">${escapeHtml(l)}</span>
            <span class="kpi-value" style="font-size:16px;">${escapeHtml(v)}</span>
            <span class="kpi-sub">${escapeHtml(sub)}</span>
          </div>
        `
      )
      .join("");
  }

  const subEl = document.getElementById("modalSubScores");
  if (subEl && item.sub_scores) {
    const rows = [
      ["折数优势", item.sub_scores.ratio],
      ["流动性", item.sub_scores.liquidity],
      ["稳定性", item.sub_scores.stability],
      ["趋势安全", item.sub_scores.trend],
    ];
    subEl.innerHTML = rows
      .map(
        ([label, val]) => `
          <div class="score-bar-row">
            <span class="text-secondary">${label}</span>
            <div class="progress-track"><div class="progress-fill" style="width:${Math.max(0, Math.min(100, Number(val || 0)))}%;"></div></div>
            <span class="tabular" style="text-align:right;font-weight:600;">${Number(val || 0).toFixed(0)}</span>
          </div>
        `
      )
      .join("");
  }

  const sumEl = document.getElementById("modalSummaryText");
  if (sumEl) sumEl.textContent = item.summary || "";

  const tagsEl = document.getElementById("modalTags");
  if (tagsEl) {
    const pos = (item.positive_tags || []).map((t) => `<span class="badge badge-good">${escapeHtml(t)}</span>`);
    const risk = (item.risk_tags || []).map((t) => `<span class="badge badge-danger">${escapeHtml(t)}</span>`);
    tagsEl.innerHTML = [...pos, ...risk].join("") || '<span class="hint-line">无特殊标签</span>';
  }

  const linksEl = document.getElementById("modalExternalLinks");
  if (linksEl && item.links) {
    const labels = { uuyp: "悠悠有品", buff: "BUFF", c5: "C5", eco: "ECO", steam: "Steam 市场" };
    linksEl.innerHTML = Object.entries(item.links)
      .filter(([, url]) => Boolean(url))
      .map(
        ([k, url]) =>
          `<a class="btn btn-sm" href="${escapeHtml(url)}" target="_blank" rel="noopener noreferrer">${escapeHtml(labels[k] || k)} ${iconSvg("external", "icon-sm")}</a>`
      )
      .join("");
  }

  const banner = document.getElementById("modalVerifyBanner");
  if (banner) {
    banner.textContent = item.steam_verified_at
      ? `上次核验：${fmtDateTime(item.steam_verified_at)}（${item.steam_price_source || "live"}）`
      : "尚未执行实时核验";
  }

  const canvas = document.getElementById("modalTrendCanvas");
  renderTrendChart(canvas, candles, item.steam_avg_7d);
}

async function openItemDetail(marketHashName) {
  if (!marketHashName) return;
  try {
    openModal("detailModal");
    document.getElementById("modalItemTitle").textContent = "正在加载饰品详情…";
    const res = await apiFetch(`/api/market/items/${encodeURIComponent(marketHashName)}`);
    renderDetailModal(res.item, res.candles || []);
  } catch (err) {
    showToast(`详情加载失败：${err.message}`, "danger");
  }
}

async function verifyCurrentItemSteam() {
  const item = getState().detailItem;
  if (!item) return;
  const btn = document.getElementById("btnVerifySteam");
  if (btn) btn.disabled = true;
  try {
    const res = await apiFetch(`/api/market/items/${encodeURIComponent(item.market_hash_name)}/verify-steam`, {
      method: "POST",
    });
    renderDetailModal(res.item || item, res.candles || getState().detailCandles);
    showToast(res.message || "Steam 报价核验完成", res.ok === false ? "warn" : "good");
  } catch (err) {
    showToast(`核验失败：${err.message}`, "danger");
  } finally {
    if (btn) btn.disabled = false;
  }
}

function recordHoldingFromItem(item) {
  if (!item) return;
  const sel = document.getElementById("holdingItemSelect");
  ensureSelectOption(sel, item.market_hash_name, item.name_cn || item.market_hash_name);
  if (sel) sel.value = item.market_hash_name;
  const pf = document.getElementById("holdingPlatform");
  if (pf && item.best_platform) pf.value = item.best_platform;
  const priceEl = document.getElementById("holdingBuyPrice");
  if (priceEl && item.best_buy_price != null) priceEl.value = item.best_buy_price;
  const qtyEl = document.getElementById("holdingQty");
  if (qtyEl) qtyEl.value = String(item.recommended_qty || 1);
  switchTab("holdings");
  showToast(`已填入「${item.name_cn}」，请核对价格后点「记入账本」`, "info");
}

async function createCaseFromItem(item) {
  if (!item) return;
  const s = getState();
  try {
    await apiFetch("/api/backtest/cases", {
      method: "POST",
      body: {
        market_hash_name: item.market_hash_name,
        buy_platform: item.best_platform || "uuyp",
        buy_price: item.best_buy_price,
        quantity: 1,
        hold_days: 7,
        goal: s.goal,
        max_ratio: s.maxRatio,
      },
    });
    showToast(`已加入 7 天追踪：「${item.name_cn}」`, "good");
  } catch (err) {
    showToast(`加入追踪失败：${err.message}`, "danger");
  }
}

const callbacks = {
  onOpenDetail: openItemDetail,
  onRecordHolding: recordHoldingFromItem,
  onCreateCase: createCaseFromItem,
  onPopulateSelects: populateItemSelects,
  onSyncSummary: updateTopbarSummary,
  onManualSync: triggerManualSync,
};

async function triggerManualSync() {
  const btn = document.getElementById("btnManualSync");
  const sBtn = document.getElementById("btnSettingsSync");
  if (btn) btn.disabled = true;
  if (sBtn) sBtn.disabled = true;
  try {
    const res = await apiFetch("/api/settings/sync", { method: "POST" });
    showToast(res.message || "同步完成", res.ok ? "good" : "danger");
    await loadSettings(callbacks);
    const tab = getState().activeTab;
    if (tab === "smart") await loadSmartPicks(callbacks);
    else if (tab === "recommendations") await loadRecommendations(false, callbacks);
    else if (tab === "holdings") await loadHoldings();
    else if (tab === "alerts") await loadAlerts();
  } catch (err) {
    showToast(`同步失败：${err.message}`, "danger");
  } finally {
    if (btn) btn.disabled = false;
    if (sBtn) sBtn.disabled = false;
  }
}

function closeMobileSidebar() {
  document.getElementById("sidebar")?.classList.remove("open");
  document.getElementById("sidebarScrim")?.classList.remove("open");
}

function switchTab(tab, pushUrl = true) {
  const clean = VALID_TABS.has(tab) ? tab : "smart";
  setState({ activeTab: clean });
  document.querySelectorAll(".nav-item[data-tab]").forEach((btn) => {
    const active = btn.getAttribute("data-tab") === clean;
    btn.classList.toggle("active", active);
    btn.setAttribute("aria-current", active ? "page" : "false");
  });
  document.querySelectorAll(".tab-panel").forEach((panel) => {
    panel.classList.toggle("active", panel.id === `tab-${clean}`);
  });
  const titleEl = document.getElementById("topbarTitle");
  if (titleEl) titleEl.textContent = TAB_TITLES[clean] || clean;
  if (pushUrl) writeQueryState({ tab: clean }, false);
  closeMobileSidebar();

  if (clean === "smart") loadSmartPicks(callbacks);
  else if (clean === "recommendations") loadRecommendations(false, callbacks);
  else if (clean === "alerts") loadAlerts();
  else if (clean === "holdings") loadHoldings();
  else if (clean === "backtest") {
    loadTestCases();
    if (!getState().lastBtData) runHistoricalBacktest();
  } else if (clean === "settings") loadSettings(callbacks);
}

function injectStaticIcons() {
  document.querySelectorAll("[data-icon]").forEach((el) => {
    el.innerHTML = iconSvg(el.getAttribute("data-icon"), el.getAttribute("data-icon-size") || "");
  });
}

function hydrateInitialState() {
  const qs = readQueryState();
  const savedGoal = localStorage.getItem("sbr-goal");
  const savedRatio = Number(localStorage.getItem("sbr-max-ratio"));
  const savedBudget = Number(localStorage.getItem("sbr-budget"));
  setState({
    activeTab: qs.tab,
    goal: qs.goal || savedGoal || "safe",
    maxRatio: qs.maxRatio && Number.isFinite(qs.maxRatio) ? qs.maxRatio : Number.isFinite(savedRatio) && savedRatio >= 0.65 ? savedRatio : 0.80,
    budget: qs.budget && Number.isFinite(qs.budget) ? qs.budget : Number.isFinite(savedBudget) && savedBudget >= 20 ? savedBudget : 500,
    platform: qs.platform || "best",
    marketPage: qs.page || 1,
  });
}

function bootstrap() {
  initTheme();
  injectStaticIcons();
  updateThemeButton(resolveEffectiveTheme(getThemePref()));
  onThemeChange((eff) => {
    updateThemeButton(eff);
    const themeSel = document.getElementById("settingThemePref");
    if (themeSel) themeSel.value = getThemePref();
    if (getState().detailItem && document.getElementById("detailModal")?.classList.contains("open")) {
      renderTrendChart(document.getElementById("modalTrendCanvas"), getState().detailCandles, getState().detailItem.steam_avg_7d);
    }
  });

  hydrateInitialState();
  initModalHandlers();

  document.getElementById("btnThemeToggle")?.addEventListener("click", () => toggleTheme());
  document.getElementById("btnManualSync")?.addEventListener("click", () => triggerManualSync());
  document.getElementById("btnVerifySteam")?.addEventListener("click", () => verifyCurrentItemSteam());

  document.getElementById("btnMobileMenu")?.addEventListener("click", () => {
    document.getElementById("sidebar")?.classList.add("open");
    document.getElementById("sidebarScrim")?.classList.add("open");
  });
  document.getElementById("sidebarScrim")?.addEventListener("click", closeMobileSidebar);

  document.querySelectorAll(".nav-item[data-tab]").forEach((btn) => {
    btn.addEventListener("click", () => switchTab(btn.getAttribute("data-tab")));
  });

  window.addEventListener("popstate", () => {
    const qs = readQueryState();
    switchTab(qs.tab, false);
  });

  bindSmartEvents(callbacks);
  bindMarketEvents(callbacks);
  bindAlertEvents();
  bindHoldingEvents();
  bindBacktestEvents();
  bindSettingsEvents(callbacks);

  // Warm settings summary & item dropdowns softly
  loadSettings(callbacks);
  apiFetch("/api/market/recommendations?page=1&page_size=60").then((r) => populateItemSelects(r.items || [])).catch(() => {});

  switchTab(getState().activeTab, false);
}

bootstrap();
