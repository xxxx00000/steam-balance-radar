/** Appearance controller: manages 4 UI styles x (system/light/dark) theme with FOUC-free meta sync. */

import { setState } from "./store.js";

export const STYLE_STORAGE_KEY = "sbr-ui-style";
export const THEME_STORAGE_KEY = "sbr-theme-pref";

export const VALID_STYLES = ["apple", "material3", "nothing", "spatial"];

export const STYLE_LABELS = {
  apple: "Apple",
  material3: "M3",
  nothing: "Nothing",
  spatial: "Spatial",
};

const META_THEME_COLORS = {
  apple: { light: "#f2f2f7", dark: "#000000" },
  material3: { light: "#f4fbf9", dark: "#0e1514" },
  nothing: { light: "#f5f5f5", dark: "#000000" },
  spatial: { light: "#dce3ee", dark: "#0a0f1d" },
};

const appearanceListeners = new Set();

function normalizeStyle(style) {
  return VALID_STYLES.includes(style) ? style : "apple";
}

function normalizeThemePref(pref) {
  return pref === "light" || pref === "dark" || pref === "system" ? pref : "system";
}

export function getUiStyle() {
  try {
    return normalizeStyle(localStorage.getItem(STYLE_STORAGE_KEY));
  } catch {
    return "apple";
  }
}

export function getThemePref() {
  try {
    return normalizeThemePref(localStorage.getItem(THEME_STORAGE_KEY));
  } catch {
    return "system";
  }
}

export function resolveEffectiveTheme(pref = getThemePref()) {
  const clean = normalizeThemePref(pref);
  if (clean === "light" || clean === "dark") return clean;
  return window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
}

function syncDocumentAndNotify(style, pref, eff) {
  const root = document.documentElement;
  root.setAttribute("data-ui-style", style);
  root.setAttribute("data-theme", eff);
  root.style.colorScheme = eff;
  const meta = document.querySelector('meta[name="theme-color"]');
  if (meta) {
    const color = (META_THEME_COLORS[style] && META_THEME_COLORS[style][eff]) || "#f2f2f7";
    meta.setAttribute("content", color);
  }
  setState({ uiStyle: style, themePref: pref, effectiveTheme: eff });
  for (const fn of appearanceListeners) {
    try {
      fn({ uiStyle: style, themePref: pref, effectiveTheme: eff });
    } catch {
      // ignore subscriber failure
    }
  }
}

export function applyUiStyle(style, persist = true) {
  const clean = normalizeStyle(style);
  if (persist) {
    try {
      localStorage.setItem(STYLE_STORAGE_KEY, clean);
    } catch {
      // ignore storage quota errors
    }
  }
  const pref = getThemePref();
  const eff = resolveEffectiveTheme(pref);
  syncDocumentAndNotify(clean, pref, eff);
  return clean;
}

export function applyTheme(pref = getThemePref(), persist = true) {
  const clean = normalizeThemePref(pref);
  if (persist) {
    try {
      localStorage.setItem(THEME_STORAGE_KEY, clean);
    } catch {
      // ignore storage quota errors
    }
  }
  const style = getUiStyle();
  const eff = resolveEffectiveTheme(clean);
  syncDocumentAndNotify(style, clean, eff);
  return eff;
}

export function toggleTheme() {
  const current = resolveEffectiveTheme();
  return applyTheme(current === "dark" ? "light" : "dark", true);
}

export function onAppearanceChange(fn) {
  appearanceListeners.add(fn);
  return () => appearanceListeners.delete(fn);
}

export function initAppearance() {
  const style = getUiStyle();
  const pref = getThemePref();
  const eff = resolveEffectiveTheme(pref);
  syncDocumentAndNotify(style, pref, eff);

  const mq = window.matchMedia("(prefers-color-scheme: dark)");
  mq.addEventListener("change", () => {
    if (getThemePref() === "system") {
      syncDocumentAndNotify(getUiStyle(), "system", resolveEffectiveTheme("system"));
    }
  });
}
