/** Smart Picks workbench view — thermometer, 4 tracks, 7 tiers, budget plan & 4-cell cards. */

import { apiFetch } from "../core/api.js";
import { escapeHtml, fmtCny, fmtPct, fmtRatio, fmtZhe, ratioToneClass } from "../core/format.js";
import { writeQueryState } from "../core/router.js";
import { getState, setState } from "../core/store.js";
import { iconSvg } from "../components/icons.js";
import { showToast } from "../components/toast.js";

const TRACK_INFO = {
  safe: "S/A 级硬通货，严格价差 ≤12%",
  instant: "按最高求购秒出折数筛选（深度 ≥100）",
  fast: "S 级或 DOI ≤6 天的极速 A 级",
  cheap: "S/A/B 级均衡优选（价差 ≤16%）",
};

function renderThermometer(tm = {}, currentMaxRatio = 0.80) {
  const bar = document.getElementById("macroThermometerBar");
  if (!bar) return;
  const regime = tm.regime || "choppy";
  const badgeCls = regime === "healthy" ? "badge-good" : regime === "bear" ? "badge-danger" : "badge-warn";
  const bestSafe = tm.best_safe_ratio;
  const bestInst = tm.best_instant_ratio;
  const jumpBtn = document.getElementById("btnJumpBestTier");

  const stats = [];
  if (tm.broad_index != null) stats.push(`<span class="thermo-stat">宽基 <strong>${Number(tm.broad_index).toFixed(1)}</strong></span>`);
  if (tm.chg_1d_pct != null) stats.push(`<span class="thermo-stat">1日 <strong>${fmtPct(tm.chg_1d_pct, true)}</strong></span>`);
  if (tm.chg_7d_pct != null) stats.push(`<span class="thermo-stat">7日 <strong>${fmtPct(tm.chg_7d_pct, true)}</strong></span>`);
  if (tm.greedy_score != null) stats.push(`<span class="thermo-stat">情绪 <strong>${Number(tm.greedy_score).toFixed(0)} ${escapeHtml(tm.greedy_label || "")}</strong></span>`);
  if (bestSafe != null) stats.push(`<span class="thermo-stat">稳健最低 <strong>${fmtZhe(bestSafe)}</strong></span>`);
  if (bestInst != null) stats.push(`<span class="thermo-stat">秒出最低 <strong>${fmtZhe(bestInst)}</strong></span>`);

  const textEl = document.getElementById("thermoLabel");
  const badgeEl = document.getElementById("thermoBadge");
  const statsEl = document.getElementById("thermoStats");
  if (badgeEl) {
    badgeEl.className = `badge ${badgeCls}`;
    badgeEl.textContent = regime === "healthy" ? "行情健康" : regime === "bear" ? "下跌警戒" : "现金盘偏强";
  }
  if (textEl) textEl.textContent = tm.label || "等待大盘数据…";
  if (statsEl) statsEl.innerHTML = stats.join("");

  if (jumpBtn) {
    const presets = [0.70, 0.75, 0.78, 0.80, 0.82, 0.85, 0.88];
    const targetTier = bestSafe != null ? presets.find((p) => p >= bestSafe) : null;
    if (targetTier && targetTier > currentMaxRatio) {
      jumpBtn.hidden = false;
      jumpBtn.dataset.targetRatio = targetTier.toFixed(2);
      jumpBtn.textContent = `切换至 ≤${(targetTier * 10).toFixed(1)}折`;
    } else {
      jumpBtn.hidden = true;
    }
  }
}

function updateTierCounts(counts = []) {
  const map = new Map(counts.map((c) => [Number(c.max_ratio).toFixed(2), Number(c.count || 0)]));
  document.querySelectorAll("[data-ratio]").forEach((btn) => {
    const r = Number(btn.getAttribute("data-ratio")).toFixed(2);
    const cnt = map.get(r);
    const cEl = btn.querySelector(".seg-count");
    if (cEl) cEl.textContent = cnt != null ? String(cnt) : "0";
  });
}

