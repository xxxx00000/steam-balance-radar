/** Light / Dark / System theme controller with FOUC-free meta synchronization. */

const STORAGE_KEY = "sbr-theme-pref";
const THEME_COLORS = {
  light: "#f6f5f1",
  dark: "#121211",
};

const themeListeners = new Set();

export function getThemePref() {
  const v = localStorage.getItem(STORAGE_KEY);
  return v === "light" || v === "dark" || v === "system" ? v : "system";
}

export function resolveEffectiveTheme(pref = getThemePref()) {
  if (pref === "light" || pref === "dark") return pref;
  return window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
}

export function applyTheme(pref = getThemePref(), persist = true) {
  const clean = pref === "light" || pref === "dark" || pref === "system" ? pref : "system";
  if (persist) localStorage.setItem(STORAGE_KEY, clean);
  const eff = resolveEffectiveTheme(clean);
  document.documentElement.setAttribute("data-theme", eff);
  document.documentElement.style.colorScheme = eff;
  const meta = document.querySelector('meta[name="theme-color"]');
  if (meta) meta.setAttribute("content", THEME_COLORS[eff]);
  for (const fn of themeListeners) {
    try {
      fn(eff, clean);
    } catch {
      // ignore subscriber failure
    }
  }
  return eff;
}

export function toggleTheme() {
  const current = resolveEffectiveTheme();
  return applyTheme(current === "dark" ? "light" : "dark", true);
}

export function onThemeChange(fn) {
  themeListeners.add(fn);
  return () => themeListeners.delete(fn);
}

export function initTheme() {
  applyTheme(getThemePref(), false);
  const mq = window.matchMedia("(prefers-color-scheme: dark)");
  mq.addEventListener("change", () => {
    if (getThemePref() === "system") applyTheme("system", false);
  });
}
