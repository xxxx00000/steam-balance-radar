/** Price Alerts view — rules CRUD, evaluation trigger, and event feed. */

import { apiFetch } from "../core/api.js";
import { escapeHtml, fmtDateTime, platformLabel } from "../core/format.js";
import { confirmDialog } from "../components/modal.js";
import { showToast } from "../components/toast.js";

const RULE_LABELS = {
  ratio_below: "折数低于",
  buy_price_below: "买入价低于",
  steam_price_above: "Steam 高于",
};

function updateNavBadge(unread) {
  const b = document.getElementById("navAlertBadge");
  if (!b) return;
  if (unread > 0) {
    b.hidden = false;
    b.textContent = String(unread);
  } else {
    b.hidden = true;
  }
}

export async function loadAlerts() {
  try {
    const [rulesRes, eventsRes] = await Promise.all([
      apiFetch("/api/alerts/rules"),
      apiFetch("/api/alerts/events?limit=80"),
    ]);
    const rules = rulesRes.rules || [];
    const events = eventsRes.events || [];
    updateNavBadge(Number(eventsRes.unread_count || 0));

    const rBody = document.getElementById("alertRulesBody");
    if (rBody) {
      if (!rules.length) {
        rBody.innerHTML = `<tr><td colspan="6" class="text-muted" style="text-align:center;padding:24px;">暂未创建预警规则</td></tr>`;
      } else {
        rBody.innerHTML = rules
          .map(
            (r) => `
              <tr>
                <td><div class="truncate" style="max-width:220px;" title="${escapeHtml(r.market_hash_name)}">${escapeHtml(r.market_hash_name)}</div></td>
                <td>${escapeHtml(RULE_LABELS[r.rule_type] || r.rule_type)}</td>
                <td>${escapeHtml(platformLabel(r.platform))}</td>
                <td class="num-col">${Number(r.threshold).toFixed(r.rule_type === "ratio_below" ? 4 : 2)}</td>
                <td><span class="badge ${r.enabled ? "badge-good" : ""}">${r.enabled ? "启用" : "停用"}</span></td>
                <td class="num-col">
                  <div class="btn-row" style="justify-content:flex-end;">
                    <button class="btn btn-sm" type="button" data-toggle-rule="${r.id}" data-enabled="${r.enabled ? 1 : 0}">${r.enabled ? "停用" : "启用"}</button>
                    <button class="btn btn-sm btn-danger" type="button" data-del-rule="${r.id}">删除</button>
                  </div>
                </td>
              </tr>
            `
          )
          .join("");

        rBody.querySelectorAll("[data-toggle-rule]").forEach((btn) => {
          btn.addEventListener("click", async () => {
            const id = btn.getAttribute("data-toggle-rule");
            const next = btn.getAttribute("data-enabled") !== "1";
            await apiFetch(`/api/alerts/rules/${id}`, { method: "PATCH", body: { enabled: next } });
            showToast(next ? "规则已启用" : "规则已停用", "good");
            loadAlerts();
          });
        });

        rBody.querySelectorAll("[data-del-rule]").forEach((btn) => {
          btn.addEventListener("click", async () => {
            const ok = await confirmDialog({
              title: "删除预警规则",
              message: "确定要删除这条价格预警规则吗？删除后无法恢复。",
              confirmLabel: "删除规则",
            });
            if (!ok) return;
            await apiFetch(`/api/alerts/rules/${btn.getAttribute("data-del-rule")}`, { method: "DELETE" });
            showToast("规则已删除", "good");
            loadAlerts();
          });
        });
      }
    }

    const eBox = document.getElementById("alertEventsList");
    if (eBox) {
      if (!events.length) {
        eBox.innerHTML = `<div class="empty-state"><p>暂无触发事件</p></div>`;
      } else {
        eBox.innerHTML = events
          .map(
            (ev) => `
              <div class="event-item ${ev.is_read ? "" : "unread"}">
                <div class="min-w-0">
                  <strong>${escapeHtml(ev.title)}</strong>
                  <div class="text-secondary" style="margin-top:2px;">${escapeHtml(ev.message)}</div>
                </div>
                <span class="hint-line tabular" style="white-space:nowrap;">${fmtDateTime(ev.created_at)}</span>
              </div>
            `
          )
          .join("");
      }
    }
  } catch (err) {
    showToast(`预警加载失败：${err.message}`, "danger");
  }
}

export function bindAlertEvents() {
  document.getElementById("alertRuleForm")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const mhn = document.getElementById("alertItemSelect")?.value;
    const ruleType = document.getElementById("alertRuleType")?.value;
    const platform = document.getElementById("alertPlatform")?.value;
    const threshold = Number(document.getElementById("alertThreshold")?.value);
    const note = document.getElementById("alertNote")?.value || "";
    if (!mhn || !Number.isFinite(threshold) || threshold <= 0) {
      showToast("请选择饰品并填写有效阈值", "warn");
      return;
    }
    try {
      await apiFetch("/api/alerts/rules", {
        method: "POST",
        body: { market_hash_name: mhn, rule_type: ruleType, platform, threshold, note },
      });
      showToast("预警规则已创建", "good");
      const nEl = document.getElementById("alertNote");
      if (nEl) nEl.value = "";
      loadAlerts();
    } catch (err) {
      showToast(`创建失败：${err.message}`, "danger");
    }
  });

  document.getElementById("btnEvalAlerts")?.addEventListener("click", async () => {
    try {
      const res = await apiFetch("/api/alerts/evaluate", { method: "POST" });
      showToast(`评估完成，新触发 ${res.triggered_count || 0} 条`, "good");
      loadAlerts();
    } catch (err) {
      showToast(`评估失败：${err.message}`, "danger");
    }
  });

  document.getElementById("btnReadAllAlerts")?.addEventListener("click", async () => {
    await apiFetch("/api/alerts/events/read-all", { method: "POST" });
    showToast("已全部标为已读", "good");
    loadAlerts();
  });

  document.getElementById("btnNotifyPerm")?.addEventListener("click", async () => {
    if (!("Notification" in window)) {
      showToast("当前窗口不支持系统桌面通知", "warn");
      return;
    }
    const perm = await Notification.requestPermission();
    showToast(perm === "granted" ? "系统通知已授权" : "未授权系统通知", perm === "granted" ? "good" : "warn");
  });
}
