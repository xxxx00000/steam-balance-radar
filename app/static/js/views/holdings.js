/** Holdings T+7 cooldown ledger view with dual-price exit guidance & quick-fill sell modal. */

import { apiFetch } from "../core/api.js";
import { escapeHtml, fmtCny, fmtCountdown, fmtZhe, platformLabel, ratioToneClass } from "../core/format.js";
import { getState, setState } from "../core/store.js";
import { closeModal, confirmDialog, openModal } from "../components/modal.js";
import { showToast } from "../components/toast.js";

let currentSellHolding = null;

export async function loadHoldings() {
  const tbody = document.getElementById("holdingsTableBody");
  try {
    const res = await apiFetch("/api/holdings");
    const items = res.holdings || [];
    const sum = res.summary || {};
    setState({ lastHoldings: items });

    const setText = (id, v) => {
      const el = document.getElementById(id);
      if (el) el.textContent = v;
    };
    setText("holdKpiCount", `${sum.holding_count ?? 0} 笔`);
    setText("holdKpiCost", fmtCny(sum.holding_cost ?? 0));
    setText("holdKpiEstNet", fmtCny(sum.holding_est_net ?? 0));
    setText("holdKpiRealized", fmtZhe(sum.avg_realized_ratio));

    if (!tbody) return;
    if (!items.length) {
      tbody.innerHTML = `<tr><td colspan="7" class="text-muted" style="text-align:center;padding:28px;">暂无持仓记录，可从推荐卡片点「我已买」快速入账</td></tr>`;
      return;
    }

    tbody.innerHTML = items
      .map((h) => {
        const isSold = h.status === "sold";
        const lockBadge = isSold
          ? '<span class="badge badge-info">已卖出</span>'
          : h.is_unlocked
          ? '<span class="badge badge-good">已解锁</span>'
          : `<span class="badge badge-warn">${fmtCountdown(h.hours_remaining)}</span>`;
        const guideHtml = isSold
          ? `<div class="tabular">${fmtCny(h.sold_steam_price)}</div><div class="item-cell-sub ${ratioToneClass(h.realized_ratio)}">实得 ${fmtZhe(h.realized_ratio)}</div>`
          : `<div class="tabular">秒出 ${fmtCny(h.instant_sell_price)}</div><div class="item-cell-sub">挂单 ${fmtCny(h.recommended_list_price)} (${fmtZhe(h.recommended_list_ratio)})</div>`;
        return `
          <tr>
            <td>
              <div class="item-cell-name truncate" style="max-width:220px;" title="${escapeHtml(h.name_cn)}">${escapeHtml(h.name_cn)}</div>
              <div class="item-cell-sub">${escapeHtml(platformLabel(h.buy_platform))} · ×${h.quantity}</div>
            </td>
            <td class="num-col">${fmtCny(h.buy_price)}<div class="item-cell-sub">总 ${fmtCny(h.total_cost)}</div></td>
            <td>${lockBadge}</td>
            <td class="num-col">${guideHtml}</td>
            <td class="num-col ${ratioToneClass(isSold ? h.realized_ratio : h.est_current_ratio)}">${fmtZhe(isSold ? h.realized_ratio : h.est_current_ratio)}</td>
            <td class="text-secondary" style="max-width:140px;"><span class="truncate" style="display:block;">${escapeHtml(h.note || "--")}</span></td>
            <td class="num-col">
              <div class="btn-row" style="justify-content:flex-end;">
                ${!isSold ? `<button class="btn btn-primary btn-sm" type="button" data-sell-hold="${h.id}">卖出</button>` : ""}
                <button class="btn btn-sm" type="button" data-edit-hold="${h.id}">编辑</button>
                <button class="btn btn-sm btn-danger" type="button" data-del-hold="${h.id}">删除</button>
              </div>
            </td>
          </tr>
        `;
      })
      .join("");

    tbody.querySelectorAll("[data-sell-hold]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const h = getState().lastHoldings.find((x) => String(x.id) === btn.getAttribute("data-sell-hold"));
        if (!h) return;
        currentSellHolding = h;
        document.getElementById("sellHoldingId").value = String(h.id);
        document.getElementById("sellSteamPrice").value = h.recommended_list_price || h.instant_sell_price || "";
        document.getElementById("sellNetOverride").value = "";
        const hint = document.getElementById("sellGuideHint");
        if (hint) {
          hint.textContent = `${h.name_cn} · 秒出 ${fmtCny(h.instant_sell_price)} / 24h建议挂 ${fmtCny(h.recommended_list_price)}`;
        }
        openModal("sellModal");
      });
    });

    tbody.querySelectorAll("[data-edit-hold]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const h = getState().lastHoldings.find((x) => String(x.id) === btn.getAttribute("data-edit-hold"));
        if (!h) return;
        document.getElementById("editHoldingId").value = String(h.id);
        document.getElementById("editHoldingPlatform").value = h.buy_platform || "uuyp";
        document.getElementById("editHoldingPrice").value = h.buy_price;
        document.getElementById("editHoldingQty").value = h.quantity;
        document.getElementById("editHoldingLockDays").value = h.trade_lock_days ?? 7;
        document.getElementById("editHoldingNote").value = h.note || "";
        openModal("editHoldingModal");
      });
    });

    tbody.querySelectorAll("[data-del-hold]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const ok = await confirmDialog({
          title: "删除持仓记录",
          message: "确定删除这条账本记录吗？删除后无法恢复。",
          confirmLabel: "删除记录",
        });
        if (!ok) return;
        await apiFetch(`/api/holdings/${btn.getAttribute("data-del-hold")}`, { method: "DELETE" });
        showToast("已删除持仓记录", "good");
        loadHoldings();
      });
    });
  } catch (err) {
    showToast(`账本加载失败：${err.message}`, "danger");
  }
}

