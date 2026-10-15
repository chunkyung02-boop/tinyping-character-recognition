/* 티니핑 스캐너 Ops — 운영 화면: 서버 상태 · 오류 · 모인 데이터 · 이용자 (3초마다 /api/metrics · /api/health)
   공통 도구는 common.js, 그래프 도구는 charts.js. 모델 품질은 /model 페이지 */
"use strict";

const POLL_MS = 3000;
const S = { range: store.get("range", "all"), last: null, health: null, trainer: null, okAt: 0 };
const RANGE_LABEL = { "1h": "최근 1시간", today: "오늘", "7d": "최근 7일", all: "전체 기간" };
const ERR_LABEL = (s) => s === "too_large" ? "사진이 너무 큼" : s === "empty" ? "사진 없음" : s === "inference_down" ? "추론 서버 꺼짐"
  : /^inference_4/.test(s) ? "이미지가 아님" : /^inference_/.test(s) ? "추론 실패" : "서버 오류";

// ───────── ① 서버 상태 ─────────
function renderHero(m, h) {
  const c = C(), k = m.kpi, slo = m.slo;
  let state = "ok", title = "시스템 : 양호", sub = `${RANGE_LABEL[S.range]} 동안 서비스 목표를 지키고 있어요`;
  if (!h || !h.up) { state = "bad"; title = "시스템 : 장애"; sub = h && h.was_down ? "WAS 서버 응답 없음 — 도커실행.bat 로 다시 켜세요" : "추론 서버 응답 없음 — 도커실행.bat 로 다시 켜세요"; }
  else if (!k) { state = "idle"; title = "시스템 : 대기"; sub = "아직 기록된 요청이 없어요"; }
  else {
    const why = [];
    if (k.lat_p95 > slo.p95_ms) why.push(`응답 속도 ${num(k.lat_p95)}ms > 목표 ${slo.p95_ms}ms`);
    if (k.success_rate < slo.success) why.push(`성공률 ${num(k.success_rate, 1)}% < 목표 ${slo.success}%`);
    if (why.length) { state = "warn"; title = "시스템 : 주의"; sub = why.join(" · "); }
  }
  const col = { ok: c.mint, warn: c.amber, bad: c.red, idle: c.lilac }[state];
  const hero = $("#hero");
  hero.style.setProperty("--status", col);
  hero.style.setProperty("--status-glow", rgba(col, 0.32));
  $("#heroTitle").textContent = title;
  $("#heroSub").textContent = sub;
  $("#liveDot").className = "dot" + (state === "bad" ? " bad" : state === "warn" ? " warn" : "");

  const succ = k ? k.success_rate : null, p95 = k ? k.lat_p95 : null;
  ring($("#ringSuccess"), succ == null ? 0 : succ / 100, succ == null ? c.grid : succ >= slo.success ? c.mint : c.red, succ == null ? "—" : `${num(succ, 1)}%`);
  const lf = p95 == null ? 0 : p95 / slo.p95_ms;
  ring($("#ringLatency"), Math.min(1, lf), p95 == null ? c.grid : lf <= 1 ? c.mint : lf <= 1.5 ? c.amber : c.red, p95 == null ? "—" : `${num(p95)}ms`);
  $("#sloSuccess").innerHTML = `목표 ${slo.success}% 이상<br>${succ == null ? "" : succ >= slo.success ? "✅ 달성" : "⚠️ 미달"}`;
  $("#sloLatency").innerHTML = `느린 요청도 ${slo.p95_ms}ms 이하<br>${p95 == null ? "" : lf <= 1 ? `✅ 여유 ${num((1 - lf) * 100)}%` : `⚠️ ${num((lf - 1) * 100)}% 초과`}`;
}

