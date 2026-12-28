/* Frontend state, theme switching, and API interactions for Steam Balance Radar */

const THEME_KEY = "app-theme";
const STYLE_KEY = "app-style";
const RATIO_KEY = "app-smart-max-ratio-v5";
const mediaQuery = window.matchMedia("(prefers-color-scheme: dark)");

const TIER_LABELS = {
  S: "S 极速",
  A: "A 高流通",
  B: "B 稳妥",
  C: "C 观察",
  D: "D 偏冷",
};

const PLATFORM_NAMES = {
  uuyp: "悠悠有品",
  buff: "BUFF",
  c5: "C5",
  eco: "ECO",
};

const state = {
  smartBudget: 500,
  smartGoal: "safe",
  smartPlatform: "best",
  smartMaxRatio: Number(localStorage.getItem(RATIO_KEY) || 0.80),
  smartIncludeCheapCases: false,
  smartDiscountCounts: [],
  smartPicks: [],
  strategy: "balanced",
  sortBy: "total_score",
  sortDir: "desc",
  page: 1,
  pageSize: 100,
  totalPages: 1,
  totalFiltered: 0,
  items: [],
  allItemsForSelect: [],
  holdingsList: [],
  currentDetailHash: null,
  currentDetailCandles: null,
  trendChartInstance: null,
  autofillPollTimer: null,
  historyPollTimer: null,
  btCohortFilter: "recommended",
  btLastResult: null,
  btRequestSeq: 0,
};

const BT_COHORT_LABELS = {
  recommended: "推荐组",
  high_score: "高评分推荐 (≥75)",
  recommended_fail: "推荐未达标复盘",
  non_recommended: "非推荐组",
  all: "全部明细",
};

const $ = (id) => document.getElementById(id);

/* ==================== Theme & Style Engine ==================== */
function syncThemeIcons() {
  const isDark = document.documentElement.dataset.theme === "dark";
  const sun = $("iconSun");
  const moon = $("iconMoon");
  const lbl = $("themeToggleLabel");
  if (sun && moon) {
    sun.classList.toggle("hidden", !isDark);
    moon.classList.toggle("hidden", isDark);
  }
  if (lbl) {
    lbl.textContent = isDark ? "切换浅色" : "切换深色";
  }
  const themeSel = $("settingThemePref");
  if (themeSel) {
    themeSel.value = localStorage.getItem(THEME_KEY) || "system";
  }
  const styleSel = $("settingUiStyle");
  if (styleSel) {
    styleSel.value = localStorage.getItem(STYLE_KEY) || "studio";
  }
}

function applyTheme(pref) {
  const resolved = pref === "system" ? (mediaQuery.matches ? "dark" : "light") : pref;
  document.documentElement.dataset.theme = resolved;
  document.documentElement.dataset.themePref = pref;
  localStorage.setItem(THEME_KEY, pref);
  syncThemeIcons();
  if (state.currentDetailCandles && !$("detailModal").classList.contains("hidden")) {
    renderTrendChart(state.currentDetailCandles);
  }
}

function applyStyle(styleName) {
  const clean = styleName === "glass" ? "glass" : "studio";
  document.documentElement.dataset.style = clean;
  localStorage.setItem(STYLE_KEY, clean);
  syncThemeIcons();
}

function toggleLightDark() {
  const current = document.documentElement.dataset.theme === "dark" ? "dark" : "light";
  applyTheme(current === "dark" ? "light" : "dark");
}

mediaQuery.addEventListener("change", () => {
  if ((localStorage.getItem(THEME_KEY) || "system") === "system") {
    applyTheme("system");
  }
});

/* ==================== Helpers ==================== */
function showToast(msg) {
  const el = $("toast");
  el.textContent = msg;
  el.classList.remove("hidden");
  clearTimeout(showToast._timer);
  showToast._timer = setTimeout(() => el.classList.add("hidden"), 3200);
}

async function apiFetch(url, options = {}) {
  const resp = await fetch(url, {
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
    ...options,
  });
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) {
    throw new Error(data.detail || data.message || `请求失败 (${resp.status})`);
  }
  return data;
}

function fmtPrice(v) {
  if (v === null || v === undefined || Number.isNaN(Number(v))) return "--";
  return `¥${Number(v).toFixed(2)}`;
}

function fmtRatio(v) {
  if (v === null || v === undefined || Number.isNaN(Number(v))) return "--";
  return `${Number(v).toFixed(4)} (${(Number(v) * 10).toFixed(2)}折)`;
}

function ratioClass(v) {
  if (v === null || v === undefined) return "";
  if (v <= 0.75) return "text-success";
  if (v <= 0.82) return "text-warning";
  return "text-danger";
}

function escapeHtml(str) {
  return String(str || "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function syncAutofillPolling(isAutofilling) {
  if (isAutofilling && !state.autofillPollTimer) {
    state.autofillPollTimer = setInterval(async () => {
      const activeId = document.querySelector(".tab-panel.active")?.id;
      if (activeId === "tab-smart") {
        await loadSmartPicks();
      } else if (activeId === "tab-recommendations") {
        await loadRecommendations(false);
      } else {
        try {
          const data = await apiFetch("/api/settings");
          const st = data.settings || {};
          updateTopbarSummary(st);
          renderRollingCacheHint(st);
        } catch (_err) {
          /* ignore transient poll errors */
        }
      }
    }, 8000);
  } else if (!isAutofilling && state.autofillPollTimer) {
    clearInterval(state.autofillPollTimer);
    state.autofillPollTimer = null;
  }
}

function updateTopbarSummary(s = {}) {
  $("providerBadge").textContent = `数据源: ${s.provider_mode || "demo"}`;
  syncAutofillPolling(Boolean(s.is_autofilling));

  const cachedCount = s.total_items ?? s.cached_items_count;
  const targetCount = s.catalog_target_items ?? 2000;
  const batchTag = (s.total_sync_pages || 1) > 1 ? ` · 批次 ${s.last_synced_page || 0}/${s.total_sync_pages}` : "";
  const timeTag = s.last_sync_at ? ` · ${new Date(s.last_sync_at).toLocaleTimeString()}` : "";
  if (s.is_autofilling) {
    $("syncStatusText").textContent = `后台自动补齐中 ${cachedCount ?? "--"}/${targetCount}${batchTag}`;
  } else {
    $("syncStatusText").textContent = s.last_sync_at
      ? `已缓存 ${cachedCount ?? "--"}/${targetCount}${batchTag}${timeTag}`
      : "准备就绪";
  }

  const unread = s.unread_alerts || 0;
  const unreadBadge = $("unreadBadge");
  if (unread > 0) {
    unreadBadge.textContent = String(unread);
    unreadBadge.classList.remove("hidden");
  } else {
    unreadBadge.classList.add("hidden");
  }
}

function syncHistoryProgressPolling(shouldPoll) {
  if (shouldPoll && !state.historyPollTimer) {
    state.historyPollTimer = setInterval(async () => {
      const activeId = document.querySelector(".tab-panel.active")?.id;
      if (activeId !== "tab-backtest") {
        clearInterval(state.historyPollTimer);
        state.historyPollTimer = null;
        return;
      }
      await refreshHistoryProgressFromSettings();
    }, 20000);
  } else if (!shouldPoll && state.historyPollTimer) {
    clearInterval(state.historyPollTimer);
    state.historyPollTimer = null;
  }
}

function initTabs() {
  document.querySelectorAll(".nav-item[data-tab]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const target = btn.dataset.tab;
      if (target !== "backtest") {
        syncHistoryProgressPolling(false);
      }
      const title = btn.dataset.title || btn.textContent.trim();
      $("activeViewTitle").textContent = title;
      document.querySelectorAll(".nav-item[data-tab]").forEach((b) => b.classList.toggle("active", b === btn));
      document.querySelectorAll(".tab-panel").forEach((p) => {
        p.classList.toggle("active", p.id === `tab-${target}`);
      });
      if (target === "smart") loadSmartPicks();
      if (target === "recommendations") loadRecommendations();
      if (target === "alerts") loadAlerts();
      if (target === "holdings") loadHoldings();
      if (target === "backtest") loadTestCases();
      if (target === "settings") loadSettings();
    });
  });
}

/* ==================== Smart Picks ==================== */
async function loadSmartPicks() {
  try {
    const q = new URLSearchParams({
      budget: String(state.smartBudget || 500),
      goal: state.smartGoal,
      platform: state.smartPlatform,
      max_ratio: String(state.smartMaxRatio || 0.75),
      include_cheap_cases: state.smartIncludeCheapCases ? "true" : "false",
    });
    const data = await apiFetch(`/api/market/smart-picks?${q.toString()}`);
    state.smartPicks = [...(data.picks || []), ...(data.near_miss_picks || [])];
    state.smartDiscountCounts = data.discount_tier_counts || [];
    updateTopbarSummary(data.summary || {});
    renderMacroThermometer(data.market_thermometer || {}, data.max_ratio || 0.80);
    updateDiscountTierCounts(state.smartDiscountCounts);
    renderBudgetPlan(data.budget_plan);
    renderSmartPicksGrid(data.picks || [], data.near_miss_picks || [], data.max_ratio || 0.80);
  } catch (err) {
    $("smartPicksGrid").innerHTML = `<div class="empty-state text-danger">${escapeHtml(err.message)}</div>`;
  }
}

function renderMacroThermometer(tm = {}, currentMaxRatio = 0.80) {
  const badge = $("macroRegimeBadge");
  const idxText = $("macroIndexText");
  const floorText = $("macroFloorText");
  const jumpBtn = $("btnJumpBestTier");
  if (!badge || !idxText || !floorText) return;

  const regime = tm.regime || "normal";
  badge.className = `badge ${regime === "bear" ? "badge-risk" : regime === "choppy" ? "badge-warn" : "badge-good"}`;
  badge.textContent = tm.label || "大盘平稳期";

  const idxParts = [];
  if (tm.broad_index != null) {
    const c1 = tm.chg_1d_pct != null ? `${tm.chg_1d_pct >= 0 ? "+" : ""}${Number(tm.chg_1d_pct).toFixed(2)}%` : "--";
    const c7 = tm.chg_7d_pct != null ? `${tm.chg_7d_pct >= 0 ? "+" : ""}${Number(tm.chg_7d_pct).toFixed(2)}%` : "--";
    idxParts.push(`大盘 ${Number(tm.broad_index).toFixed(1)} (1日 ${c1} / 7日 ${c7})`);
  }
  if (tm.greedy_score != null) {
    idxParts.push(`热度 ${Number(tm.greedy_score).toFixed(0)}${tm.greedy_label ? "·" + tm.greedy_label : ""}`);
  }
  idxText.textContent = idxParts.length ? idxParts.join(" · ") : "指数数据待同步";

  const floorParts = [];
  if (tm.best_safe_zhe != null) {
    floorParts.push(`稳健最优 ${Number(tm.best_safe_zhe).toFixed(2)}折`);
  } else {
    floorParts.push("稳健最优 暂无");
  }
  if (tm.best_instant_zhe != null) {
    floorParts.push(`秒出最优 ${Number(tm.best_instant_zhe).toFixed(2)}折`);
  }
  floorText.innerHTML = `今日安全水位：<strong>${escapeHtml(floorParts.join(" / "))}</strong>（≤8.8折池 ${tm.safe_total_count ?? 0} 件）`;

  if (jumpBtn) {
    const targetEntry = (state.smartDiscountCounts || []).find((c) => Number(c.count || 0) > 0);
    if (targetEntry && Number(targetEntry.max_ratio) > Number(currentMaxRatio) + 0.005) {
      jumpBtn.textContent = `切至今日最优档 (≤${(Number(targetEntry.max_ratio) * 10).toFixed(1)}折 · ${targetEntry.count}件)`;
      jumpBtn.dataset.targetRatio = String(targetEntry.max_ratio);
      jumpBtn.classList.remove("hidden");
    } else {
      jumpBtn.classList.add("hidden");
    }
  }
}