function renderBudgetPlan(plan) {
  const box = document.getElementById("budgetPlanBox");
  if (!box) return;
  if (!plan || !plan.allocations || !plan.allocations.length) {
    box.hidden = true;
    return;
  }
  box.hidden = false;
  box.innerHTML = `
    <div class="card-header" style="margin-bottom:8px;">
      <div>
        <div class="card-title">推荐预算分仓</div>
        <div class="card-subtitle tabular">投入 ${fmtCny(plan.total_cost)} · 预计税后 ${fmtCny(plan.est_steam_net)} · 净赚 ${fmtCny(plan.est_savings)} · 综合 ${fmtZhe(plan.effective_ratio)}</div>
      </div>
      <span class="badge badge-accent tabular">余 ${fmtCny(plan.remaining_budget)}</span>
    </div>
    <div class="alloc-list">
      ${plan.allocations
        .map(
          (a) =>
            `<div class="alloc-chip"><strong>${escapeHtml(a.name_cn)}</strong><span class="text-muted">×${a.qty}</span><span class="tabular">${fmtCny(a.subtotal_cost)}</span></div>`
        )
        .join("")}
    </div>
  `;
}

function renderPickCard(it, isNearMiss = false) {
  const primaryRatio = it.ratio_safe_7d ?? it.ratio_exec ?? it.ratio_sell;
  const platUrl = (it.links && it.best_platform && it.links[it.best_platform]) || (it.links && it.links.steam) || "#";
  const imgSrc = it.image_url || "/static/assets/app_icon.png";
  const doiStr =
    it.turnover_days_doi != null && it.turnover_days_doi < 999
      ? `${Number(it.turnover_days_doi).toFixed(1)} 天${it.is_daily_sales_estimated ? "(估)" : "(实)"}`
      : "待核验";
  const tierBadge =
    it.liquidity_tier === "S" || it.liquidity_tier === "A"
      ? "badge-good"
      : it.liquidity_tier === "B"
      ? "badge-accent"
      : "badge-warn";
  const posTags = (it.positive_tags || []).slice(0, 3).map((t) => `<span class="badge badge-good">${escapeHtml(t)}</span>`).join("");
  const riskTags = (it.risk_tags || []).slice(0, 2).map((t) => `<span class="badge badge-warn">${escapeHtml(t)}</span>`).join("");

  return `
    <article class="pick-card ${isNearMiss ? "is-near-miss" : ""}">
      <div class="pick-head">
        <img class="item-thumb" src="${escapeHtml(imgSrc)}" width="56" height="42" loading="lazy" alt="" onerror="this.onerror=null;this.src='/static/assets/app_icon.png';this.classList.add('is-fallback')" />
        <div class="pick-title-col">
          <div class="pick-name" title="${escapeHtml(it.name_cn)}">${escapeHtml(it.name_cn)}</div>
          <div class="pick-sub" title="${escapeHtml(it.market_hash_name)}">${escapeHtml(it.market_hash_name)}</div>
        </div>
        <div class="pick-ratio-col">
          <div class="pick-ratio ${ratioToneClass(primaryRatio)}">${fmtZhe(primaryRatio)}</div>
          <div class="pick-score">评分 ${Number(it.total_score || 0).toFixed(0)} · ${escapeHtml(it.liquidity_tier || "D")}级</div>
        </div>
      </div>

      <div class="pick-tags">
        <span class="badge ${tierBadge}">${escapeHtml(it.liquidity_tier || "D")} 级流通</span>
        ${isNearMiss ? '<span class="badge badge-info">候补超折</span>' : ""}
        ${posTags}${riskTags}
      </div>

      <div class="pick-metrics">
        <div class="pick-metric">
          <span class="pick-metric-label">${escapeHtml(it.best_platform_label || "买入")} 底价</span>
          <span class="pick-metric-val">${fmtCny(it.best_buy_price)}</span>
          <span class="pick-metric-sub">深度 ${it.tp_depth ?? "--"}</span>
        </div>
        <div class="pick-metric">
          <span class="pick-metric-label">7日稳健税后</span>
          <span class="pick-metric-val text-good">${fmtCny(it.predicted_steam_net_7d || it.steam_net_sell)}</span>
          <span class="pick-metric-sub">24h挂 ${fmtCny(it.recommended_list_price)}</span>
        </div>
        <div class="pick-metric">
          <span class="pick-metric-label">均价折 / 秒出折</span>
          <span class="pick-metric-val">${fmtZhe(it.ratio_exec)}</span>
          <span class="pick-metric-sub">秒出 ${it.ratio_buy != null ? fmtZhe(it.ratio_buy) : "待补"}</span>
        </div>
        <div class="pick-metric">
          <span class="pick-metric-label">周转(DOI) / 件数</span>
          <span class="pick-metric-val">${escapeHtml(doiStr)}</span>
          <span class="pick-metric-sub">建议 ${it.recommended_qty || 1} 件 (${fmtCny(it.plan_cost)})</span>
        </div>
      </div>

      <p class="pick-advice">${escapeHtml(it.plain_advice || "")}</p>

      <div class="pick-actions">
        <a class="btn btn-primary btn-sm" href="${escapeHtml(platUrl)}" target="_blank" rel="noopener noreferrer">
          去${escapeHtml(it.best_platform_label || "购买")} ${iconSvg("external", "icon-sm")}
        </a>
        <button class="btn btn-sm" type="button" data-action="buy" data-hash="${escapeHtml(it.market_hash_name)}">我已买</button>
        <button class="btn btn-sm" type="button" data-action="case" data-hash="${escapeHtml(it.market_hash_name)}">测7天</button>
        <button class="btn btn-sm" type="button" data-action="detail" data-hash="${escapeHtml(it.market_hash_name)}">走势</button>
      </div>
    </article>
  `;
}