export function bindHoldingEvents() {
  document.getElementById("holdingForm")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const mhn = document.getElementById("holdingItemSelect")?.value;
    const plat = document.getElementById("holdingPlatform")?.value;
    const price = Number(document.getElementById("holdingBuyPrice")?.value);
    const qty = Math.max(1, Number(document.getElementById("holdingQty")?.value) || 1);
    const lockDays = Math.max(0, Number(document.getElementById("holdingLockDays")?.value) || 7);
    const note = document.getElementById("holdingNote")?.value || "";
    if (!mhn || !Number.isFinite(price) || price <= 0) {
      showToast("请选择饰品并输入有效买入价", "warn");
      return;
    }
    try {
      await apiFetch("/api/holdings", {
        method: "POST",
        body: { market_hash_name: mhn, buy_platform: plat, buy_price: price, quantity: qty, trade_lock_days: lockDays, note },
      });
      showToast("已记入冷却账本", "good");
      const nEl = document.getElementById("holdingNote");
      if (nEl) nEl.value = "";
      loadHoldings();
    } catch (err) {
      showToast(`入账失败：${err.message}`, "danger");
    }
  });

  document.getElementById("btnFillInstantPrice")?.addEventListener("click", () => {
    if (currentSellHolding?.instant_sell_price != null) {
      document.getElementById("sellSteamPrice").value = currentSellHolding.instant_sell_price;
    }
  });

  document.getElementById("btnFillListPrice")?.addEventListener("click", () => {
    if (currentSellHolding?.recommended_list_price != null) {
      document.getElementById("sellSteamPrice").value = currentSellHolding.recommended_list_price;
    }
  });

  document.getElementById("sellForm")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const id = document.getElementById("sellHoldingId").value;
    const sp = document.getElementById("sellSteamPrice").value;
    const netOv = document.getElementById("sellNetOverride").value;
    try {
      await apiFetch(`/api/holdings/${id}/sell`, {
        method: "POST",
        body: {
          sold_steam_price: sp ? Number(sp) : null,
          sold_net_proceeds: netOv ? Number(netOv) : null,
        },
      });
      closeModal("sellModal");
      showToast("已结单并计算实得折数", "good");
      loadHoldings();
    } catch (err) {
      showToast(`结单失败：${err.message}`, "danger");
    }
  });

  document.getElementById("editHoldingForm")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const id = document.getElementById("editHoldingId").value;
    try {
      await apiFetch(`/api/holdings/${id}`, {
        method: "PATCH",
        body: {
          buy_platform: document.getElementById("editHoldingPlatform").value,
          buy_price: Number(document.getElementById("editHoldingPrice").value),
          quantity: Math.max(1, Number(document.getElementById("editHoldingQty").value) || 1),
          trade_lock_days: Math.max(0, Number(document.getElementById("editHoldingLockDays").value) || 7),
          note: document.getElementById("editHoldingNote").value || "",
        },
      });
      closeModal("editHoldingModal");
      showToast("持仓已更新", "good");
      loadHoldings();
    } catch (err) {
      showToast(`更新失败：${err.message}`, "danger");
    }
  });
}