function syncSmartDiscountPills() {
  document.querySelectorAll("#smartDiscountPills .seg-btn").forEach((pill) => {
    const r = Number(pill.dataset.ratio);
    pill.classList.toggle("active", Math.abs(r - Number(state.smartMaxRatio)) < 0.005);
  });
}

function updateDiscountTierCounts(counts = []) {
  for (const entry of counts) {
    const key = Number(entry.max_ratio).toFixed(2);
    const el = document.querySelector(`[data-tier-count="${key}"]`);
    if (el) {
      el.textContent = String(entry.count ?? 0);
    }
  }
  syncSmartDiscountPills();
}

function renderBudgetPlan(plan) {
  const card = $("budgetPlanCard");
  if (!plan || !plan.allocations || plan.allocations.length === 0) {
    card.classList.add("hidden");
    return;
  }
  card.classList.remove("hidden");
  $("budgetPlanTotals").innerHTML = `
    <span>实付合计 <strong class="tabular">${fmtPrice(plan.total_cost)}</strong></span>
    <span>预计到账 <strong class="tabular text-success">${fmtPrice(plan.est_steam_net)}</strong></span>
    <span>综合 <strong class="tabular text-success">${plan.effective_zhe ?? "--"} 折</strong> (省 ${fmtPrice(plan.est_savings)})</span>
  `;

  $("budgetPlanItems").innerHTML = plan.allocations
    .map(
      (a) => {
        const effR = Number(a.ratio_clearing || a.ratio_sell || 0);
        const tier = a.liquidity_tier || "B";
        return `
      <div class="plan-item-chip">
        <div>
          <div class="item-title">${escapeHtml(a.name_cn)}</div>
          <div class="small muted"><span class="tier-badge tier-${escapeHtml(tier)}" style="margin-right:4px;">${escapeHtml(TIER_LABELS[tier] || tier)}</span>${escapeHtml(a.platform_label)} · <strong class="tabular">${a.qty}</strong> 件 × ${fmtPrice(a.unit_price)}</div>
        </div>
        <div style="text-align:right">
          <div class="tabular text-success" style="margin-bottom:4px;"><strong>${(effR * 10).toFixed(2)}折</strong></div>
          <a class="btn btn-xs btn-primary" href="${escapeHtml(a.link || "#")}" target="_blank" rel="noopener noreferrer">购买</a>
        </div>
      </div>
    `;
      }
    )
    .join("");
}

function renderSmartPickCard(it, isNearMiss = false) {
  const verdictCls = isNearMiss
    ? "badge-warn"
    : it.verdict_level === "best"
    ? "badge-good"
    : it.verdict_level === "good"
    ? "badge-info"
    : it.verdict_level === "warn"
    ? "badge-warn"
    : "badge-risk";

  const cardCls = isNearMiss
    ? ""
    : it.verdict_level === "best"
    ? "verdict-best"
    : it.verdict_level === "risk"
    ? "verdict-risk"
    : "";

  const thumbHtml = it.image_url
    ? `<img src="${escapeHtml(it.image_url)}" alt="${escapeHtml(it.name_cn)}" loading="lazy" />`
    : `<span class="pick-thumb-fallback">${escapeHtml(it.category || "CS2")}</span>`;

  const buyUrl = (it.links && it.links[it.best_platform]) || (it.links && it.links.uuyp) || "#";
  const encodedName = encodeURIComponent(it.market_hash_name);
  const tier = it.liquidity_tier || "D";
  const tierCls = `tier-${tier}`;
  const effRatio = it.ratio_safe_7d || it.ratio_clearing || it.ratio_sell;
  const execZhe = it.ratio_exec ? `${(Number(it.ratio_exec) * 10).toFixed(2)}折` : "--";
  const quickStr = it.ratio_buy ? `${(Number(it.ratio_buy) * 10).toFixed(2)}折` : "无求购";
  const doiStr = it.turnover_days_doi != null && it.turnover_days_doi < 999
    ? `${Number(it.turnover_days_doi).toFixed(1)}天${it.is_daily_sales_estimated ? "(估)" : "(实)"}`
    : "活跃";
  const depthParts = [`三方深度 ${it.tp_depth ?? 0}`];
  if (it.best_plat_sell_num != null) {
    depthParts.push(`${it.best_platform_label}在售 ${it.best_plat_sell_num}`);
  }
  if (it.steam_sell_num != null) {
    depthParts.push(`Steam在售 ${it.steam_sell_num}`);
  }
  const tagsHtml = [
    `<span class="tier-badge ${tierCls}">${escapeHtml(TIER_LABELS[tier] || tier)}</span>`,
    `<span class="badge ${verdictCls}">${isNearMiss ? "安全下一档" : escapeHtml(it.verdict)}</span>`,
    ...(it.positive_tags || []).slice(0, 2).map((t) => `<span class="badge badge-good">${escapeHtml(t)}</span>`),
    ...(it.risk_tags || []).slice(0, 2).map((t) => `<span class="badge badge-risk">${escapeHtml(t)}</span>`),
  ].join("");

  return `
    <article class="pick-card ${cardCls}">
      <div class="pick-top">
        <div class="pick-thumb">${thumbHtml}</div>
        <div class="pick-title-wrap">
          <div class="pick-name" title="${escapeHtml(it.name_cn)}">${escapeHtml(it.name_cn)}</div>
          <div class="pick-sub tabular">${escapeHtml(it.market_hash_name)}</div>
          <div class="tags-row" style="margin-top:4px;">${tagsHtml}</div>
        </div>
        <div class="pick-zhe-box">
          <div class="pick-zhe-val tabular ${ratioClass(effRatio)}">${it.discount_zhe}折</div>
          <div class="item-sub tabular">7日稳健 · 评分 ${Number(it.total_score || 0).toFixed(0)}</div>
        </div>
      </div>

      <div class="pick-metrics">
        <div class="pick-metric-cell">
          <div class="lbl">${escapeHtml(it.best_platform_label)}买入底价</div>
          <div class="num tabular">${fmtPrice(it.best_buy_price)}</div>
        </div>
        <div class="pick-metric-cell">
          <div class="lbl">7日稳健税后 / 挂单指导</div>
          <div class="num tabular text-success">${fmtPrice(it.predicted_steam_net_7d || it.clearing_net_sell || it.steam_net_sell)} <span class="muted small">(${it.recommended_list_price ? `挂¥${Number(it.recommended_list_price).toFixed(2)}` : "--"})</span></div>
        </div>
        <div class="pick-metric-cell">
          <div class="lbl">7日均价折 / 求购秒出折</div>
          <div class="num tabular">${execZhe} / ${quickStr}</div>
        </div>
        <div class="pick-metric-cell">
          <div class="lbl">周转天数(DOI) / 建议买 ${it.recommended_qty} 件</div>
          <div class="num tabular">${doiStr} · 省 <span class="text-success">${fmtPrice(it.plan_savings)}</span></div>
        </div>
      </div>

      <div class="pick-advice">${escapeHtml(it.plain_advice)} <span class="muted small tabular">（${escapeHtml(depthParts.join(" · "))}）</span></div>

      <div class="pick-actions">
        <a class="btn btn-primary" href="${escapeHtml(buyUrl)}" target="_blank" rel="noopener noreferrer">去${escapeHtml(it.best_platform_label)}</a>
        <button class="btn" data-smart-hold="${encodedName}" type="button">我已买</button>
        <button class="btn" data-smart-test="${encodedName}" type="button">测7天</button>
        <button class="btn" data-smart-detail="${encodedName}" type="button">走势</button>
      </div>
    </article>
  `;
}

function renderSmartPicksGrid(picks, nearMissPicks = [], maxRatio = 0.75) {
  const grid = $("smartPicksGrid");
  if (!picks.length) {
    const nextTier = (state.smartDiscountCounts || []).find(
      (c) => Number(c.max_ratio) > Number(maxRatio) + 0.005 && Number(c.count || 0) > 0
    );
    const relaxTarget = nextTier ? Number(nextTier.max_ratio) : (Number(maxRatio) < 0.80 ? 0.80 : 0.85);
    const relaxLabel = `切换至 ≤ ${(relaxTarget * 10).toFixed(1)} 折${nextTier ? `（${nextTier.count} 件现货）` : ""}`;
    const emptyBanner = `
      <div class="empty-state">
        <div style="font-size:14px;font-weight:600;margin-bottom:6px;">当前大盘下暂无满足 ≤ ${(Number(maxRatio) * 10).toFixed(1)} 折的安全硬通货</div>
        <div class="muted small" style="margin-bottom:12px;">DAHC-V1 已拦截冷门、纪念品、战痕/破损、三方先行阴跌及 Steam 虚高挂单，下方若有卡片则为已过全部风控的下一档安全现货。</div>
        <div class="inline-actions" style="justify-content:center;">
          <button id="btnRelaxToNextTier" class="btn btn-primary" data-target-ratio="${relaxTarget.toFixed(2)}" type="button">${escapeHtml(relaxLabel)}</button>
          <button id="btnShowCheapCases" class="btn" type="button">含 ¥5–¥12 高流通小件</button>
        </div>
      </div>
    `;
    const nearHtml = nearMissPicks.length
      ? nearMissPicks.map((it) => renderSmartPickCard(it, true)).join("")
      : "";
    grid.innerHTML = emptyBanner + nearHtml;
    const relaxBtn = $("btnRelaxToNextTier");
    if (relaxBtn) {
      relaxBtn.addEventListener("click", () => {
        const nextR = Number(relaxBtn.dataset.targetRatio || 0.80);
        state.smartMaxRatio = nextR;
        localStorage.setItem(RATIO_KEY, String(nextR));
        syncSmartDiscountPills();
        loadSmartPicks();
      });
    }
    const casesBtn = $("btnShowCheapCases");
    if (casesBtn) {
      casesBtn.addEventListener("click", () => {
        state.smartIncludeCheapCases = true;
        $("smartIncludeCheapCases").checked = true;
        loadSmartPicks();
      });
    }
    return;
  }

  grid.innerHTML = picks.map((it) => renderSmartPickCard(it, false)).join("");
}

