/** Full Market table view with server-side filters, sorting, and pagination. */

import { apiFetch } from "../core/api.js";
import { escapeHtml, fmtCny, fmtRatio, fmtZhe, ratioToneClass } from "../core/format.js";
import { writeQueryState } from "../core/router.js";
import { getState, setState } from "../core/store.js";
import { showToast } from "../components/toast.js";

function readFilters() {
  const g = (id) => document.getElementById(id);
  const p = new URLSearchParams();
  const s = getState();
  p.set("page", String(s.marketPage));
  p.set("page_size", String(s.marketPageSize));
  p.set("sort_by", s.marketSortBy);
  p.set("sort_dir", s.marketSortDir);
  if (g("filterPlatform")?.value) p.set("platform", g("filterPlatform").value);
  if (g("filterMinPrice")?.value) p.set("min_price", g("filterMinPrice").value);
  if (g("filterMaxPrice")?.value) p.set("max_price", g("filterMaxPrice").value);
  if (g("filterMaxRatio")?.value) p.set("max_ratio", g("filterMaxRatio").value);
  if (g("filterMinTier")?.value) p.set("min_liquidity_tier", g("filterMinTier").value);
  if (g("filterMinVolume")?.value) p.set("min_volume", g("filterMinVolume").value);
  if (g("filterSearch")?.value?.trim()) p.set("search", g("filterSearch").value.trim());
  if (g("filterHideHighRisk")?.checked) p.set("hide_high_risk", "true");
  return p;
}

export async function loadRecommendations(resetPage = false, callbacks = {}) {
  if (resetPage) setState({ marketPage: 1 });
  const tbody = document.getElementById("marketTableBody");
  if (tbody) tbody.innerHTML = `<tr><td colspan="9" class="text-muted" style="text-align:center;padding:24px;">正在加载行情…</td></tr>`;

  try {
    const qs = readFilters();
    const res = await apiFetch(`/api/market/recommendations?${qs.toString()}`, { abortKey: "market" });
    const items = res.items || [];
    setState({ lastMarketItems: items });

    const pg = res.pagination || {};
    const pageInfo = document.getElementById("pageInfo");
    const prevBtn = document.getElementById("btnPrevPage");
    const nextBtn = document.getElementById("btnNextPage");
    if (pageInfo) {
      pageInfo.textContent = `第 ${pg.page || 1} / ${pg.total_pages || 1} 页 · 共 ${pg.total ?? items.length} 件`;
    }
    if (prevBtn) prevBtn.disabled = (pg.page || 1) <= 1;
    if (nextBtn) nextBtn.disabled = (pg.page || 1) >= (pg.total_pages || 1);

    if (!items.length) {
      if (tbody) tbody.innerHTML = `<tr><td colspan="9" class="text-muted" style="text-align:center;padding:28px;">没有符合筛选条件的饰品</td></tr>`;
      return res;
    }

    if (tbody) {
      tbody.innerHTML = items
        .map((it) => {
          const rDisp = it.ratio_safe_7d ?? it.ratio_exec ?? it.ratio_sell;
          const img = it.image_url || "/static/assets/app_icon.png";
          const riskBadge =
            it.risk_level === "high"
              ? '<span class="badge badge-danger">高风险</span>'
              : it.risk_level === "medium"
              ? '<span class="badge badge-warn">中风险</span>'
              : '<span class="badge badge-good">低风险</span>';
          return `
            <tr>
              <td>
                <div class="item-cell">
                  <img class="item-thumb-sm" src="${escapeHtml(img)}" width="40" height="30" loading="lazy" alt="" onerror="this.onerror=null;this.src='/static/assets/app_icon.png';this.classList.add('is-fallback')" />
                  <button class="item-cell-btn" type="button" data-open-detail="${escapeHtml(it.market_hash_name)}">
                    <span class="item-cell-name">${escapeHtml(it.name_cn)}</span>
                    <span class="item-cell-sub">${escapeHtml(it.market_hash_name)}</span>
                  </button>
                </div>
              </td>
              <td class="num-col">${fmtCny(it.best_buy_price)}<div class="item-cell-sub">${escapeHtml(it.best_platform_label || "")}</div></td>
              <td class="num-col">${fmtCny(it.steam_sell_price)}<div class="item-cell-sub">${it.steam_avg_7d ? `均 ${fmtCny(it.steam_avg_7d)}` : "无均价"}</div></td>
              <td class="num-col ${ratioToneClass(rDisp)}"><strong>${fmtZhe(rDisp)}</strong><div class="item-cell-sub">${fmtRatio(rDisp)}</div></td>
              <td class="num-col ${ratioToneClass(it.ratio_buy)}">${it.ratio_buy != null ? fmtZhe(it.ratio_buy) : "--"}</td>
              <td class="num-col">${it.tp_depth ?? "--"}</td>
              <td><span class="badge">${escapeHtml(it.liquidity_tier || "D")}</span></td>
              <td>${riskBadge}</td>
              <td class="num-col">
                <div class="btn-row" style="justify-content:flex-end;">
                  <button class="btn btn-sm" type="button" data-quick-buy="${escapeHtml(it.market_hash_name)}">已买</button>
                </div>
              </td>
            </tr>
          `;
        })
        .join("");

      tbody.querySelectorAll("[data-open-detail]").forEach((btn) => {
        btn.addEventListener("click", () => callbacks.onOpenDetail?.(btn.getAttribute("data-open-detail")));
      });
      tbody.querySelectorAll("[data-quick-buy]").forEach((btn) => {
        btn.addEventListener("click", () => {
          const item = getState().lastMarketItems.find((x) => x.market_hash_name === btn.getAttribute("data-quick-buy"));
          if (item) callbacks.onRecordHolding?.(item);
        });
      });
    }

    callbacks.onPopulateSelects?.(items);
    if (res.sync_summary) callbacks.onSyncSummary?.(res.sync_summary);
    return res;
  } catch (err) {
    if (err.name === "AbortError") return null;
    if (tbody) tbody.innerHTML = `<tr><td colspan="9" class="inline-error" style="text-align:center;padding:24px;">${escapeHtml(err.message)}</td></tr>`;
    showToast(`行情加载失败：${err.message}`, "danger");
    return null;
  }
}