export function syncSmartControlUI() {
  const s = getState();
  const budgetEl = document.getElementById("smartBudgetInput");
  const platEl = document.getElementById("smartPlatformSelect");
  const cheapEl = document.getElementById("smartIncludeCheapCases");
  const hintEl = document.getElementById("smartTrackHint");
  if (budgetEl && document.activeElement !== budgetEl) budgetEl.value = String(s.budget);
  if (platEl) platEl.value = s.platform;
  if (cheapEl) cheapEl.checked = Boolean(s.includeCheapCases);
  if (hintEl) hintEl.textContent = TRACK_INFO[s.goal] || "";
  document.querySelectorAll("[data-goal]").forEach((btn) => {
    btn.classList.toggle("active", btn.getAttribute("data-goal") === s.goal);
  });
  document.querySelectorAll("[data-ratio]").forEach((btn) => {
    btn.classList.toggle("active", Math.abs(Number(btn.getAttribute("data-ratio")) - s.maxRatio) < 0.001);
  });
}

export async function loadSmartPicks(callbacks = {}) {
  const s = getState();
  syncSmartControlUI();
  const grid = document.getElementById("smartPicksGrid");
  const nearBox = document.getElementById("nearMissSection");
  const nearGrid = document.getElementById("nearMissGrid");
  if (grid) grid.innerHTML = `<div class="empty-state"><h3>正在筛选硬通货…</h3></div>`;

  try {
    const qs = new URLSearchParams({
      budget: String(s.budget),
      goal: s.goal,
      platform: s.platform,
      max_ratio: s.maxRatio.toFixed(2),
      include_cheap_cases: String(Boolean(s.includeCheapCases)),
    });
    const res = await apiFetch(`/api/market/smart-picks?${qs.toString()}`, { abortKey: "smart" });
    setState({ lastSmartPicks: [...(res.picks || []), ...(res.near_miss_picks || [])] });

    renderThermometer(res.market_thermometer || {}, s.maxRatio);
    updateTierCounts(res.discount_tier_counts || []);
    renderBudgetPlan(res.budget_plan);

    const picks = res.picks || [];
    const nearMiss = res.near_miss_picks || [];

    if (!picks.length) {
      const tm = res.market_thermometer || {};
      const tip =
        s.goal === "safe"
          ? "可尝试切换到「均衡优选」查看 B 级稳健标的，或放宽折数档位。"
          : tm.best_safe_ratio != null
          ? `当前全库最低安全稳健折数为 ${fmtZhe(tm.best_safe_ratio)}，低于该档位暂无合格商品。`
          : "当前现金盘走强且 Steam 滞后，建议等待回调或先在「偏好设置」继续补全 90 日 K 线与 7 日均价。";
      if (grid) {
        grid.innerHTML = `
          <div class="empty-state" style="grid-column: 1 / -1;">
            ${iconSvg("shield", "icon-lg")}
            <h3>当前 ${fmtZhe(s.maxRatio)} 门槛下暂无合格推荐</h3>
            <p>${escapeHtml(tip)}</p>
          </div>
        `;
      }
    } else if (grid) {
      grid.innerHTML = picks.map((p) => renderPickCard(p, false)).join("");
    }

    if (nearBox && nearGrid) {
      if (nearMiss.length) {
        nearBox.hidden = false;
        nearGrid.innerHTML = nearMiss.map((p) => renderPickCard(p, true)).join("");
      } else {
        nearBox.hidden = true;
        nearGrid.innerHTML = "";
      }
    }

    document.querySelectorAll("#tab-smart [data-action]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const hash = btn.getAttribute("data-hash");
        const act = btn.getAttribute("data-action");
        const item = getState().lastSmartPicks.find((x) => x.market_hash_name === hash);
        if (!item) return;
        if (act === "detail") callbacks.onOpenDetail?.(hash);
        else if (act === "buy") callbacks.onRecordHolding?.(item);
        else if (act === "case") callbacks.onCreateCase?.(item);
      });
    });

    if (res.sync_summary) callbacks.onSyncSummary?.(res.sync_summary);
    return res;
  } catch (err) {
    if (err.name === "AbortError") return null;
    if (grid) {
      grid.innerHTML = `<div class="empty-state" style="grid-column:1/-1;"><h3>加载推荐失败</h3><p>${escapeHtml(err.message)}</p></div>`;
    }
    showToast(`推荐加载失败：${err.message}`, "danger");
    return null;
  }
}