/* ==================== Full Table ==================== */
function buildFilterParams() {
  const params = new URLSearchParams();
  params.set("strategy", state.strategy);
  params.set("platform", $("filterPlatform").value || "best");
  params.set("sort_by", state.sortBy);
  params.set("sort_dir", state.sortDir);
  params.set("page", String(state.page));
  params.set("page_size", String(state.pageSize));
  if ($("filterMinPrice").value) params.set("min_price", $("filterMinPrice").value);
  if ($("filterMaxPrice").value) params.set("max_price", $("filterMaxPrice").value);
  if ($("filterMaxRatio").value) params.set("max_ratio", $("filterMaxRatio").value);
  if ($("filterMinVolume").value) params.set("min_volume", $("filterMinVolume").value);
  if ($("filterMinTier") && $("filterMinTier").value) params.set("min_tier", $("filterMinTier").value);
  if ($("filterSearch").value.trim()) params.set("search", $("filterSearch").value.trim());
  if ($("filterHideHighRisk").checked) params.set("hide_high_risk", "true");
  return params.toString();
}

function updatePaginationUI(pg = {}) {
  state.page = pg.page || 1;
  state.totalPages = pg.total_pages || 1;
  state.totalFiltered = pg.total_filtered ?? state.items.length;
  const label = $("pageStatusLabel");
  if (label) {
    label.textContent = `第 ${state.page} / ${state.totalPages} 页 · 共 ${state.totalFiltered} 件`;
  }
  const prev = $("btnPrevPage");
  const next = $("btnNextPage");
  if (prev) prev.disabled = state.page <= 1;
  if (next) next.disabled = state.page >= state.totalPages;
}

async function loadRecommendations(resetPage = false) {
  if (resetPage) state.page = 1;
  try {
    const data = await apiFetch(`/api/market/recommendations?${buildFilterParams()}`);
    state.items = data.items || [];
    if (state.allItemsForSelect.length === 0 && state.items.length > 0) {
      state.allItemsForSelect = state.items.slice(0, 200);
      populateItemSelects(state.allItemsForSelect);
    }

    const s = data.summary || {};
    $("kpiTotalItems").textContent = String(s.total_items ?? "--");
    $("kpiLowestRatio").textContent = s.lowest_ratio != null ? fmtRatio(s.lowest_ratio) : "--";
    $("kpiLowRiskGood").textContent = `${s.low_risk_good_count ?? 0} 件`;
    $("kpiUnreadAlerts").textContent = String(s.unread_alerts ?? 0);
    updateTopbarSummary(s);
    updatePaginationUI(data.pagination || {});
    renderRecommendationsTable();
  } catch (err) {
    $("recommendationsBody").innerHTML = `<tr><td colspan="13" class="empty-cell text-danger">${escapeHtml(err.message)}</td></tr>`;
  }
}

function renderRecommendationsTable() {
  const tbody = $("recommendationsBody");
  if (!state.items.length) {
    tbody.innerHTML = `<tr><td colspan="13" class="empty-cell">没有符合当前筛选条件的饰品</td></tr>`;
    return;
  }

  tbody.innerHTML = state.items
    .map((it) => {
      const chg7 = Number(it.change_7d_pct || 0);
      const chgCls = chg7 >= 0 ? "text-success" : "text-danger";
      const chgStr = `${chg7 >= 0 ? "+" : ""}${chg7.toFixed(2)}%`;
      const tier = it.liquidity_tier || "D";
      const effRatio = it.ratio_clearing || it.ratio_sell;

      const tagsHtml = [
        ...(it.positive_tags || []).map((t) => `<span class="badge badge-good">${escapeHtml(t)}</span>`),
        ...(it.risk_tags || []).map((t) => `<span class="badge badge-risk">${escapeHtml(t)}</span>`),
      ].join("");

      const encodedName = encodeURIComponent(it.market_hash_name);
      return `
        <tr>
          <td>
            <div class="item-title">${escapeHtml(it.name_cn)}</div>
            <div class="item-sub tabular">${escapeHtml(it.market_hash_name)}</div>
          </td>
          <td><span class="badge badge-info">${escapeHtml(it.best_platform_label)}</span></td>
          <td class="tabular">${fmtPrice(it.best_buy_price)}</td>
          <td class="tabular">
            <div>${fmtPrice(it.steam_sell_price)}</div>
            <div class="item-sub">可成交 ${fmtPrice(it.clearing_sell_price || it.steam_sell_price)}</div>
          </td>
          <td class="tabular ${ratioClass(effRatio)}">
            <div>${fmtRatio(effRatio)}</div>
            <div class="item-sub">挂单 ${fmtRatio(it.ratio_sell)}</div>
          </td>
          <td class="tabular muted">${fmtRatio(it.ratio_buy)}</td>
          <td><span class="tier-badge tier-${escapeHtml(tier)}">${escapeHtml(TIER_LABELS[tier] || tier)}</span></td>
          <td class="tabular ${chgCls}">${chgStr}</td>
          <td class="tabular">${(Number(it.cv_14d || 0) * 100).toFixed(2)}%</td>
          <td class="tabular">${it.tp_depth ?? 0}</td>
          <td>
            <div class="score-bar-wrap">
              <strong class="tabular">${Number(it.total_score || 0).toFixed(1)}</strong>
              <div class="score-bar"><div class="score-bar-fill" style="width:${Math.min(100, it.total_score || 0)}%"></div></div>
            </div>
          </td>
          <td><div class="tags-row">${tagsHtml || '<span class="badge badge-info">正常</span>'}</div></td>
          <td>
            <div class="inline-actions">
              <button class="btn btn-xs btn-primary" data-action="detail" data-name="${encodedName}" type="button">走势</button>
              <a class="btn btn-xs" href="${escapeHtml(it.links?.uuyp || "#")}" target="_blank" rel="noopener noreferrer">悠悠</a>
              <a class="btn btn-xs" href="${escapeHtml(it.links?.buff || "#")}" target="_blank" rel="noopener noreferrer">BUFF</a>
              <button class="btn btn-xs" data-action="quick-hold" data-name="${encodedName}" type="button">记账</button>
              <button class="btn btn-xs" data-action="quick-alert" data-name="${encodedName}" type="button">预警</button>
            </div>
          </td>
        </tr>
      `;
    })
    .join("");
}

function populateItemSelects(items) {
  const optionsHtml = items
    .slice(0, 200)
    .map((it) => `<option value="${escapeHtml(it.market_hash_name)}">${escapeHtml(it.name_cn)} (${escapeHtml(it.market_hash_name)})</option>`)
    .join("");
  $("alertItemSelect").innerHTML = optionsHtml;
  $("holdingItemSelect").innerHTML = optionsHtml;
}

function openModal(id) { $(id).classList.remove("hidden"); }
function closeModal(id) { $(id).classList.add("hidden"); }

async function openItemDetail(marketHashName) {
  state.currentDetailHash = marketHashName;
  $("modalVerifyBanner").classList.add("hidden");
  $("modalItemTitle").textContent = "正在拉取真实趋势曲线...";
  openModal("detailModal");

  try {
    const data = await apiFetch(
      `/api/market/items/${encodeURIComponent(marketHashName)}?strategy=${encodeURIComponent(state.strategy)}`
    );
    const it = data.item;
    const candles = data.candles || [];
    state.currentDetailCandles = candles;

    $("modalItemTitle").textContent = it.name_cn;
    $("modalItemSub").textContent = `${it.market_hash_name} · ${it.category || "饰品"} · 数据源 ${it.source}`;

    const medianNote = it.steam_median_price ? ` · 24h中位 ${fmtPrice(it.steam_median_price)}` : "";
    $("modalMetrics").innerHTML = `
      <div class="metric-chip"><div class="label">悠悠 / BUFF / C5</div><div class="val tabular">${fmtPrice(it.uuyp_sell_price)} / ${fmtPrice(it.buff_sell_price)}</div></div>
      <div class="metric-chip"><div class="label">Steam 可成交 / 税后</div><div class="val tabular">${fmtPrice(it.clearing_sell_price || it.steam_sell_price)} / ${fmtPrice(it.clearing_net_sell || it.steam_net_sell)}</div></div>
      <div class="metric-chip"><div class="label">Steam 最高求购 / 价差</div><div class="val tabular">${fmtPrice(it.steam_buy_price)} (${it.spread_pct ?? "--"}%)${medianNote}</div></div>
      <div class="metric-chip"><div class="label">可成交 / 秒出比例</div><div class="val tabular ${ratioClass(it.ratio_clearing || it.ratio_sell)}">${fmtRatio(it.ratio_clearing || it.ratio_sell)} / ${fmtRatio(it.ratio_buy)}</div></div>
      <div class="metric-chip"><div class="label">流通等级 / 三方深度</div><div class="val tabular">${escapeHtml(TIER_LABELS[it.liquidity_tier] || it.liquidity_tier || "--")} · ${it.tp_depth ?? 0}件</div></div>
      <div class="metric-chip"><div class="label">30日分位 / 日斜率</div><div class="val tabular">${it.price_percentile_30d}% / ${it.slope_pct_per_day >= 0 ? "+" : ""}${it.slope_pct_per_day}%</div></div>
    `;

    const subs = it.sub_scores || {};
    $("modalSubScores").innerHTML = [
      ["挂刀比例分", subs.ratio],
      ["价格稳健分", subs.stability],
      ["趋势形态分", subs.trend],
      ["市场流动分", subs.liquidity],
    ]
      .map(
        ([label, val]) => `
        <div class="subscore-row">
          <span class="name">${label}</span>
          <div class="track"><div class="fill" style="width:${Math.min(100, val || 0)}%"></div></div>
          <span class="tabular">${Number(val || 0).toFixed(1)}</span>
        </div>
      `
      )
      .join("");

    $("modalSummaryText").textContent = it.summary || "";
    $("modalTags").innerHTML = [
      ...(it.positive_tags || []).map((t) => `<span class="badge badge-good">${escapeHtml(t)}</span>`),
      ...(it.risk_tags || []).map((t) => `<span class="badge badge-risk">${escapeHtml(t)}</span>`),
    ].join("");

    $("modalExternalLinks").innerHTML = `
      <a class="btn btn-xs btn-primary" href="${escapeHtml(it.links.steam)}" target="_blank" rel="noopener noreferrer">Steam 市场</a>
      <a class="btn btn-xs" href="${escapeHtml(it.links.uuyp)}" target="_blank" rel="noopener noreferrer">悠悠有品</a>
      <a class="btn btn-xs" href="${escapeHtml(it.links.buff)}" target="_blank" rel="noopener noreferrer">网易 BUFF</a>
      <a class="btn btn-xs" href="${escapeHtml(it.links.c5)}" target="_blank" rel="noopener noreferrer">C5GAME</a>
      <a class="btn btn-xs" href="${escapeHtml(it.links.eco)}" target="_blank" rel="noopener noreferrer">ECO</a>
    `;

    renderTrendChart(candles);
  } catch (err) {
    showToast(err.message);
  }
}

