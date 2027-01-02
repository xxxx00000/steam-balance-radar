/** High-DPI theme-aware Canvas multi-platform trend chart with 7d avg dashed guide. */

function readVar(name, fallback) {
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim() || fallback;
}

export function renderTrendChart(canvas, candles = [], avg7d = null) {
  if (!canvas) return;
  const ctx = canvas.getContext("2d");
  if (!ctx) return;

  const rect = canvas.parentElement?.getBoundingClientRect();
  const w = Math.max(300, Math.floor((rect?.width || 680) - 16));
  const h = Math.max(180, Math.floor((rect?.height || 260) - 16));
  const dpr = Math.min(2, window.devicePixelRatio || 1);
  canvas.width = w * dpr;
  canvas.height = h * dpr;
  canvas.style.width = `${w}px`;
  canvas.style.height = `${h}px`;
  ctx.scale(dpr, dpr);

  const bgText = readVar("--text-muted", "#6f6d65");
  const gridColor = readVar("--border-hairline", "rgba(0,0,0,0.1)");
  const steamColor = readVar("--accent", "#0f766e");
  const uuypColor = readVar("--signal-good", "#15803d");
  const buffColor = readVar("--signal-warn", "#b45309");
  const c5Color = readVar("--signal-info", "#0369a1");

  ctx.clearRect(0, 0, w, h);
  if (!candles.length) {
    ctx.fillStyle = bgText;
    ctx.font = "13px system-ui, sans-serif";
    ctx.textAlign = "center";
    ctx.fillText("暂无历史 K 线数据", w / 2, h / 2);
    return;
  }

  const ordered = [...candles].sort((a, b) => String(a.candle_date).localeCompare(String(b.candle_date)));
  const vals = [];
  for (const c of ordered) {
    for (const k of ["steam_price", "steam_low", "uuyp_price", "buff_price", "c5_price"]) {
      const v = Number(c[k]);
      if (Number.isFinite(v) && v > 0) vals.push(v);
    }
  }
  if (avg7d && Number(avg7d) > 0) vals.push(Number(avg7d));
  if (!vals.length) return;

  let minV = Math.min(...vals);
  let maxV = Math.max(...vals);
  const pad = Math.max(0.5, (maxV - minV) * 0.12);
  minV = Math.max(0, minV - pad);
  maxV += pad;

  const ml = 54;
  const mr = 14;
  const mt = 24;
  const mb = 28;
  const pw = w - ml - mr;
  const ph = h - mt - mb;

  const xOf = (idx) => (ordered.length <= 1 ? ml + pw / 2 : ml + (idx / (ordered.length - 1)) * pw);
  const yOf = (val) => mt + (1 - (val - minV) / Math.max(0.01, maxV - minV)) * ph;

  // Grid lines & Y labels
  ctx.strokeStyle = gridColor;
  ctx.lineWidth = 1;
  ctx.fillStyle = bgText;
  ctx.font = "11px ui-monospace, monospace";
  ctx.textAlign = "right";
  ctx.textBaseline = "middle";
  for (let i = 0; i <= 4; i++) {
    const t = i / 4;
    const val = minV + (maxV - minV) * (1 - t);
    const y = mt + ph * t;
    ctx.beginPath();
    ctx.moveTo(ml, y);
    ctx.lineTo(ml + pw, y);
    ctx.stroke();
    ctx.fillText(`¥${val.toFixed(val >= 100 ? 0 : 1)}`, ml - 6, y);
  }

  // X labels
  ctx.textAlign = "center";
  ctx.textBaseline = "top";
  const step = Math.max(1, Math.floor(ordered.length / 5));
  for (let i = 0; i < ordered.length; i += step) {
    ctx.fillText(String(ordered[i].candle_date).slice(5), xOf(i), mt + ph + 8);
  }

  const drawLine = (key, color, width = 1.8) => {
    ctx.strokeStyle = color;
    ctx.lineWidth = width;
    ctx.setLineDash([]);
    ctx.beginPath();
    let started = false;
    ordered.forEach((c, i) => {
      const v = Number(c[key]);
      if (!Number.isFinite(v) || v <= 0) {
        started = false;
        return;
      }
      const x = xOf(i);
      const y = yOf(v);
      if (!started) {
        ctx.moveTo(x, y);
        started = true;
      } else {
        ctx.lineTo(x, y);
      }
    });
    ctx.stroke();
  };

  drawLine("buff_price", buffColor, 1.4);
  drawLine("c5_price", c5Color, 1.4);
  drawLine("uuyp_price", uuypColor, 1.7);
  drawLine("steam_price", steamColor, 2.2);

  // Dashed Steam 7d avg reference line
  if (avg7d && Number(avg7d) > 0) {
    const y = yOf(Number(avg7d));
    ctx.strokeStyle = steamColor;
    ctx.lineWidth = 1.2;
    ctx.setLineDash([5, 4]);
    ctx.beginPath();
    ctx.moveTo(ml, y);
    ctx.lineTo(ml + pw, y);
    ctx.stroke();
    ctx.setLineDash([]);
  }

  // Legend
  const items = [
    ["Steam", steamColor],
    ["悠悠", uuypColor],
    ["BUFF", buffColor],
    ["C5", c5Color],
  ];
  let lx = ml;
  ctx.font = "11px system-ui, sans-serif";
  ctx.textAlign = "left";
  ctx.textBaseline = "middle";
  for (const [label, color] of items) {
    ctx.fillStyle = color;
    ctx.fillRect(lx, 8, 10, 3);
    ctx.fillStyle = bgText;
    ctx.fillText(label, lx + 14, 9.5);
    lx += 56;
  }
  if (avg7d && Number(avg7d) > 0) {
    ctx.fillStyle = bgText;
    ctx.fillText(`7日均价 ¥${Number(avg7d).toFixed(2)}`, lx, 9.5);
  }
}
