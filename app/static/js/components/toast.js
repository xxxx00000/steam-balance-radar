/** Accessible aria-live="polite" toast notifications (style-aware for Nothing bracket format). */

import { getUiStyle } from "../core/appearance.js";

let regionEl = null;

const NOTHING_PREFIX = {
  good: "[OK] ",
  warn: "[WARN] ",
  danger: "[ERROR] ",
  info: "[INFO] ",
};

function ensureRegion() {
  if (!regionEl) regionEl = document.getElementById("toastRegion");
  return regionEl;
}

export function showToast(message, tone = "info", durationMs = 3200) {
  const region = ensureRegion();
  if (!region) return;
  const el = document.createElement("div");
  el.className = `toast toast-${tone}`;
  el.setAttribute("role", "status");
  const text = String(message || "");
  el.textContent = getUiStyle() === "nothing" ? `${NOTHING_PREFIX[tone] || "[INFO] "}${text}` : text;
  region.appendChild(el);
  window.setTimeout(() => {
    el.remove();
  }, durationMs);
}