function getThemeColors() {
  const cs = getComputedStyle(document.documentElement);
  const read = (v, fb) => cs.getPropertyValue(v).trim() || fb;
  return {
    textSecondary: read("--text-secondary", "#4b5563"),
    textMuted: read("--text-muted", "#71717a"),
    borderSubtle: read("--border-subtle", "rgba(15,23,42,0.08)"),
    bgSubtle: read("--bg-subtle", "#f0f1f3"),
    accent: read("--accent", "#2563eb"),
    success: read("--success", "#16a34a"),
    warning: read("--warning", "#d97706"),
  };
}

function renderTrendChart(candles) {
  const host = $("trendChart");
  const fallbackCanvas = $("trendFallbackCanvas");
  const dates = candles.map((c) => c.candle_date);
  const steamArr = candles.map((c) => c.steam_price);
  const uuypArr = candles.map((c) => c.uuyp_price);
  const ecoArr = candles.map((c) => c.eco_price);
  const ratioArr = candles.map((c) => c.ratio_sell);
  const theme = getThemeColors();

  if (window.echarts) {
    host.classList.remove("hidden");
    fallbackCanvas.classList.add("hidden");
    if (!state.trendChartInstance) {
      state.trendChartInstance = window.echarts.init(host);
    }
    state.trendChartInstance.setOption({
      backgroundColor: "transparent",
      tooltip: { trigger: "axis" },
      legend: {
        data: ["Steam 价", "悠悠有品", "ECO", "挂刀比例"],
        textStyle: { color: theme.textSecondary },
      },
      grid: { left: 52, right: 56, top: 38, bottom: 28 },
      xAxis: { type: "category", data: dates, axisLabel: { color: theme.textMuted } },
      yAxis: [
        { type: "value", name: "价格 (¥)", axisLabel: { color: theme.textMuted }, splitLine: { lineStyle: { color: theme.borderSubtle } } },
        {
          type: "value",
          name: "挂刀比例",
          min: (v) => Math.max(0.4, Number((v.min - 0.04).toFixed(2))),
          max: (v) => Number((v.max + 0.04).toFixed(2)),
          axisLabel: { color: theme.success },
          splitLine: { show: false },
        },
      ],
      series: [
        { name: "Steam 价", type: "line", smooth: true, data: steamArr, lineStyle: { color: theme.accent, width: 2 }, itemStyle: { color: theme.accent } },
        { name: "悠悠有品", type: "line", smooth: true, data: uuypArr, lineStyle: { color: theme.warning, width: 2 }, itemStyle: { color: theme.warning } },
        { name: "ECO", type: "line", smooth: true, data: ecoArr, lineStyle: { color: theme.textSecondary, width: 1.5 }, itemStyle: { color: theme.textSecondary } },
        { name: "挂刀比例", type: "line", yAxisIndex: 1, smooth: true, data: ratioArr, lineStyle: { color: theme.success, type: "dashed", width: 2 }, itemStyle: { color: theme.success } },
      ],
    });
    setTimeout(() => state.trendChartInstance && state.trendChartInstance.resize(), 50);
    return;
  }

  host.classList.add("hidden");
  fallbackCanvas.classList.remove("hidden");
  const ctx = fallbackCanvas.getContext("2d");
  const w = fallbackCanvas.width;
  const h = fallbackCanvas.height;
  ctx.clearRect(0, 0, w, h);
  ctx.fillStyle = theme.bgSubtle;
  ctx.fillRect(0, 0, w, h);

  const allPrices = [...steamArr, ...uuypArr, ...ecoArr].filter((v) => v != null);
  if (!allPrices.length) return;
  const minP = Math.min(...allPrices) * 0.96;
  const maxP = Math.max(...allPrices) * 1.04 || 1;

  const drawSeries = (arr, color) => {
    ctx.beginPath();
    ctx.strokeStyle = color;
    ctx.lineWidth = 2;
    let started = false;
    arr.forEach((val, i) => {
      if (val == null) return;
      const x = 40 + (i / Math.max(1, arr.length - 1)) * (w - 80);
      const y = h - 30 - ((val - minP) / Math.max(0.01, maxP - minP)) * (h - 60);
      if (!started) { ctx.moveTo(x, y); started = true; } else { ctx.lineTo(x, y); }
    });
    ctx.stroke();
  };

  drawSeries(steamArr, theme.accent);
  drawSeries(uuypArr, theme.warning);
  drawSeries(ecoArr, theme.textSecondary);
  ctx.fillStyle = theme.textSecondary;
  ctx.font = "12px sans-serif";
  ctx.fillText("蓝: Steam   橙: 悠悠有品   灰: ECO", 40, 20);
}

async function verifyCurrentItemSteam() {
  if (!state.currentDetailHash) return;
  const banner = $("modalVerifyBanner");
  banner.className = "notice";
  banner.textContent = "正在请求 Steam 市场实时价格...";
  banner.classList.remove("hidden");

  try {
    const res = await apiFetch(
      `/api/market/items/${encodeURIComponent(state.currentDetailHash)}/verify-steam`,
      { method: "POST" }
    );
    if (!res.ok) {
      banner.className = "notice err";
      banner.textContent = res.error || "校对失败";
      return;
    }
    banner.className = "notice ok";
    const ov = res.steam_overview || {};
    banner.textContent = `Steam 实时校对成功：最低在售 ${fmtPrice(ov.lowest_price)}，24h 成交 ${ov.volume ?? "--"}，挂刀比例已更新`;
    await openItemDetail(state.currentDetailHash);
    await loadSmartPicks();
  } catch (err) {
    banner.className = "notice err";
    banner.textContent = err.message;
  }
}

/* ==================== Alerts ==================== */
async function loadAlerts() {
  try {
    const [rulesRes, eventsRes] = await Promise.all([
      apiFetch("/api/alerts/rules"),
      apiFetch("/api/alerts/events"),
    ]);
    renderAlertRules(rulesRes.rules || []);
    renderAlertEvents(eventsRes.events || [], eventsRes.unread_count || 0);
  } catch (err) {
    showToast(err.message);
  }
}

function renderAlertRules(rules) {
  const typeNames = {
    ratio_below: "挂刀比例 ≤",
    price_below: "买入价 ≤ ¥",
    drop_1d_above: "1日跌幅 ≥ %",
    percentile_below: "30日分位 ≤ %",
  };
  const body = $("alertRulesBody");
  if (!rules.length) {
    body.innerHTML = `<tr><td colspan="6" class="empty-cell">暂无监控规则</td></tr>`;
    return;
  }
  body.innerHTML = rules
    .map(
      (r) => `
      <tr>
        <td>${escapeHtml(r.name_cn)}</td>
        <td>${typeNames[r.rule_type] || r.rule_type}</td>
        <td>${escapeHtml(r.platform)}</td>
        <td class="tabular">${r.threshold}</td>
        <td><span class="badge ${r.enabled ? "badge-good" : "badge-warn"}">${r.enabled ? "启用" : "暂停"}</span></td>
        <td class="inline-actions">
          <button class="btn btn-xs" data-toggle-rule="${r.id}" data-enabled="${r.enabled ? 1 : 0}" type="button">${r.enabled ? "暂停" : "启用"}</button>
          <button class="btn btn-xs btn-danger" data-del-rule="${r.id}" type="button">删除</button>
        </td>
      </tr>
    `
    )
    .join("");
}

function renderAlertEvents(events, unreadCount) {
  updateTopbarSummary({ unread_alerts: unreadCount, provider_mode: $("providerBadge").textContent.replace("数据源: ", "") });
  const list = $("alertEventsList");
  if (!events.length) {
    list.innerHTML = `<div class="muted small">暂无预警触发记录。你可以添加规则后点击「立即巡检」。</div>`;
    return;
  }
  list.innerHTML = events
    .map(
      (e) => `
      <div class="event-item ${e.is_read ? "" : "unread"}">
        <div class="event-title">
          <span>${escapeHtml(e.title)}</span>
          <span class="muted small tabular">${new Date(e.created_at).toLocaleString()}</span>
        </div>
        <div class="small" style="margin-top:4px;">${escapeHtml(e.message)}</div>
      </div>
    `
    )
    .join("");
}

/* ==================== Holdings ==================== */
async function loadHoldings() {
  try {
    const data = await apiFetch("/api/holdings");
    const s = data.summary || {};
    $("holdActiveCost").textContent = fmtPrice(s.active_cost);
    $("holdEstSteam").textContent = fmtPrice(s.est_steam_net);
    $("holdAvgRatio").textContent = s.active_avg_ratio != null ? fmtRatio(s.active_avg_ratio) : "--";
    $("holdRealizedRatio").textContent = s.sold_avg_ratio != null ? fmtRatio(s.sold_avg_ratio) : "--";

    const body = $("holdingsBody");
    const list = data.holdings || [];
    state.holdingsList = list;
    if (!list.length) {
      body.innerHTML = `<tr><td colspan="7" class="empty-cell">暂无持仓记录，可在「智能推荐」卡片点击「我已买」快速录入</td></tr>`;
      return;
    }

    body.innerHTML = list
      .map((h) => {
        const isSold = h.status === "sold";
        const platLabel = PLATFORM_NAMES[h.buy_platform] || h.buy_platform;
        const lockLabel = isSold
          ? `<span class="badge badge-good">已卖出结算</span>`
          : h.is_unlocked
          ? `<span class="badge badge-good">已解禁，可上架 Steam</span>`
          : `<span class="tabular small">剩余 ${h.remaining_hours} 小时</span>`;

        const ratioCell = isSold
          ? `<span class="tabular ${ratioClass(h.realized_ratio)}">实得 ${fmtRatio(h.realized_ratio)}</span>`
          : `<span class="tabular ${ratioClass(h.est_ratio)}">预估 ${fmtRatio(h.est_ratio)}</span>`;

        return `
          <tr>
            <td>
              <div class="item-title">${escapeHtml(h.name_cn)}</div>
              <div class="item-sub tabular">${escapeHtml(h.market_hash_name)}</div>
            </td>
            <td><span class="badge badge-info">${escapeHtml(platLabel)}</span> × <span class="tabular">${h.quantity}</span></td>
            <td class="tabular">
              <div>${fmtPrice(h.total_cost)}</div>
              <div class="item-sub">单件 ${fmtPrice(h.buy_price)}</div>
            </td>
            <td>
              ${lockLabel}
              ${
                isSold
                  ? ""
                  : `<div class="lock-progress"><div class="lock-progress-fill ${h.is_unlocked ? "done" : ""}" style="width:${h.lock_progress_pct}%"></div></div>`
              }
            </td>
            <td class="tabular">
              <div>${fmtPrice(h.current_steam_sell)}</div>
              <div class="item-sub">预计到手 ${fmtPrice(isSold ? h.sold_net_proceeds : h.est_total_steam_net)}</div>
              ${isSold ? "" : `<div class="guidance-line">秒出 ${fmtPrice(h.instant_sell_price)} · 24h挂 ${fmtPrice(h.recommended_list_price)}</div>`}
            </td>
            <td>${ratioCell}</td>
            <td>
              <div class="inline-actions">
                ${
                  isSold
                    ? ""
                    : `<button class="btn btn-xs btn-primary" data-sell-id="${h.id}" data-sell-name="${escapeHtml(h.name_cn)}" data-sell-price="${h.recommended_list_price || h.current_steam_sell || ""}" data-sell-instant="${h.instant_sell_price || ""}" data-sell-list="${h.recommended_list_price || ""}" type="button">卖出结算</button><button class="btn btn-xs" data-edit-holding="${h.id}" type="button">修改</button>`
                }
                <button class="btn btn-xs btn-danger" data-del-holding="${h.id}" type="button">删除</button>
              </div>
            </td>
          </tr>
        `;
      })
      .join("");
  } catch (err) {
    showToast(err.message);
  }
}

