/* 두 페이지(운영 대시보드 · 재학습 · 검토)가 같이 쓰는 도구 — 사이드바 서버 상태 · 테마 */
"use strict";

const $ = (s) => document.querySelector(s);
const store = {
  get: (k, d) => { try { return localStorage.getItem(k) || d; } catch (e) { return d; } },
  set: (k, v) => { try { localStorage.setItem(k, v); } catch (e) {} },
};
const num = (v, d = 0) => (v == null ? "—" : Number(v).toLocaleString("ko-KR", { maximumFractionDigits: d, minimumFractionDigits: d }));
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
const thumb = (name) => `/api/thumb/${encodeURIComponent(name)}`;
const kst = (iso) => (iso ? new Date(iso).toLocaleString("ko-KR", { month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit", hour12: false }) : "—");

async function post(url, body) {
  const r = await fetch(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body || {}) });
  return r.json().catch(() => ({ ok: false, reason: `응답 ${r.status}` }));
}
const fail = (r) => `안 됐어요: ${r.reason || r.detail || r.error || "알 수 없는 오류"}`;

// 재학습 단계 · 결과 이름
const RT_STATUS = {
  checking: ["확인 중", "mid"], preparing: ["준비 중", "mid"], training: ["캐글 학습 중", "mid"], grading: ["채점 중", "mid"],
  deployed: ["교체", "hi"], rejected: ["보류", "mid"], failed: ["실패", "lo"], skipped: ["건너뜀", ""], rolled_back: ["되돌림", "mid"],
  uploaded: ["올림 · 교체 대기", "mid"],
};
const pill = (s) => { const [t, c] = RT_STATUS[s] || [s || "—", ""]; return `<span class="pill ${c}">${esc(t)}</span>`; };

// ───────── 사이드바 서버 상태 ─────────
function renderHealth(h) {
  const up = h && h.up;
  $("#sideDot").className = "dot" + (up ? "" : " bad");
  $("#sideState").textContent = up ? "서버 정상" : "서버 응답 없음";
  $("#sidePing").textContent = up ? `${num(h.ping_ms, 1)}ms` : "—";
  $("#sideDevice").textContent = up ? (h.model?.device || "—").toUpperCase() : "—";
  $("#sideDl").textContent = up ? (h.model?.version || "—").split("@")[0] : "—";
  $("#sideMl").textContent = up ? (h.ml?.version || "없음").split("@")[0] : "—";
}
function renderSideTrainer(t) {
  const up = t && t.up !== false && t.serving !== undefined;
  $("#sideTrainer").textContent = !t ? "—" : !up ? "꺼짐" : t.running ? (RT_STATUS[t.running.stage] || [t.running.stage])[0] : "대기 중";
}

// ───────── 테마 (바꾸면 'themechange' 알림 → 그래프 다시 그리기) ─────────
const MOON = '<path d="M21 12.8A9 9 0 1 1 11.2 3a7 7 0 0 0 9.8 9.8z"/>';
const SUN = '<circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/>';
function syncTheme() { $("#theme svg").innerHTML = document.documentElement.dataset.theme === "dark" ? SUN : MOON; }
$("#theme").addEventListener("click", () => {
  const t = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
  document.documentElement.dataset.theme = t; store.set("theme", t); syncTheme();
  setTimeout(() => window.dispatchEvent(new Event("themechange")), 50);
});
syncTheme();
