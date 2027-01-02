/** Accessible aria-live="polite" toast notifications. */

let regionEl = null;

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
  el.textContent = String(message || "");
  region.appendChild(el);
  window.setTimeout(() => {
    el.remove();
  }, durationMs);
}