/* ==================== Backtest & 7-Day Test Cases ==================== */
function renderHistoryProgressBanner(hp = {}) {
  const hpEl = $("btHistoryProgress");
  if (!hpEl || hp.deep_items_count == null) return;
  const activeId = document.querySelector(".tab-panel.active")?.id;
  const needPoll = activeId === "tab-backtest" && hp.auto_enrich_enabled && hp.deep_items_count < hp.target_items;
  syncHistoryProgressPolling(needPoll);

  const autoNote = hp.is_history_enriching
    ? "后台正在缓慢扩充中..."
    : hp.auto_enrich_enabled
    ? hp.deep_items_count >= hp.target_items
      ? "已达到设定样本上限"
      : "主行情空闲时每 3 分钟自动缓慢补齐 3 件"
    : "已暂停后台自动扩充";
  const lastTimeNote = hp.last_history_enrich_at
    ? ` · 最近后台扩充 ${new Date(hp.last_history_enrich_at).toLocaleTimeString()}`
    : "";
  hpEl.textContent = `深度 90 天历史库：${hp.deep_items_count} / ${hp.target_items} 件（≥15 天有效样本 ${hp.items_15d_count ?? "--"} 件 · ${autoNote}${lastTimeNote}）`;
}

async function refreshHistoryProgressFromSettings() {
  try {
    const res = await apiFetch("/api/settings");
    const st = res.settings || {};
    renderHistoryProgressBanner({
      deep_items_count: st.history_deep_items,
      items_15d_count: st.history_15d_items,
      target_items: st.history_target_items,
      auto_enrich_enabled: st.history_auto_enrich,
      is_history_enriching: st.is_history_enriching,
      last_history_enrich_at: st.last_history_enrich_at,
      last_history_enrich_msg: st.last_history_enrich_msg,
    });
  } catch (_err) {
    /* ignore transient settings poll errors */
  }
}

async function loadTestCases() {
  refreshHistoryProgressFromSettings();
  try {
    const data = await apiFetch("/api/backtest/cases");
    const s = data.summary || {};
    $("btTotalCases").textContent = String(s.total_cases ?? 0);
    $("btSuccessRate").textContent = s.success_rate_pct != null ? `${s.success_rate_pct}% (${s.success_count}/${s.settled_count})` : "待满7天";
    $("btAvgZhe").textContent = s.avg_actual_zhe != null ? `${s.avg_actual_zhe}折` : "--";
    $("btAvgDrift").textContent = s.avg_ratio_drift != null ? `${s.avg_ratio_drift >= 0 ? "+" : ""}${s.avg_ratio_drift.toFixed(4)}` : "--";

    const body = $("testCasesBody");
    const cases = data.cases || [];
    if (!cases.length) {
      body.innerHTML = `<tr><td colspan="7" class="empty-cell">还没有 7 天验证案例，可点击「收录今日推荐到 7 天验证」或卡片上的「测7天」</td></tr>`;
      return;
    }

    body.innerHTML = cases
      .map((c) => {
        const isSettled = c.status === "settled";
        const progressHtml = isSettled
          ? `<span class="badge badge-info">已结算 (${escapeHtml(c.settle_source || "live")})</span>`
          : c.is_due
          ? `<span class="badge badge-warn">已满${c.hold_days}天 · 待结算</span>`
          : `<span class="tabular small">剩余 ${c.remaining_hours} 小时</span><div class="lock-progress"><div class="lock-progress-fill" style="width:${c.progress_pct}%"></div></div>`;

        const priceCol = isSettled
          ? `<div class="tabular">${fmtPrice(c.actual_steam_sell_price)}</div><div class="item-sub">税后 ${fmtPrice(c.actual_steam_net)}</div>`
          : `<div class="tabular muted">${fmtPrice(c.preview_steam_price)}</div><div class="item-sub">浮算税后 ${fmtPrice(c.preview_steam_net)}</div>`;

        const ratioVal = isSettled ? c.actual_ratio : c.preview_ratio;
        const driftVal = isSettled ? c.ratio_drift : c.preview_drift;
        const driftStr = driftVal != null ? `${driftVal >= 0 ? "+" : ""}${Number(driftVal).toFixed(4)}` : "--";
        const ratioCol = `
          <div class="tabular ${ratioClass(ratioVal)}">${isSettled ? "实得" : "现算"} ${fmtRatio(ratioVal)}</div>
          <div class="item-sub tabular">滑点 ${driftStr}</div>
        `;

        const verdictBadge = isSettled
          ? `<span class="badge ${c.is_success ? "badge-good" : "badge-risk"}">${c.is_success ? "达标成功" : "未达标"}</span>`
          : `<span class="badge ${c.preview_would_succeed ? "badge-good" : "badge-warn"}">${c.preview_would_succeed ? "目前达标" : "暂未达标"}</span>`;

        return `
          <tr>
            <td>
              <div class="item-title">${escapeHtml(c.name_cn)}</div>
              <div class="item-sub tabular">${escapeHtml(c.market_hash_name)}</div>
            </td>
            <td class="tabular">
              <span class="badge badge-info">${escapeHtml(c.buy_platform)}</span> ${fmtPrice(c.buy_price)}
            </td>
            <td>
              <div class="tabular">${fmtRatio(c.predicted_ratio)}</div>
              <div class="item-sub">${escapeHtml(c.predicted_verdict || "")} · ${Number(c.predicted_score || 0).toFixed(0)}分</div>
            </td>
            <td>${progressHtml}</td>
            <td>${priceCol}</td>
            <td>${ratioCol}</td>
            <td>
              <div class="inline-actions">
                ${verdictBadge}
                ${isSettled ? "" : `<button class="btn btn-xs btn-primary" data-settle-case="${c.id}" type="button">按现价结算</button>`}
                <button class="btn btn-xs btn-danger" data-del-case="${c.id}" type="button">删除</button>
              </div>
            </td>
          </tr>
        `;
      })
      .join("");
  } catch (err) {
    showToast(err.message);
  }
}

function renderHistoricalSamplesTable() {
  const res = state.btLastResult;
  if (!res) return;
  const filterKey = state.btCohortFilter || "recommended";
  const samples = (res.samples_by_cohort && res.samples_by_cohort[filterKey]) || res.samples || [];
  const totalInFilter =
    (res.counts_by_cohort && res.counts_by_cohort[filterKey] != null
      ? res.counts_by_cohort[filterKey]
      : res.sample_total_in_filter) ?? samples.length;

  const countLbl = $("btSampleCountLabel");
  if (countLbl) {
    countLbl.textContent = `当前「${BT_COHORT_LABELS[filterKey] || filterKey}」共 ${totalInFilter} 笔，显示最近 ${samples.length} 笔`;
  }

  const body = $("btSamplesBody");
  if (!samples.length) {
    const baseCount = Number((res.baseline_cohort && res.baseline_cohort.count) || 0);
    const maxR = Number(res.max_success_ratio || 0.78);
    if (baseCount === 0) {
      body.innerHTML = `<tr><td colspan="8" class="empty-cell">历史 K 线不足 15 天，请先点击「分层扩充历史库 (+20件)」拉取曲线后重试</td></tr>`;
    } else {
      body.innerHTML = `<tr><td colspan="8" class="empty-cell">当前「${escapeHtml(BT_COHORT_LABELS[filterKey] || filterKey)}」在 ≤ ${(maxR * 10).toFixed(1)} 折门槛下暂无匹配样本（全市场已回测 ${baseCount} 笔，可在上方放宽折扣门槛或点击其他分组查看）</td></tr>`;
    }
    return;
  }

  body.innerHTML = samples
    .map((s) => {
      const errVal = s.sell_price_error_pct;
      const errCls = errVal != null && errVal < -5 ? "text-danger" : "text-success";
      const errStr = errVal != null ? `${errVal >= 0 ? "+" : ""}${errVal}%` : "--";
      const resultHtml = s.is_success
        ? '<span class="badge badge-good">成功</span>'
        : `<span class="badge badge-risk">${escapeHtml(s.failure_reason || "未达标")}</span>`;
      return `
        <tr>
          <td>${escapeHtml(s.name_cn)}</td>
          <td class="tabular small">${escapeHtml(s.entry_date)} → ${escapeHtml(s.exit_date)}</td>
          <td class="tabular">${fmtPrice(s.buy_price)}</td>
          <td class="tabular">${fmtPrice(s.exit_steam_price)}</td>
          <td class="tabular">${Number(s.predicted_ratio).toFixed(4)} → <strong class="${ratioClass(s.actual_ratio)}">${s.actual_zhe}折</strong></td>
          <td class="tabular ${errCls}">${errStr}</td>
          <td><span class="tabular">${Number(s.total_score).toFixed(0)}分</span> · ${s.is_recommended ? '<span class="badge badge-good">推荐组</span>' : '<span class="badge badge-warn">非推荐</span>'}</td>
          <td>${resultHtml}</td>
        </tr>
      `;
    })
    .join("");
}