export function bindMarketEvents(callbacks = {}) {
  document.getElementById("btnApplyFilters")?.addEventListener("click", () => {
    writeQueryState({ page: 1 });
    loadRecommendations(true, callbacks);
  });

  document.getElementById("btnResetFilters")?.addEventListener("click", () => {
    ["filterMinPrice", "filterMaxPrice", "filterMaxRatio", "filterMinVolume", "filterSearch"].forEach((id) => {
      const el = document.getElementById(id);
      if (el) el.value = "";
    });
    const pf = document.getElementById("filterPlatform");
    const mt = document.getElementById("filterMinTier");
    const hr = document.getElementById("filterHideHighRisk");
    if (pf) pf.value = "best";
    if (mt) mt.value = "";
    if (hr) hr.checked = false;
    loadRecommendations(true, callbacks);
  });

  document.getElementById("btnPrevPage")?.addEventListener("click", () => {
    const p = Math.max(1, getState().marketPage - 1);
    setState({ marketPage: p });
    writeQueryState({ page: p });
    loadRecommendations(false, callbacks);
  });

  document.getElementById("btnNextPage")?.addEventListener("click", () => {
    const p = getState().marketPage + 1;
    setState({ marketPage: p });
    writeQueryState({ page: p });
    loadRecommendations(false, callbacks);
  });

  document.querySelectorAll("[data-sort]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const col = btn.getAttribute("data-sort");
      const s = getState();
      const dir = s.marketSortBy === col && s.marketSortDir === "desc" ? "asc" : "desc";
      setState({ marketSortBy: col, marketSortDir: dir });
      loadRecommendations(true, callbacks);
    });
  });

  document.getElementById("filterSearch")?.addEventListener("keydown", (e) => {
    if (e.key === "Enter") loadRecommendations(true, callbacks);
  });
}
