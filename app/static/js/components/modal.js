/** Focus-managed accessible modal & confirmation dialog helpers. */

const lastFocusMap = new Map();
let confirmResolver = null;

export function openModal(id) {
  const el = document.getElementById(id);
  if (!el) return;
  lastFocusMap.set(id, document.activeElement);
  el.classList.add("open");
  const focusable = el.querySelector('button, [href], input, select, textarea, [tabindex]:not([tabindex="-1"])');
  if (focusable) focusable.focus();
}

export function closeModal(id) {
  const el = document.getElementById(id);
  if (!el) return;
  el.classList.remove("open");
  const prev = lastFocusMap.get(id);
  if (prev && typeof prev.focus === "function") prev.focus();
  lastFocusMap.delete(id);
}

export function initModalHandlers() {
  document.querySelectorAll(".modal-backdrop").forEach((backdrop) => {
    backdrop.addEventListener("click", (e) => {
      if (e.target === backdrop) {
        if (backdrop.id === "confirmModal" && confirmResolver) {
          const res = confirmResolver;
          confirmResolver = null;
          res(false);
        }
        closeModal(backdrop.id);
      }
    });
  });

  document.querySelectorAll("[data-close-modal]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const targetId = btn.getAttribute("data-close-modal");
      if (targetId === "confirmModal" && confirmResolver) {
        const res = confirmResolver;
        confirmResolver = null;
        res(false);
      }
      if (targetId) closeModal(targetId);
    });
  });

  const confirmOkBtn = document.getElementById("confirmModalOk");
  if (confirmOkBtn) {
    confirmOkBtn.addEventListener("click", () => {
      const res = confirmResolver;
      confirmResolver = null;
      closeModal("confirmModal");
      if (res) res(true);
    });
  }

  document.addEventListener("keydown", (e) => {
    if (e.key !== "Escape") return;
    const openBackdrops = Array.from(document.querySelectorAll(".modal-backdrop.open"));
    if (!openBackdrops.length) return;
    const top = openBackdrops[openBackdrops.length - 1];
    if (top.id === "confirmModal" && confirmResolver) {
      const res = confirmResolver;
      confirmResolver = null;
      res(false);
    }
    closeModal(top.id);
  });
}

export function confirmDialog({ title = "确认操作", message = "", confirmLabel = "确认删除", danger = true } = {}) {
  const titleEl = document.getElementById("confirmModalTitle");
  const msgEl = document.getElementById("confirmModalMsg");
  const okBtn = document.getElementById("confirmModalOk");
  if (!titleEl || !msgEl || !okBtn) {
    return Promise.resolve(false);
  }
  titleEl.textContent = title;
  msgEl.textContent = message;
  okBtn.textContent = confirmLabel;
  okBtn.className = danger ? "btn btn-danger-solid" : "btn btn-primary";
  openModal("confirmModal");
  return new Promise((resolve) => {
    confirmResolver = resolve;
  });
}
