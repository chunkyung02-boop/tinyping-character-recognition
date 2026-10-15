/* 그래프 페이지(운영 · 모델)가 같이 쓰는 도구 — 색 · Plotly 기본 모양 · 숫자 효과 · 원형 게이지 */
"use strict";

const css = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();
const C = () => ({
  ink: css("--ink"), ink2: css("--ink-2"), muted: css("--muted"), grid: css("--grid"), card: css("--card-strong"),
  pink: css("--pink"), pink2: css("--pink-2"), lilac: css("--lilac"), lilac2: css("--lilac-2"),
  sky: css("--sky"), mint: css("--mint"), amber: css("--amber"), red: css("--red"),
});
const rgba = (hex, a) => {
  const h = hex.replace("#", "");
  const n = parseInt(h.length === 3 ? h.split("").map((x) => x + x).join("") : h, 16);
  return `rgba(${(n >> 16) & 255},${(n >> 8) & 255},${n & 255},${a})`;
};
const seasonChip = (s) => (s ? `<span class="season s${s[0]}">${esc(s)}</span>` : "");

const PLOT_CFG = { displayModeBar: false, responsive: true };
function layout(extra = {}) {
  const c = C();
  const base = {
    margin: { l: 46, r: 16, t: 10, b: 34 },
    paper_bgcolor: "rgba(0,0,0,0)", plot_bgcolor: "rgba(0,0,0,0)",
    font: { family: "Noto Sans KR, Malgun Gothic, sans-serif", color: c.muted, size: 12 },
    xaxis: { gridcolor: "rgba(0,0,0,0)", zeroline: false, linecolor: c.grid, tickfont: { color: c.muted } },
    yaxis: { gridcolor: c.grid, zeroline: false, tickfont: { color: c.muted } },
    showlegend: false, bargap: 0.18,
    hoverlabel: { bgcolor: c.card, bordercolor: c.grid, font: { color: c.ink, family: "Noto Sans KR, sans-serif" } },
  };
  for (const k of Object.keys(extra)) base[k] = typeof extra[k] === "object" && !Array.isArray(extra[k]) && base[k] ? { ...base[k], ...extra[k] } : extra[k];
  return base;
}
const plot = (id, data, lay) => Plotly.react(id, data, lay, PLOT_CFG);

// 숫자가 부드럽게 올라가는 효과
function countTo(el, to, fmt) {
  const from = Number(el.dataset.v ?? to);
  el.dataset.v = to;
  if (to == null || isNaN(to)) { el.textContent = "—"; return; }
  if (from === to || isNaN(from)) { el.textContent = fmt(to); return; }
  const t0 = performance.now();
  const step = (t) => {
    const p = Math.min(1, (t - t0) / 700), e = 1 - Math.pow(1 - p, 3);
    el.textContent = fmt(from + (to - from) * e);
    if (p < 1) requestAnimationFrame(step);
  };
  requestAnimationFrame(step);
}

function ring(el, frac, color, label) {
  const r = 32, L = 2 * Math.PI * r, f = Math.max(0, Math.min(1, frac || 0));
  if (!el.firstChild) {
    el.innerHTML = `<svg viewBox="0 0 76 76"><circle class="track" cx="38" cy="38" r="${r}" fill="none" stroke-width="8"/>
      <circle class="bar" cx="38" cy="38" r="${r}" fill="none" stroke-width="8" stroke-linecap="round" stroke-dasharray="${L}" stroke-dashoffset="${L}"/></svg><span></span>`;
  }
  const bar = el.querySelector(".bar");
  bar.setAttribute("stroke", color);
  requestAnimationFrame(() => bar.setAttribute("stroke-dashoffset", String(L * (1 - f))));
  el.querySelector("span").textContent = label;
}

function ago(iso) {
  const s = Math.max(0, (Date.now() - new Date(iso).getTime()) / 1000);
  return s < 60 ? `${Math.floor(s)}초 전` : s < 3600 ? `${Math.floor(s / 60)}분 전` : s < 86400 ? `${Math.floor(s / 3600)}시간 전` : `${Math.floor(s / 86400)}일 전`;
}
