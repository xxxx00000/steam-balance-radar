/** Locale-aware Intl formatters, ratio tones, countdowns, and HTML escaping. */

const cnyFmt = new Intl.NumberFormat("zh-CN", {
  style: "currency",
  currency: "CNY",
  minimumFractionDigits: 2,
  maximumFractionDigits: 2,
});

const intFmt = new Intl.NumberFormat("zh-CN", {
  maximumFractionDigits: 0,
});

const dtFmt = new Intl.DateTimeFormat("zh-CN", {
  month: "2-digit",
  day: "2-digit",
  hour: "2-digit",
  minute: "2-digit",
  hour12: false,
});

const dateFmt = new Intl.DateTimeFormat("zh-CN", {
  year: "numeric",
  month: "2-digit",
  day: "2-digit",
});

export function fmtCny(v) {
  if (v === null || v === undefined || Number.isNaN(Number(v))) return "--";
  return cnyFmt.format(Number(v));
}

export function fmtInt(v) {
  if (v === null || v === undefined || Number.isNaN(Number(v))) return "--";
  return intFmt.format(Number(v));
}

export function fmtRatio(v) {
  if (v === null || v === undefined || Number.isNaN(Number(v))) return "--";
  return Number(v).toFixed(4);
}

export function fmtZhe(v) {
  if (v === null || v === undefined || Number.isNaN(Number(v))) return "--";
  return `${(Number(v) * 10).toFixed(2)}折`;
}

export function fmtPct(v, showSign = false) {
  if (v === null || v === undefined || Number.isNaN(Number(v))) return "--";
  const n = Number(v);
  const sign = showSign && n > 0 ? "+" : "";
  return `${sign}${n.toFixed(1)}%`;
}

export function fmtDateTime(iso) {
  if (!iso) return "--";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return String(iso);
  return dtFmt.format(d);
}

export function fmtDate(iso) {
  if (!iso) return "--";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return String(iso);
  return dateFmt.format(d);
}

export function ratioToneClass(r) {
  if (r === null || r === undefined || Number.isNaN(Number(r))) return "text-muted";
  const n = Number(r);
  if (n <= 0.78) return "text-good";
  if (n <= 0.85) return "text-accent";
  if (n <= 0.92) return "text-warn";
  return "text-danger";
}

export function fmtCountdown(hoursLeft) {
  if (hoursLeft === null || hoursLeft === undefined) return "--";
  const h = Number(hoursLeft);
  if (h <= 0) return "已解锁";
  if (h >= 24) {
    const days = Math.floor(h / 24);
    const rem = Math.floor(h % 24);
    return `${days}天${rem}时`;
  }
  return `${Math.max(1, Math.ceil(h))}小时`;
}

export function escapeHtml(str) {
  return String(str ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}

export function platformLabel(code) {
  return (
    {
      uuyp: "悠悠有品",
      eco: "ECO",
      buff: "BUFF",
      c5: "C5",
      steam: "Steam",
      best: "全网最低",
    }[code] || code || "--"
  );
}