async function runHistoricalBacktestUI() {
  const btn = $("btnRunHistoricalBt");
  const reqId = ++state.btRequestSeq;
  const maxRatioVal = Number(($("btMaxRatioSelect") && $("btMaxRatioSelect").value) || 0.78);
  btn.disabled = true;
  btn.textContent = "回测计算中...";
  try {
    const res = await apiFetch("/api/backtest/historical", {
      method: "POST",
      body: JSON.stringify({
        hold_days: 7,
        goal: $("btGoalSelect").value || "safe",
        max_success_ratio: maxRatioVal,
        cohort_filter: state.btCohortFilter || "recommended",
        sample_limit: 100,
      }),
    });
    if (reqId !== state.btRequestSeq) return;
    state.btLastResult = res;

    renderHistoryProgressBanner(res.history_progress || {});
    const colHdr = $("btRatioColHeader");
    if (colHdr) {
      colHdr.textContent = `7天达标率 (≤${Number(res.max_success_ratio || maxRatioVal).toFixed(2)}防滑)`;
    }
    if (res.counts_by_cohort) {
      for (const [k, cnt] of Object.entries(res.counts_by_cohort)) {
        const badge = document.querySelector(`[data-bt-cohort-count="${k}"]`);
        if (badge) badge.textContent = String(cnt ?? 0);
      }
    }

    const banner = $("btVerdictBanner");
    banner.className = "notice ok";
    banner.textContent = res.feasibility_verdict;
    banner.classList.remove("hidden");

    const rec = res.recommended_cohort || {};
    const highRec = res.high_score_cohort || {};
    const nonRec = res.non_recommended_cohort || {};
    const base = res.baseline_cohort || {};
    const grid = $("btCohortsGrid");
    grid.classList.remove("hidden");
    grid.innerHTML = `
      <div class="kpi-card">
        <div class="kpi-label">推荐组胜率 (${rec.count || 0}笔)</div>
        <div class="kpi-value tabular text-success">${rec.success_rate_pct != null ? `${rec.success_rate_pct}%` : "--"}</div>
        <div class="item-sub">均 ${rec.avg_actual_zhe ?? "--"} 折 · 实亏本金率 ${rec.principal_loss_rate_pct ?? "--"}%</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">高评分推荐 (≥75分) (${highRec.count || 0}笔)</div>
        <div class="kpi-value tabular text-success">${highRec.success_rate_pct != null ? `${highRec.success_rate_pct}%` : "--"}</div>
        <div class="item-sub">亏折(>0.80) ${highRec.loss_over_080_rate_pct ?? "--"}% · 亏本率 ${highRec.principal_loss_rate_pct ?? "--"}%</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">非推荐组对照组 (${nonRec.count || 0}笔)</div>
        <div class="kpi-value tabular text-warning">${nonRec.success_rate_pct != null ? `${nonRec.success_rate_pct}%` : "--"}</div>
        <div class="item-sub">亏折(>0.80) ${nonRec.loss_over_080_rate_pct ?? "--"}% · 亏本率 ${nonRec.principal_loss_rate_pct ?? "--"}%</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">算法超额收益 / 7日MAE</div>
        <div class="kpi-value tabular ${Number(res.alpha_success_lift || 0) >= 0 ? "text-success" : "text-warning"}">${res.alpha_success_lift != null ? `${res.alpha_success_lift >= 0 ? "+" : ""}${res.alpha_success_lift}%` : "--"}</div>
        <div class="item-sub">全市场 ${res.items_tested} 件 · 推荐 MAE ${rec.mae_sell_price_pct ?? base.mae_sell_price_pct ?? "--"}%</div>
      </div>
    `;

    const bandsCard = $("btScoreBandsCard");
    const bandsBody = $("btScoreBandsBody");
    if (bandsCard && bandsBody) {
      const bandRows = [
        { label: "推荐组 (通过全部风控与折扣)", ...rec },
        { label: "高评分推荐 (≥75分)", ...highRec },
        { label: "非推荐组 (被风控或高折拦截)", ...nonRec },
        ...(res.score_bands || []),
      ];
      bandsBody.innerHTML = bandRows
        .map((b) => {
          const pLoss = b.principal_loss_rate_pct;
          const pCls = pLoss == null ? "" : pLoss <= 1.0 ? "text-success" : pLoss >= 10.0 ? "text-danger" : "text-warning";
          const o80 = b.loss_over_080_rate_pct;
          const o80Cls = o80 == null ? "" : o80 <= 20.0 ? "text-success" : o80 >= 50.0 ? "text-danger" : "text-warning";
          return `
            <tr>
              <td><strong>${escapeHtml(b.label)}</strong></td>
              <td class="tabular">${b.count || 0}</td>
              <td class="tabular">${b.success_rate_pct != null ? `${b.success_rate_pct}%` : "--"}</td>
              <td class="tabular">${b.avg_actual_zhe != null ? `${b.avg_actual_zhe}折` : "--"}</td>
              <td class="tabular ${o80Cls}">${o80 != null ? `${o80}%` : "--"}</td>
              <td class="tabular">${b.heavy_loss_over_085_rate_pct != null ? `${b.heavy_loss_over_085_rate_pct}%` : "--"}</td>
              <td class="tabular ${pCls}"><strong>${pLoss != null ? `${pLoss}%` : "--"}</strong></td>
              <td class="tabular">${b.mae_sell_price_pct != null ? `${b.mae_sell_price_pct}%` : "--"}</td>
            </tr>
          `;
        })
        .join("");
      bandsCard.classList.remove("hidden");
    }

    const vCard = $("btValidationCard");
    if (vCard && res.validation) {
      const val = res.validation || {};
      const ins = val.in_sample || {};
      const oos = val.out_of_sample || {};
      const ga = val.group_a || {};
      const gb = val.group_b || {};
      const fb = res.failure_breakdown || {};
      const fbEntries = Object.entries(fb);
      const fbText = fbEntries.length
        ? fbEntries.map(([k, cnt]) => `${escapeHtml(k)} (${cnt}笔)`).join(" · ")
        : "推荐组无未达标交易";
      const statusBadge =
        val.overfit_status === "low"
          ? '<span class="badge badge-good">泛化稳健 (无明显过拟合)</span>'
          : val.overfit_status === "high"
          ? '<span class="badge badge-risk">过拟合风险偏高</span>'
          : '<span class="badge badge-warn">样本/波动提示</span>';

      vCard.className = `notice ${val.overfit_status === "low" ? "ok" : (val.overfit_status === "high" ? "err" : "")}`;
      vCard.innerHTML = `
        <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:6px;">
          <strong>防过拟合样本外校验 &amp; 未达标原因归因</strong>
          ${statusBadge}
        </div>
        <div class="small tabular" style="display:flex;flex-direction:column;gap:4px;">
          <div>
            <strong>时间前向切分 (Walk-Forward${val.split_date ? ` · 分界 ${escapeHtml(val.split_date)}` : ""})：</strong>
            前期样本内 <strong>${ins.success_rate_pct ?? "--"}%</strong> (${ins.count || 0}笔${val.in_sample_alpha_pct != null ? `, 超额 ${val.in_sample_alpha_pct >= 0 ? "+" : ""}${val.in_sample_alpha_pct}%` : ""}, MAE ${ins.mae_sell_price_pct ?? "--"}%)
            vs 近期样本外(OOS) <strong>${oos.success_rate_pct ?? "--"}%</strong> (${oos.count || 0}笔${val.out_of_sample_alpha_pct != null ? `, 超额 ${val.out_of_sample_alpha_pct >= 0 ? "+" : ""}${val.out_of_sample_alpha_pct}%` : ""}, MAE ${oos.mae_sell_price_pct ?? "--"}%)
          </div>
          <div>
            <strong>跨饰品 A/B 盲测：</strong>
            A 组 <strong>${ga.success_rate_pct ?? "--"}%</strong> (${ga.count || 0}笔)
            vs B 组 <strong>${gb.success_rate_pct ?? "--"}%</strong> (${gb.count || 0}笔)
            ${val.ab_win_gap_pct != null ? `· 组间差 ${val.ab_win_gap_pct}%` : ""}
            · 评估：${escapeHtml(val.overfit_summary || "")}
          </div>
          <div>
            <strong>推荐组未达标主因分布：</strong>${fbText}
          </div>
        </div>
      `;
      vCard.classList.remove("hidden");
    }

    renderHistoricalSamplesTable();
  } catch (err) {
    if (reqId === state.btRequestSeq) showToast(err.message);
  } finally {
    if (reqId === state.btRequestSeq) {
      btn.disabled = false;
      btn.textContent = "运行历史 7 天回测";
    }
  }
}

/* ==================== Settings ==================== */
function renderRollingCacheHint(st) {
  syncAutofillPolling(Boolean(st.is_autofilling));
  const hint = $("rollingCacheHint");
  if (!hint) return;
  const cached = st.cached_items_count ?? 0;
  const target = st.catalog_target_items ?? 2000;
  const mins = st.poll_interval_minutes ?? 15;
  const nextPage = st.csqaq_page_cursor ?? 1;
  const totalPages = st.total_sync_pages ?? 4;
  if (st.is_autofilling) {
    hint.textContent = `后台正在自动补齐中（当前 ${cached}/${target} 件），达到上限后将自动转为每 ${mins} 分钟循环更新，无需手动操作。`;
  } else if (cached >= target) {
    hint.textContent = `已自动缓存至上限（${cached}/${target} 件）；后台每隔 ${mins} 分钟自动滚动更新一批旧行情（下次：第 ${nextPage}/${totalPages} 批） · 深度 90 天历史库 ${st.history_deep_items ?? "--"}/${st.history_target_items ?? 300} 件。`;
  } else {
    hint.textContent = `当前本地已缓存 ${cached}/${target} 件；启动软件或调大上限后会自动温和补齐至上限，随后每 ${mins} 分钟循环更新 · 深度 90 天历史库 ${st.history_deep_items ?? "--"}/${st.history_target_items ?? 300} 件。`;
  }
}

async function loadSettings() {
  try {
    syncThemeIcons();
    const data = await apiFetch("/api/settings");
    const st = data.settings || {};
    $("settingProviderMode").value = st.provider_mode || "hybrid";
    $("settingCsqaqToken").value = st.csqaq_token_masked || "";
    $("settingSteamdtKey").value = st.steamdt_api_key_masked || "";
    $("settingPollMinutes").value = st.poll_interval_minutes || 15;
    $("settingCatalogTarget").value = String(st.catalog_target_items || 2000);
    $("settingSyncBatchSize").value = String(st.sync_batch_size || 500);
    $("settingHistoryTarget").value = String(st.history_target_items || 300);
    $("settingHistoryAutoEnrich").checked = st.history_auto_enrich !== false;
    $("settingWebhookUrl").value = st.webhook_url || "";
    $("settingAutoStart").checked = Boolean(st.auto_start);
    $("settingMinimizeToTray").checked = st.minimize_to_tray !== false;
    const ipEl = $("csqaqIpStatusText");
    if (ipEl) ipEl.textContent = st.csqaq_ip_status || "动态宽带 IP 变动时，系统会自动重新绑定白名单。";
    renderRollingCacheHint(st);
  } catch (err) {
    showToast(err.message);
  }
}