export function bindSmartEvents(callbacks = {}) {
  document.querySelectorAll("[data-goal]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const goal = btn.getAttribute("data-goal");
      setState({ goal });
      localStorage.setItem("sbr-goal", goal);
      writeQueryState({ goal });
      loadSmartPicks(callbacks);
    });
  });

  document.querySelectorAll("[data-ratio]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const maxRatio = Number(btn.getAttribute("data-ratio"));
      setState({ maxRatio });
      localStorage.setItem("sbr-max-ratio", maxRatio.toFixed(2));
      writeQueryState({ max_ratio: maxRatio.toFixed(2) });
      loadSmartPicks(callbacks);
    });
  });

  const jumpBtn = document.getElementById("btnJumpBestTier");
  jumpBtn?.addEventListener("click", () => {
    const r = Number(jumpBtn.dataset.targetRatio);
    if (!Number.isFinite(r)) return;
    setState({ maxRatio: r });
    localStorage.setItem("sbr-max-ratio", r.toFixed(2));
    writeQueryState({ max_ratio: r.toFixed(2) });
    loadSmartPicks(callbacks);
  });

  let budgetTimer = null;
  document.getElementById("smartBudgetInput")?.addEventListener("input", (e) => {
    const val = Math.max(20, Number(e.target.value) || 500);
    window.clearTimeout(budgetTimer);
    budgetTimer = window.setTimeout(() => {
      setState({ budget: val });
      localStorage.setItem("sbr-budget", String(val));
      writeQueryState({ budget: val });
      loadSmartPicks(callbacks);
    }, 320);
  });

  document.getElementById("smartPlatformSelect")?.addEventListener("change", (e) => {
    const platform = e.target.value;
    setState({ platform });
    writeQueryState({ platform });
    loadSmartPicks(callbacks);
  });

  document.getElementById("smartIncludeCheapCases")?.addEventListener("change", (e) => {
    setState({ includeCheapCases: Boolean(e.target.checked) });
    loadSmartPicks(callbacks);
  });
}