function renderServers(h, t) {
  const up = h && h.up, was = (h && h.was) || {}, db = was.supabase || {}, img = was.images || {}, shop = (h && h.shop) || {};
  const tUp = t && t.up !== false && t.serving !== undefined;
  const next = t && t.next_check ? new Date(t.next_check).toLocaleString("ko-KR", { month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit", hour12: false }) : "—";
  const rows = [
    ["앱 창구 (WAS)", ":8765 · 앱 화면 · 모든 요청의 입구", !h || h.was_down ? "bad" : "ok", !h || h.was_down ? "응답 없음" : "정상"],
    ["추론 서버", `:8010 · ${up ? (h.model?.device || "").toUpperCase() : "GPU"} · 사진 → 판별`, up ? "ok" : "bad", up ? `응답 ${num(h.ping_ms, 1)}ms` : "응답 없음"],
    ["재학습 서버", `다음 자동 확인 ${next}`, !t ? "idle" : tUp ? (t.warning ? "warn" : "ok") : "bad",
      !t ? "—" : !tUp ? "꺼짐" : t.running ? (RT_STATUS[t.running.stage] || [t.running.stage])[0] : "대기 중"],
    ["기록 DB (Supabase)", `보낸 기록 ${num(db.sent)} · 보낼 차례 ${num((db.queued || 0) + (db.outbox || 0))}`, !up ? "idle" : !db.enabled ? "warn" : db.failed ? "warn" : "ok",
      !up ? "—" : !db.enabled ? "연결 전" : db.failed ? `실패 ${num(db.failed)}` : "정상"],
    ["사진 저장소", `저장 ${num(img.saved)} · 다시 시도 ${num(img.pending)}`, !up ? "idle" : img.failed ? "warn" : "ok", !up ? "—" : img.failed ? `실패 ${num(img.failed)}` : "정상"],
    ["상품 동기화", shop.fetched ? `더티니핑 샵 ${num(shop.fetched)}개 · ${shop.every_min || 60}분마다` : "더티니핑 샵", !up ? "idle" : shop.ok === false ? "warn" : "ok",
      !up ? "—" : shop.running ? "확인 중" : shop.ok === false ? "실패" : "정상"],
  ];
  $("#servers").innerHTML = rows.map(([name, sub, st, right]) => `<div class="srv inner ${st}">
      <i class="dot${st === "bad" ? " bad" : st === "warn" ? " warn" : st === "idle" ? " idle" : ""}"></i>
      <div><b>${esc(name)}</b><small>${esc(sub)}</small></div><em>${esc(right)}</em></div>`).join("");
}

// ───────── ② 오류 ─────────
function renderErrors(m) {
  const c = C(), t = m.timeline, k = m.kpi;
  $("#unit").textContent = `${t.unit} 단위`;
  plot("cTimeline", [
    { type: "bar", x: t.t, y: t.requests, name: "요청", marker: { color: rgba(c.lilac2, 0.7) }, hovertemplate: "요청 %{y}건<extra></extra>" },
    { type: "bar", x: t.t, y: t.errors, name: "오류", marker: { color: c.red }, hovertemplate: "오류 %{y}건<extra></extra>" },
  ], layout({ barmode: "overlay", hovermode: "x unified", yaxis: { rangemode: "tozero", ticksuffix: "건" } }));

  $("#errRate").textContent = `${num(k.error_rate, 1)}%`;
  $("#errRate").className = k.errors ? "bad" : "ok";
  $("#errCount").textContent = k.errors ? `요청 ${num(k.requests)}건 중 오류 ${num(k.errors)}건` : `요청 ${num(k.requests)}건 · 오류 없음 ✅`;
  $("#errSub").textContent = RANGE_LABEL[S.range];
  const types = Object.entries(m.error_types || {}), max = Math.max(1, ...types.map(([, n]) => n));
  $("#errTypes").innerHTML = types.length ? types.map(([s, n]) => `<div class="etype"><span>${esc(ERR_LABEL(s))}</span>
      <div class="track"><i style="width:${(n / max) * 100}%"></i></div><b>${num(n)}</b></div>`).join("")
    : `<div class="empty">이 기간에는 처리 못 한 요청이 없어요</div>`;
  const rec = m.recent_errors || [];
  $("#errRecent").innerHTML = rec.length ? rec.map((r) => `<div class="erow"><span class="pill lo">${esc(ERR_LABEL(r.status))}</span>
      <small>${kst(r.t)} · ${ago(r.t)}</small></div>`).join("") : `<div class="empty">—</div>`;
}

// ───────── ③ 모인 데이터 ─────────
function renderData(m) {
  const c = C(), top = m.top || [], max = Math.max(1, ...top.map((x) => x.n));
  const total = Object.values(m.seasons || {}).reduce((a, b) => a + b, 0);
  $("#topSub").textContent = `판별 ${num(total)}장 중 Top 8`;
  $("#top").innerHTML = top.length ? top.map((x) => `<div class="item"><img class="ava" src="${thumb(x.name)}" alt="" loading="lazy">
      <div class="nm"><div>${esc(x.name)} ${seasonChip(x.season)}</div><div class="track"><i style="width:${(x.n / max) * 100}%"></i></div></div><b>${num(x.n)}</b></div>`).join("")
    : `<div class="empty">아직 기록이 없어요</div>`;
  const col = { "3기": c.pink, "4기": c.lilac, "5기": c.sky };
  $("#seasonChips").innerHTML = Object.entries(m.seasons || {}).map(([s, n]) =>
    `<span class="chip"><i style="background:${col[s] || c.muted}"></i>${esc(s)} ${num((n / Math.max(1, total)) * 100)}%</span>`).join("");

  const w = m.wrong_top || [], wmax = Math.max(1, ...w.map((x) => x.n));
  $("#wrongTop").innerHTML = w.length ? w.map((x) => `<div class="item wrong"><img class="ava" src="${thumb(x.name)}" alt="" loading="lazy">
      <div class="nm"><div>${esc(x.name)} ${seasonChip(x.season)}<small>판별 ${num(x.scans)}건 중 ${num(x.rate, 1)}%${x.truth ? ` · 실제는 주로 <b>${esc(x.truth)}</b>` : ""}</small></div>
      <div class="track"><i style="width:${(x.n / wmax) * 100}%"></i></div></div><b>${num(x.n)}</b></div>`).join("")
    : `<div class="empty">‘틀려요’ 신고가 아직 없어요</div>`;
}

// ───────── ④ 이용자 ─────────
function renderUsers(m) {
  const c = C(), k = m.kpi, t = m.timeline;
  countTo($("#uUsers"), k.users, (v) => `${num(v)}명`);
  countTo($("#uNew"), k.new_users, (v) => `${num(v)}명`);
  $("#uPer").textContent = `${num(k.requests / Math.max(1, k.users), 1)}건`;
  plot("cUsers", [
    { type: "bar", x: t.t, y: t.users, name: "이용자", marker: { color: rgba(c.lilac, 0.75) }, hovertemplate: "이용자 %{y}명<extra></extra>" },
    { type: "scatter", mode: "lines+markers", x: t.t, y: t.new_users, name: "새 이용자", line: { color: c.pink, width: 2.5 }, marker: { size: 6, color: c.pink },
      hovertemplate: "새 이용자 %{y}명<extra></extra>" },
  ], layout({ hovermode: "x unified", yaxis: { rangemode: "tozero", ticksuffix: "명", dtick: 1 } }));
}

// ───────── 전체 갱신 ─────────
function render() {
  const m = S.last;
  if (!m) return;
  renderHero(m, S.health);
  renderServers(S.health, S.trainer);
  if (m.kpi && m.timeline) {
    renderErrors(m);
    renderData(m);
    renderUsers(m);
  }
}

async function tick() {
  try {
    const [m, h] = await Promise.all([
      fetch(`/api/metrics?range=${S.range}`).then((r) => r.json()),
      fetch("/api/health").then((r) => r.json()).catch(() => null),
    ]);
    S.last = m; S.health = h; S.okAt = Date.now();
    renderHealth(h);
    render();
  } catch (e) {
    $("#liveDot").className = "dot bad";
    $("#updated").textContent = "대시보드 서버 연결 끊김";
  }
}

// 재학습 서버 상태 (천천히 바뀜 → 15초마다)
async function tickTrainer() {
  try { S.trainer = (await fetch("/api/retrain").then((r) => r.json())).trainer || {}; } catch (e) { S.trainer = null; }
  renderSideTrainer(S.trainer);
  renderServers(S.health, S.trainer);
}

// ───────── 조작 ─────────
const seg = $("#range");
const syncSeg = () => seg.querySelectorAll("button").forEach((b) => b.classList.toggle("on", b.dataset.v === S.range));
seg.addEventListener("click", (e) => {
  const b = e.target.closest("button");
  if (!b) return;
  S.range = b.dataset.v; store.set("range", S.range); syncSeg(); tick();
});
syncSeg();
window.addEventListener("themechange", render);

// 스크롤 위치에 맞춰 메뉴 강조 (다른 페이지로 가는 메뉴는 그대로 이동)
const links = [...document.querySelectorAll('#nav a[href^="#"]')];
const io = new IntersectionObserver((es) => es.forEach((e) => {
  if (e.isIntersecting) links.forEach((a) => a.classList.toggle("active", a.getAttribute("href") === "#" + e.target.id));
}), { rootMargin: "-20% 0px -70% 0px" });
document.querySelectorAll(".section-title[id]").forEach((s) => io.observe(s));
if (location.hash) links.forEach((a) => a.classList.toggle("active", a.getAttribute("href") === location.hash));
links.forEach((a) => a.addEventListener("click", (e) => { e.preventDefault(); document.querySelector(a.getAttribute("href")).scrollIntoView({ behavior: "smooth", block: "start" }); }));

setInterval(() => {
  if (S.okAt) { const s = Math.floor((Date.now() - S.okAt) / 1000); $("#updated").textContent = s < 2 ? "방금 갱신" : `${s}초 전`; }
}, 1000);
tick();
setInterval(tick, POLL_MS);
tickTrainer();
setInterval(tickTrainer, 15000);