async function saveSettings(syncAfter = false) {
  try {
    const payload = {
      provider_mode: $("settingProviderMode").value,
      csqaq_token: $("settingCsqaqToken").value,
      steamdt_api_key: $("settingSteamdtKey").value,
      poll_interval_minutes: Number($("settingPollMinutes").value || 15),
      catalog_target_items: Number($("settingCatalogTarget").value || 2000),
      sync_batch_size: Number($("settingSyncBatchSize").value || 500),
      history_target_items: Number($("settingHistoryTarget").value || 300),
      history_auto_enrich: $("settingHistoryAutoEnrich").checked,
      webhook_url: $("settingWebhookUrl").value,
      auto_start: $("settingAutoStart").checked,
      minimize_to_tray: $("settingMinimizeToTray").checked,
    };
    const res = await apiFetch("/api/settings", { method: "PUT", body: JSON.stringify(payload) });
    if (res.settings) renderRollingCacheHint(res.settings);
    showToast("设置已保存");
    if (syncAfter) {
      await triggerManualSync();
    } else {
      await loadSmartPicks();
    }
  } catch (err) {
    showToast(err.message);
  }
}

async function testProviderConn(provider, tokenInputId) {
  const banner = $("providerTestResult");
  banner.className = "notice";
  banner.textContent = `正在测试 ${provider} 连通性...`;
  banner.classList.remove("hidden");
  try {
    const res = await apiFetch("/api/settings/test-provider", {
      method: "POST",
      body: JSON.stringify({ provider, token: $(tokenInputId).value }),
    });
    banner.className = `notice ${res.ok ? "ok" : "err"}`;
    banner.textContent = res.message || (res.ok ? "连接成功" : "连接失败");
  } catch (err) {
    banner.className = "notice err";
    banner.textContent = err.message;
  }
}

async function triggerManualSync() {
  const btn = $("btnManualSync");
  btn.disabled = true;
  const span = btn.querySelector("span");
  if (span) span.textContent = "同步中...";
  try {
    const res = await apiFetch("/api/settings/sync", { method: "POST" });
    showToast(res.message || "同步完成");
    if (res.triggered_alerts > 0 && "Notification" in window && Notification.permission === "granted") {
      new Notification("Steam 倒余额助手预警", {
        body: `本次刷新触发了 ${res.triggered_alerts} 条价格/挂刀比例提醒`,
      });
    }
    await loadSmartPicks();
    await loadRecommendations();
  } catch (err) {
    showToast(err.message);
  } finally {
    btn.disabled = false;
    if (span) span.textContent = "立即刷新";
  }
}

function ensureItemOption(selectEl, hashName, nameCn) {
  if (!selectEl || !hashName) return;
  const exists = Array.from(selectEl.options).some((opt) => opt.value === hashName);
  if (!exists) {
    const opt = document.createElement("option");
    opt.value = hashName;
    opt.textContent = `${nameCn || hashName} (${hashName})`;
    selectEl.appendChild(opt);
  }
  selectEl.value = hashName;
}

async function recordHoldingFromItem(item) {
  const buyPlat = item.best_platform || "uuyp";
  const buyPrice = Number(item.best_buy_price || item.steam_sell_price || 1);
  ensureItemOption($("holdingItemSelect"), item.market_hash_name, item.name_cn);
  $("holdingPlatform").value = buyPlat;
  $("holdingBuyPrice").value = buyPrice;
  $("holdingQty").value = 1;

  try {
    await apiFetch("/api/holdings", {
      method: "POST",
      body: JSON.stringify({
        market_hash_name: item.market_hash_name,
        name_cn: item.name_cn || item.market_hash_name,
        buy_platform: buyPlat,
        buy_price: buyPrice,
        quantity: 1,
        trade_lock_days: 7,
        note: "一键记入 7 天冷却追踪",
      }),
    });
    document.querySelector('.nav-item[data-tab="holdings"]').click();
    await loadHoldings();
    showToast(`已将 ${item.name_cn} 记入冷却账本并开启 7 天倒计时（可点「修改」调整单价/数量）`);
  } catch (err) {
    document.querySelector('.nav-item[data-tab="holdings"]').click();
    showToast(`记录失败: ${err.message}`);
  }
}

