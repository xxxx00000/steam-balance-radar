/** Backtest & Validation view — 7d live test cases + rolling historical cohort analysis. */

import { apiFetch } from "../core/api.js";
import { escapeHtml, fmtCny, fmtDate, fmtPct, fmtRatio, fmtZhe, ratioToneClass } from "../core/format.js";
import { getState, setState } from "../core/store.js";
import { confirmDialog } from "../components/modal.js";
import { showToast } from "../components/toast.js";

function renderHistoryProgress(hp = {}) {
  const el = document.getElementById("historyProgressText");
  if (!el) return;
  const d30 = hp.deep_items_count ?? hp.history_deep_items ?? 0;
  const d15 = hp.items_15d_count ?? hp.history_15d_items ?? 0;
  const tgt = hp.target_items ?? 300;
  const state = hp.is_history_enriching ? "后台补全中…" : hp.auto_enrich_enabled ? "空闲自动扩充" : "已暂停";
  el.textContent = `深度 ≥30天 ${d30} / ${tgt} 件 · ≥15天 ${d15} 件（${state}）`;
}

export async function loadTestCases() {
  const tbody = document.getElementById("testCasesBody");
  try {
    const res = await apiFetch("/api/backtest/cases");
    const cases = res.cases || [];
    const sum = res.summary || {};
    const setT = (id, v) => {
      const el = document.getElementById(id);
      if (el) el.textContent = v;
    };
    setT("tcTotalCount", String(sum.total_count ?? cases.length));
    setT("tcPendingCount", String(sum.pending_count ?? 0));
    setT("tcWinRate", sum.success_rate_pct != null ? `${sum.success_rate_pct}%` : "--");
    setT("tcAvgRatio", sum.avg_actual_ratio != null ? fmtZhe(sum.avg_actual_ratio) : "--");

    if (!tbody) return;
    if (!cases.length) {
      tbody.innerHTML = `<tr><td colspan="6" class="text-muted" style="text-align:center;padding:24px;">暂无 7 天追踪测试案例，可点击「一键收录 TOP 3」</td></tr>`;
      return;
    }

    tbody.innerHTML = cases
      .map((c) => {
        const settled = c.status === "settled";
        const badge = settled
          ? c.is_success
            ? '<span class="badge badge-good">达标</span>'
            : '<span class="badge badge-danger">未达标</span>'
          : '<span class="badge badge-warn">追踪中</span>';
        return `
          <tr>
            <td>
              <div class="item-cell-name truncate" style="max-width:210px;">${escapeHtml(c.name_cn)}</div>
              <div class="item-cell-sub">${fmtDate(c.created_at)} → ${fmtDate(c.settle_at)}</div>
            </td>
            <td class="num-col">${fmtCny(c.buy_price)}</td>
            <td class="num-col">${fmtZhe(c.predicted_ratio)}</td>
            <td class="num-col ${ratioToneClass(settled ? c.actual_ratio : c.preview_ratio)}">${fmtZhe(settled ? c.actual_ratio : c.preview_ratio)}</td>
            <td>${badge}</td>
            <td class="num-col">
              <div class="btn-row" style="justify-content:flex-end;">
                ${!settled ? `<button class="btn btn-sm" type="button" data-settle-case="${c.id}">结算</button>` : ""}
                <button class="btn btn-sm btn-danger" type="button" data-del-case="${c.id}">删除</button>
              </div>
            </td>
          </tr>
        `;
      })
      .join("");

    tbody.querySelectorAll("[data-settle-case]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        try {
          await apiFetch(`/api/backtest/cases/${btn.getAttribute("data-settle-case")}/settle`, {
            method: "POST",
            body: { verify_live_steam: true },
          });
          showToast("案例已结算", "good");
          loadTestCases();
        } catch (err) {
          showToast(`结算失败：${err.message}`, "danger");
        }
      });
    });

    tbody.querySelectorAll("[data-del-case]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const ok = await confirmDialog({
          title: "删除测试案例",
          message: "确定删除这条 7 天验证案例吗？",
          confirmLabel: "删除案例",
        });
        if (!ok) return;
        await apiFetch(`/api/backtest/cases/${btn.getAttribute("data-del-case")}`, { method: "DELETE" });
        showToast("已删除案例", "good");
        loadTestCases();
      });
    });
  } catch (err) {
    showToast(`案例加载失败：${err.message}`, "danger");
  }
}

function renderSamplesTable() {
  const data = getState().lastBtData;
  const tbody = document.getElementById("btSamplesBody");
  if (!tbody || !data) return;
  const cohort = getState().lastBtCohort;
  const samples = (data.samples_by_cohort && data.samples_by_cohort[cohort]) || [];
  const infoEl = document.getElementById("btSamplesMeta");
  const totalInFilter = (data.counts_by_cohort && data.counts_by_cohort[cohort]) || 0;
  if (infoEl) infoEl.textContent = `当前分组 ${totalInFilter} 笔，展示最近 ${samples.length} 笔`;

  if (!samples.length) {
    tbody.innerHTML = `<tr><td colspan="6" class="text-muted" style="text-align:center;padding:24px;">该分组暂无样本</td></tr>`;
    return;
  }

  tbody.innerHTML = samples
    .map(
      (s) => `
        <tr>
          <td>
            <div class="item-cell-name truncate" style="max-width:210px;">${escapeHtml(s.name_cn)}</div>
            <div class="item-cell-sub">${escapeHtml(s.entry_date)} → ${escapeHtml(s.exit_date)}</div>
          </td>
          <td class="num-col">${fmtCny(s.buy_price)}</td>
          <td class="num-col">${fmtCny(s.exit_steam_price)}</td>
          <td class="num-col">${fmtRatio(s.predicted_ratio)} → <strong class="${ratioToneClass(s.actual_ratio)}">${fmtZhe(s.actual_ratio)}</strong></td>
          <td class="num-col">${Number(s.total_score || 0).toFixed(0)} · ${escapeHtml(s.liquidity_tier || "D")}</td>
          <td><span class="badge ${s.is_success ? "badge-good" : "badge-danger"}">${s.is_success ? "达标" : escapeHtml(s.failure_reason || "未达标")}</span></td>
        </tr>
      `
    )
    .join("");
}

export async function runHistoricalBacktest() {
  const goal = document.getElementById("btGoalSelect")?.value || "safe";
  const maxRatio = Number(document.getElementById("btMaxRatioSelect")?.value || 0.80);
  const btn = document.getElementById("btnRunHistoricalBt");
  if (btn) btn.disabled = true;

  try {
    const res = await apiFetch("/api/backtest/historical", {
      method: "POST",
      body: { hold_days: 7, goal, max_success_ratio: maxRatio },
    });
    setState({ lastBtData: res });
    renderHistoryProgress(res.history_progress);

    const rec = res.recommended_cohort || {};
    const hs = res.high_score_cohort || {};
    const non = res.non_recommended_cohort || {};
    const setT = (id, v) => {
      const el = document.getElementById(id);
      if (el) el.textContent = v;
    };
    setT("btRecWin", rec.success_rate_pct != null ? `${rec.success_rate_pct}%` : "--");
    setT("btRecSub", `${rec.count ?? 0} 笔 · 均 ${rec.avg_actual_zhe ?? "--"} 折 · 亏本 ${rec.principal_loss_rate_pct ?? "--"}%`);
    setT("btHsWin", hs.success_rate_pct != null ? `${hs.success_rate_pct}%` : "--");
    setT("btHsSub", `${hs.count ?? 0} 笔 · 亏本 ${hs.principal_loss_rate_pct ?? "--"}%`);
    setT("btNonWin", non.success_rate_pct != null ? `${non.success_rate_pct}%` : "--");
    setT("btNonSub", `${non.count ?? 0} 笔 · 亏本 ${non.principal_loss_rate_pct ?? "--"}%`);
    setT("btVerdict", res.feasibility_verdict || "");

    const val = res.validation || {};
    const oEl = document.getElementById("btOverfitSummary");
    if (oEl) {
      oEl.textContent = `Walk-Forward 切分 ${val.split_date || "--"} · 前期 ${val.in_sample?.success_rate_pct ?? "--"}% vs 样本外 ${val.out_of_sample?.success_rate_pct ?? "--"}% · A/B ${val.group_a?.success_rate_pct ?? "--"}% vs ${val.group_b?.success_rate_pct ?? "--"}% · ${val.overfit_summary || ""}`;
    }

    const bandsBody = document.getElementById("btScoreBandsBody");
    if (bandsBody) {
      bandsBody.innerHTML = (res.score_bands || [])
        .map(
          (b) => `
            <tr>
              <td><strong>${escapeHtml(b.label)}</strong></td>
              <td class="num-col">${b.count ?? 0}</td>
              <td class="num-col">${fmtPct(b.success_rate_pct)}</td>
              <td class="num-col">${b.avg_actual_zhe != null ? `${b.avg_actual_zhe}折` : "--"}</td>
              <td class="num-col">${fmtPct(b.principal_loss_rate_pct)}</td>
              <td class="num-col">${fmtPct(b.mae_sell_price_pct)}</td>
            </tr>
          `
        )
        .join("");
    }

    renderSamplesTable();
  } catch (err) {
    showToast(`回测失败：${err.message}`, "danger");
  } finally {
    if (btn) btn.disabled = false;
  }
}

export function bindBacktestEvents() {
  document.getElementById("btnCaptureTop3")?.addEventListener("click", async () => {
    const s = getState();
    try {
      const res = await apiFetch("/api/backtest/cases/capture-top", {
        method: "POST",
        body: { top_n: 3, budget: s.budget, goal: s.goal, platform: s.platform, max_ratio: s.maxRatio },
      });
      showToast(`已收录 ${res.captured_count || 0} 个验证案例`, "good");
      loadTestCases();
    } catch (err) {
      showToast(`收录失败：${err.message}`, "danger");
    }
  });

  document.getElementById("btnSettleDue")?.addEventListener("click", async () => {
    const res = await apiFetch("/api/backtest/cases/settle-due", { method: "POST" });
    showToast(`已结算 ${res.settled_count || 0} 个到期案例`, "good");
    loadTestCases();
  });

  document.getElementById("btnRunHistoricalBt")?.addEventListener("click", runHistoricalBacktest);

  document.getElementById("btnEnrichHistory")?.addEventListener("click", async () => {
    const btn = document.getElementById("btnEnrichHistory");
    if (btn) btn.disabled = true;
    try {
      const res = await apiFetch("/api/backtest/enrich-history", { method: "POST", body: { limit: 15 } });
      showToast(res.message || "历史曲线扩充完成", "good");
      runHistoricalBacktest();
    } catch (err) {
      showToast(`扩充失败：${err.message}`, "danger");
    } finally {
      if (btn) btn.disabled = false;
    }
  });

  document.querySelectorAll("[data-cohort]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const cohort = btn.getAttribute("data-cohort");
      setState({ lastBtCohort: cohort });
      document.querySelectorAll("[data-cohort]").forEach((b) => b.classList.toggle("active", b === btn));
      renderSamplesTable();
    });
  });
}