function wireEvents() {
  $("btnThemeToggle").addEventListener("click", toggleLightDark);
  $("settingThemePref").addEventListener("change", (e) => applyTheme(e.target.value));
  $("settingUiStyle").addEventListener("change", (e) => applyStyle(e.target.value));
  $("btnManualSync").addEventListener("click", triggerManualSync);

  let budgetTimer = null;
  $("smartBudgetInput").addEventListener("input", () => {
    clearTimeout(budgetTimer);
    budgetTimer = setTimeout(() => {
      state.smartBudget = Math.max(10, Number($("smartBudgetInput").value || 500));
      document.querySelectorAll("#quickBudgetBtns .seg-btn").forEach((p) => {
        p.classList.toggle("active", Number(p.dataset.budget) === state.smartBudget);
      });
      loadSmartPicks();
    }, 220);
  });

  document.querySelectorAll("#quickBudgetBtns .seg-btn").forEach((pill) => {
    pill.addEventListener("click", () => {
      state.smartBudget = Number(pill.dataset.budget);
      $("smartBudgetInput").value = state.smartBudget;
      document.querySelectorAll("#quickBudgetBtns .seg-btn").forEach((p) => p.classList.toggle("active", p === pill));
      loadSmartPicks();
    });
  });

  document.querySelectorAll("#smartGoalPills .seg-btn").forEach((pill) => {
    pill.addEventListener("click", () => {
      state.smartGoal = pill.dataset.goal;
      document.querySelectorAll("#smartGoalPills .seg-btn").forEach((p) => p.classList.toggle("active", p === pill));
      loadSmartPicks();
    });
  });

  $("smartPlatformSelect").addEventListener("change", () => {
    state.smartPlatform = $("smartPlatformSelect").value;
    loadSmartPicks();
  });

  const jumpTierBtn = $("btnJumpBestTier");
  if (jumpTierBtn) {
    jumpTierBtn.addEventListener("click", () => {
      const nextR = Number(jumpTierBtn.dataset.targetRatio || 0.80);
      state.smartMaxRatio = nextR;
      localStorage.setItem(RATIO_KEY, String(nextR));
      syncSmartDiscountPills();
      loadSmartPicks();
    });
  }

  syncSmartDiscountPills();
  document.querySelectorAll("#smartDiscountPills .seg-btn").forEach((pill) => {
    pill.addEventListener("click", () => {
      const nextR = Number(pill.dataset.ratio || 0.75);
      state.smartMaxRatio = nextR;
      localStorage.setItem(RATIO_KEY, String(nextR));
      syncSmartDiscountPills();
      loadSmartPicks();
    });
  });

  $("smartIncludeCheapCases").addEventListener("change", () => {
    state.smartIncludeCheapCases = $("smartIncludeCheapCases").checked;
    loadSmartPicks();
  });

  $("smartPicksGrid").addEventListener("click", async (e) => {
    const holdBtn = e.target.closest("button[data-smart-hold]");
    const testBtn = e.target.closest("button[data-smart-test]");
    const detailBtn = e.target.closest("button[data-smart-detail]");
    if (holdBtn) {
      const name = decodeURIComponent(holdBtn.dataset.smartHold);
      const item = state.smartPicks.find((x) => x.market_hash_name === name);
      if (item) {
        holdBtn.disabled = true;
        await recordHoldingFromItem(item);
        holdBtn.disabled = false;
      }
    } else if (testBtn) {
      const name = decodeURIComponent(testBtn.dataset.smartTest);
      const item = state.smartPicks.find((x) => x.market_hash_name === name);
      if (item) {
        try {
          await apiFetch("/api/backtest/cases", {
            method: "POST",
            body: JSON.stringify({
              market_hash_name: item.market_hash_name,
              buy_platform: item.best_platform,
              buy_price: item.best_buy_price,
              goal: state.smartGoal,
              max_ratio: state.smartMaxRatio || 0.78,
              note: "来自首页推荐卡片一键测试",
            }),
          });
          showToast(`已将 ${item.name_cn} 加入「算法验证」，7 天后自动检验`);
        } catch (err) {
          showToast(err.message);
        }
      }
    } else if (detailBtn) {
      openItemDetail(decodeURIComponent(detailBtn.dataset.smartDetail));
    }
  });

  document.querySelectorAll("#strategyPills .seg-btn").forEach((pill) => {
    pill.addEventListener("click", () => {
      state.strategy = pill.dataset.strategy;
      document.querySelectorAll("#strategyPills .seg-btn").forEach((p) => p.classList.toggle("active", p === pill));
      loadRecommendations(true);
    });
  });

  document.querySelectorAll("th.sortable").forEach((th) => {
    th.addEventListener("click", () => {
      const field = th.dataset.sort;
      if (state.sortBy === field) {
        state.sortDir = state.sortDir === "desc" ? "asc" : "desc";
      } else {
        state.sortBy = field;
        state.sortDir = field === "ratio_clearing" || field === "ratio_sell" || field === "ratio_buy" || field === "cv_14d" ? "asc" : "desc";
      }
      document.querySelectorAll("th.sortable").forEach((el) => el.classList.toggle("active-sort", el === th));
      loadRecommendations(true);
    });
  });

  $("btnApplyFilters").addEventListener("click", () => loadRecommendations(true));
  $("filterPlatform").addEventListener("change", () => loadRecommendations(true));
  if ($("filterMinTier")) {
    $("filterMinTier").addEventListener("change", () => loadRecommendations(true));
  }
  $("filterHideHighRisk").addEventListener("change", () => loadRecommendations(true));
  $("filterSearch").addEventListener("keydown", (e) => { if (e.key === "Enter") loadRecommendations(true); });
  $("btnResetFilters").addEventListener("click", () => {
    $("filterPlatform").value = "best";
    if ($("filterMinTier")) $("filterMinTier").value = "";
    $("filterMinPrice").value = "";
    $("filterMaxPrice").value = "";
    $("filterMaxRatio").value = "";
    $("filterMinVolume").value = "";
    $("filterSearch").value = "";
    $("filterHideHighRisk").checked = false;
    loadRecommendations(true);
  });

  $("btnPrevPage").addEventListener("click", () => {
    if (state.page > 1) {
      state.page -= 1;
      loadRecommendations(false);
    }
  });
  $("btnNextPage").addEventListener("click", () => {
    if (state.page < state.totalPages) {
      state.page += 1;
      loadRecommendations(false);
    }
  });

  $("recommendationsBody").addEventListener("click", async (e) => {
    const btn = e.target.closest("button[data-action]");
    if (!btn) return;
    const hashName = decodeURIComponent(btn.dataset.name);
    const item = state.items.find((x) => x.market_hash_name === hashName);
    const action = btn.dataset.action;

    if (action === "detail") {
      openItemDetail(hashName);
    } else if (action === "quick-hold" && item) {
      btn.disabled = true;
      await recordHoldingFromItem(item);
      btn.disabled = false;
    } else if (action === "quick-alert" && item) {
      document.querySelector('.nav-item[data-tab="alerts"]').click();
      ensureItemOption($("alertItemSelect"), item.market_hash_name, item.name_cn);
      $("alertRuleType").value = "ratio_below";
      const curEffR = item.ratio_clearing || item.ratio_sell;
      $("alertThreshold").value = curEffR ? Math.max(0.5, Number((curEffR - 0.02).toFixed(2))) : 0.72;
      showToast(`已选中 ${item.name_cn}，请设置阈值后添加规则`);
    }
  });

  document.querySelectorAll("[data-close-modal]").forEach((el) => {
    el.addEventListener("click", () => closeModal(el.dataset.closeModal));
  });
  $("btnVerifySteam").addEventListener("click", verifyCurrentItemSteam);

  $("btnNotifyPerm").addEventListener("click", async () => {
    if (!("Notification" in window)) { showToast("当前浏览器不支持桌面通知"); return; }
    const perm = await Notification.requestPermission();
    showToast(perm === "granted" ? "已开启桌面提醒" : `通知权限状态: ${perm}`);
  });

  $("btnEvalAlerts").addEventListener("click", async () => {
    const res = await apiFetch("/api/alerts/evaluate", { method: "POST" });
    showToast(`巡检完成，新触发 ${res.triggered_count} 条预警`);
    await loadAlerts();
  });

  $("btnReadAllAlerts").addEventListener("click", async () => {
    await apiFetch("/api/alerts/events/read-all", { method: "POST" });
    await loadAlerts();
  });

  $("alertRuleForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      await apiFetch("/api/alerts/rules", {
        method: "POST",
        body: JSON.stringify({
          market_hash_name: $("alertItemSelect").value,
          rule_type: $("alertRuleType").value,
          platform: $("alertPlatform").value,
          threshold: Number($("alertThreshold").value),
          note: $("alertNote").value,
        }),
      });
      $("alertNote").value = "";
      showToast("监控规则已添加");
      await loadAlerts();
    } catch (err) {
      showToast(err.message);
    }
  });

  $("alertRulesBody").addEventListener("click", async (e) => {
    const toggleBtn = e.target.closest("button[data-toggle-rule]");
    const delBtn = e.target.closest("button[data-del-rule]");
    if (toggleBtn) {
      await apiFetch(`/api/alerts/rules/${toggleBtn.dataset.toggleRule}`, {
        method: "PATCH",
        body: JSON.stringify({ enabled: toggleBtn.dataset.enabled !== "1" }),
      });
      await loadAlerts();
    } else if (delBtn) {
      await apiFetch(`/api/alerts/rules/${delBtn.dataset.delRule}`, { method: "DELETE" });
      await loadAlerts();
    }
  });

  $("holdingForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      await apiFetch("/api/holdings", {
        method: "POST",
        body: JSON.stringify({
          market_hash_name: $("holdingItemSelect").value,
          buy_platform: $("holdingPlatform").value,
          buy_price: Number($("holdingBuyPrice").value),
          quantity: Number($("holdingQty").value || 1),
          trade_lock_days: Number($("holdingLockDays").value || 7),
          note: $("holdingNote").value,
        }),
      });
      $("holdingNote").value = "";
      showToast("持仓记录已保存");
      await loadHoldings();
    } catch (err) {
      showToast(err.message);
    }
  });

  $("holdingsBody").addEventListener("click", async (e) => {
    const sellBtn = e.target.closest("button[data-sell-id]");
    const editBtn = e.target.closest("button[data-edit-holding]");
    const delBtn = e.target.closest("button[data-del-holding]");
    if (sellBtn) {
      $("sellHoldingId").value = sellBtn.dataset.sellId;
      $("sellItemLabel").textContent = `饰品: ${sellBtn.dataset.sellName}`;
      $("sellSteamPrice").value = sellBtn.dataset.sellPrice || "";
      $("sellNetOverride").value = "";
      const qWrap = $("sellQuickPriceBtns");
      if (qWrap) {
        const instP = sellBtn.dataset.sellInstant;
        const listP = sellBtn.dataset.sellList;
        const btns = [];
        if (instP) btns.push(`<button class="btn btn-xs" type="button" data-fill-sell="${instP}">填秒出价 ¥${Number(instP).toFixed(2)}</button>`);
        if (listP) btns.push(`<button class="btn btn-xs" type="button" data-fill-sell="${listP}">填24h挂单价 ¥${Number(listP).toFixed(2)}</button>`);
        qWrap.innerHTML = btns.join("");
        qWrap.querySelectorAll("button[data-fill-sell]").forEach((b) => {
          b.addEventListener("click", () => { $("sellSteamPrice").value = b.dataset.fillSell; });
        });
      }
      openModal("sellModal");
    } else if (editBtn) {
      const hId = Number(editBtn.dataset.editHolding);
      const h = state.holdingsList.find((x) => x.id === hId);
      if (!h) return;
      $("editHoldingId").value = String(h.id);
      $("editHoldingLabel").textContent = `饰品: ${h.name_cn}`;
      $("editHoldingPlatform").value = h.buy_platform || "uuyp";
      $("editHoldingPrice").value = h.buy_price;
      $("editHoldingQty").value = h.quantity || 1;
      $("editHoldingLockDays").value = h.trade_lock_days ?? 7;
      $("editHoldingNote").value = h.note || "";
      openModal("editHoldingModal");
    } else if (delBtn) {
      await apiFetch(`/api/holdings/${delBtn.dataset.delHolding}`, { method: "DELETE" });
      await loadHoldings();
    }
  });

  $("editHoldingForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const id = $("editHoldingId").value;
    try {
      await apiFetch(`/api/holdings/${id}`, {
        method: "PATCH",
        body: JSON.stringify({
          buy_platform: $("editHoldingPlatform").value,
          buy_price: Number($("editHoldingPrice").value),
          quantity: Number($("editHoldingQty").value || 1),
          trade_lock_days: Number($("editHoldingLockDays").value ?? 7),
          note: $("editHoldingNote").value,
        }),
      });
      closeModal("editHoldingModal");
      showToast("持仓信息已更新");
      await loadHoldings();
    } catch (err) {
      showToast(err.message);
    }
  });

  $("sellForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const id = $("sellHoldingId").value;
    const overrideVal = $("sellNetOverride").value.trim();
    try {
      await apiFetch(`/api/holdings/${id}/sell`, {
        method: "POST",
        body: JSON.stringify({
          sold_steam_price: Number($("sellSteamPrice").value),
          sold_net_proceeds: overrideVal ? Number(overrideVal) : null,
        }),
      });
      closeModal("sellModal");
      showToast("已结算并更新实现比例");
      await loadHoldings();
    } catch (err) {
      showToast(err.message);
    }
  });

  $("settingsForm").addEventListener("submit", (e) => { e.preventDefault(); saveSettings(false); });
  $("btnSettingsSync").addEventListener("click", () => saveSettings(true));
  $("btnTestCsqaq").addEventListener("click", () => testProviderConn("csqaq", "settingCsqaqToken"));
  const bindIpBtn = $("btnBindCsqaqIp");
  if (bindIpBtn) {
    bindIpBtn.addEventListener("click", async () => {
      bindIpBtn.disabled = true;
      try {
        const res = await apiFetch("/api/settings/bind-csqaq-ip", { method: "POST" });
        const banner = $("providerTestResult");
        if (banner) {
          banner.className = `notice ${res.ok ? "ok" : "err"}`;
          banner.textContent = res.message || (res.ok ? "IP 白名单已绑定" : "绑定失败");
          banner.classList.remove("hidden");
        }
        if ($("csqaqIpStatusText")) $("csqaqIpStatusText").textContent = res.message || "";
        showToast(res.message || "操作完成");
      } catch (err) {
        showToast(err.message);
      } finally {
        bindIpBtn.disabled = false;
      }
    });
  }
  $("btnTestSteamdt").addEventListener("click", () => testProviderConn("steamdt", "settingSteamdtKey"));

  $("btnCaptureTop3").addEventListener("click", async () => {
    try {
      const res = await apiFetch("/api/backtest/cases/capture-top", {
        method: "POST",
        body: JSON.stringify({
          top_n: 3,
          budget: state.smartBudget || 500,
          goal: state.smartGoal || "safe",
          platform: state.smartPlatform || "best",
          max_ratio: state.smartMaxRatio || 0.75,
        }),
      });
      showToast(`已收录 ${res.captured_count} 个推荐到 7 天验证列表`);
      await loadTestCases();
    } catch (err) {
      showToast(err.message);
    }
  });

  $("btnSettleDue").addEventListener("click", async () => {
    const res = await apiFetch("/api/backtest/cases/settle-due", { method: "POST" });
    showToast(`已完成 ${res.settled_count} 个到期测试案例的结算`);
    await loadTestCases();
  });

  $("btnEnrichHistory").addEventListener("click", async () => {
    const btn = $("btnEnrichHistory");
    btn.disabled = true;
    btn.textContent = "分层拉取中(约45秒)...";
    try {
      const res = await apiFetch("/api/backtest/enrich-history", {
        method: "POST",
        body: JSON.stringify({ limit: 20 }),
      });
      showToast(res.message || "历史样本已扩充");
      await runHistoricalBacktestUI();
    } catch (err) {
      showToast(err.message);
    } finally {
      btn.disabled = false;
      btn.textContent = "分层扩充历史库 (+20件)";
    }
  });

  $("btnRunHistoricalBt").addEventListener("click", runHistoricalBacktestUI);
  $("btGoalSelect").addEventListener("change", runHistoricalBacktestUI);
  if ($("btMaxRatioSelect")) {
    $("btMaxRatioSelect").addEventListener("change", runHistoricalBacktestUI);
  }

  document.querySelectorAll("#btCohortPills .seg-btn").forEach((pill) => {
    pill.addEventListener("click", () => {
      state.btCohortFilter = pill.dataset.cohort || "recommended";
      document.querySelectorAll("#btCohortPills .seg-btn").forEach((p) => p.classList.toggle("active", p === pill));
      if (state.btLastResult) {
        renderHistoricalSamplesTable();
      } else {
        runHistoricalBacktestUI();
      }
    });
  });

  $("testCasesBody").addEventListener("click", async (e) => {
    const settleBtn = e.target.closest("button[data-settle-case]");
    const delBtn = e.target.closest("button[data-del-case]");
    if (settleBtn) {
      await apiFetch(`/api/backtest/cases/${settleBtn.dataset.settleCase}/settle`, {
        method: "POST",
        body: JSON.stringify({ verify_live_steam: false }),
      });
      showToast("已按当前 Steam 市场价结算该案例");
      await loadTestCases();
    } else if (delBtn) {
      await apiFetch(`/api/backtest/cases/${delBtn.dataset.delCase}`, { method: "DELETE" });
      await loadTestCases();
    }
  });
}

document.addEventListener("DOMContentLoaded", () => {
  syncThemeIcons();
  initTabs();
  wireEvents();
  loadSmartPicks();
  loadRecommendations();
});
