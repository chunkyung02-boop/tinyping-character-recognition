/* 재학습 · 검토 페이지 — /api/retrain(10초) · /api/review · /api/metrics(자주 헷갈린 쌍) · /api/health(사이드바) */
"use strict";

const RT_TRIGGER = { schedule: "자동", manual: "버튼", rollback: "되돌리기", rehearsal: "리허설", upload: "모델 올림", manual_swap: "관리자 교체" };
const RT_SOURCE = { seed: "처음 모델", retrain: "자동 재학습", upload: "관리자가 올림" };
const RT_STEPS = [["checking", "확인"], ["preparing", "준비"], ["training", "캐글 학습"], ["grading", "채점"], ["deploy", "교체"]];
const RT = { busy: false, okAt: 0 };
const mins = (iso) => Math.max(0, Math.floor((Date.now() - new Date(iso)) / 60000));
const hm = (iso) => (iso ? new Date(iso).toLocaleTimeString("ko-KR", { hour: "2-digit", minute: "2-digit", hour12: false }) : "—");
const md = (iso) => (iso ? new Date(iso).toLocaleDateString("ko-KR", { month: "long", day: "numeric" }) : "");

// ───────── 재학습 상태 ─────────
function render(d) {
  const t = d.trainer || {}, cfg = t.settings || {}, p = t.pending || {};
  const up = t.up !== false && t.serving !== undefined;
  const run = t.running, runs = d.runs || [];
  RT.busy = !up || !!run;
  renderSideTrainer(t);

  // 한눈에
  const active = (t.versions_info || []).find((v) => v.active);
  $("#tServing").textContent = up ? t.serving || "—" : "연결 안 됨";
  $("#tServingSub").textContent = up ? `${RT_SOURCE[active?.source] || ""}${t.previous ? ` · 되돌리면 ${t.previous}` : ""}` : "";
  const need = cfg.min_new || 30, n = p.new ?? 0;
  $("#tData").innerHTML = `${num(n)}<em>/ ${need}장</em>`;
  $("#tBar").style.width = `${Math.min(1, n / need) * 100}%`;
  $("#tDataSub").textContent = `새 사진 · 쓸 수 있는 전체 ${num(p.kept ?? 0)}장`;
  $("#tNext").textContent = run ? "학습 중" : hm(t.next_check);
  $("#tNextSub").textContent = run ? `${mins(run.started_at)}분째` : `${md(t.next_check)} · ${need}장 이상이면 학습`;

  // 진행 막대: 학습 중이면 지금 단계, 쉬는 중이면 마지막 재학습 회차가 어디까지 갔는지
  const stage = run ? (RT_STATUS[run.stage] || [run.stage])[0] : "";
  $("#rtSrv").innerHTML = !up ? `<span class="pill lo">재학습 서버 꺼짐</span>`
    : run ? `<span class="pill mid">${esc(stage)}</span>` : `<span class="pill hi">대기 중</span>`;
  $("#rtKaggle").innerHTML = !up ? "" : t.kaggle_ready ? `<span class="pill hi">캐글 연결됨</span>` : `<span class="pill lo">캐글 연결 전</span>`;
  $("#rtLog").hidden = !(up && t.kernel_url);
  if (t.kernel_url) $("#rtLog").href = t.kernel_url;
  const last = runs.find((r) => ["schedule", "manual", "rehearsal"].includes(r.trigger));
  let done = 0, cls = "";                                   // done = 끝난 단계 수 · cls = 그다음 단계 (now 진행 중 · held 보류)
  if (run) { done = Math.max(0, RT_STEPS.findIndex(([k]) => k === run.stage)); cls = "now"; }
  else if (last?.status === "deployed") done = RT_STEPS.length;
  else if (last?.status === "rejected") { done = 4; cls = "held"; }
  $("#rtSteps").innerHTML = RT_STEPS.map(([, name], i) => {
    const st = i < done ? "done" : i === done ? cls : "";
    const sub = st === "now" ? `${mins(run.stage_at || run.started_at)}분째` : st === "held" ? "보류" : "";
    return `<li class="${st}"><i>${st === "done" ? "✓" : i + 1}</i><b>${name}</b><small>${sub}</small></li>`;
  }).join("");
  $("#rtNow").innerHTML = !up ? `<span class="muted">${esc(t.error || d.error || "재학습 서버 응답 없음")} — 도커실행.bat 으로 함께 켜져요</span>`
    : run ? `${esc(RT_TRIGGER[run.trigger] || run.trigger)} · ${kst(run.started_at)} 시작 · 전체 <b>${mins(run.started_at)}분째</b><br><span class="muted">학습 중에는 재학습 · 올리기 · 되돌리기가 잠겨요</span>`
    : last ? `마지막 재학습 <b>${kst(last.started_at || last.created_at)}</b> ${pill(last.status)}<br><span class="muted">${esc(last.reason || "")}</span>`
    : `<span class="muted">아직 재학습 기록이 없어요</span>`;
  $("#rtRun").disabled = RT.busy || !t.kaggle_ready;

  // 모델 버전
  $("#rtVersions").innerHTML = (t.versions_info || []).slice().reverse().map((v) => {
    const tag = v.active ? `<span class="pill hi">서비스 중</span>`
      : v.source === "upload" && !v.deployed ? (v.check?.ok ? `<button class="rt-mini" data-activate="${esc(v.version)}">교체</button>` : `<span class="pill lo">시험 실패</span>`)
      : `<span class="pill">이전</span>`;
    const note = v.source === "upload" ? esc(v.filename || "") : v.run_id ? `회차 ${esc(v.run_id)}` : "";
    return `<div class="rp-ver inner"><b>${esc(v.version)}</b><div><span>${RT_SOURCE[v.source] || "—"}</span><small>${note}${v.created_at ? (note ? " · " : "") + kst(v.created_at) : ""}</small></div>${tag}</div>`;
  }).join("") || `<div class="empty">버전 없음</div>`;
  $("#rtBack").disabled = RT.busy || !t.previous;
  $("#rtUpload").disabled = RT.busy;

  // 재학습 기록 — 결과 · 점수(기준 통과 ✓ / 미달 ✗) · 이유
  $("#rtList").innerHTML = runs.map((r) => {
    const m = r.metrics || {}, cur = m.current || {}, cand = m.candidate || {}, g = r.gate || {};
    const user = g.better_for_users?.basis === "user";
    const chip = (label, a, b, ok, unit = "") => `<span class="rp-m ${ok == null ? "" : ok ? "ok" : "no"}">${label} ${num(a, 2)} → <b>${num(b, 2)}${unit}</b></span>`;
    const scores = m.current ? `<div class="rp-ms">
        ${chip("원본 F1", cur.orig_macro_f1, cand.orig_macro_f1, g.keep_old?.ok)}
        ${chip(user ? "사용자" : "실사", user ? cur.user_acc : cur.orig_real_acc, user ? cand.user_acc : cand.orig_real_acc, g.better_for_users?.ok)}
        ${chip("바로답", cur.direct_precision, cand.direct_precision, g.direct_precision?.ok, "%")}</div>` : "";
    const facts = [
      r.n_user_train != null ? `새 사진 ${num(r.n_new)} · 학습 ${num(r.n_user_train)} · 시험 ${num(r.n_user_test)}` : "",
      r.train_seconds ? `캐글 ${num(r.train_seconds / 60, 1)}분 ${esc((r.gpu || "").replace("Tesla ", ""))}` : "",
      r.model_version ? `${esc(r.model_version)}${r.prev_version ? ` ← ${esc(r.prev_version)}` : ""}` : "",
    ].filter(Boolean).join(" · ");
    return `<div class="rp-run inner">
      <div class="rp-run-h">${r.status === "uploaded" && !(t.versions || []).includes(r.model_version) ? `<span class="pill">올림 · 보관됨</span>` : pill(r.status)}<b>${kst(r.started_at || r.created_at)}</b><span class="muted">${esc(RT_TRIGGER[r.trigger] || r.trigger)}</span></div>
      ${scores}${r.reason ? `<div class="rp-why">${esc(r.reason)}</div>` : ""}${facts ? `<div class="rp-facts">${facts}</div>` : ""}</div>`;
  }).join("") || `<div class="empty">${esc(d.error || "아직 재학습 기록이 없어요")}</div>`;
  $("#rtRules").innerHTML = `<b>교체 기준</b> 원본 F1 ${cfg.f1_tolerance ?? 0.5}%p 넘게 안 떨어짐 · 사용자 정확도 지금 이상 (사용자 시험 ${cfg.min_user_test ?? 20}장 미만이면 실사) · 바로답 ${cfg.direct_min ?? 99.5}% 이상`;
}

async function tick() {
  try { render(await fetch("/api/retrain").then((r) => r.json())); RT.okAt = Date.now(); $("#liveDot").className = "dot"; }
  catch (e) { $("#rtSrv").innerHTML = `<span class="pill lo">대시보드 서버 연결 끊김</span>`; $("#liveDot").className = "dot bad"; renderSideTrainer(null); }
}
async function tickHealth() {
  try { renderHealth(await fetch("/api/health").then((r) => r.json())); } catch (e) { renderHealth(null); }
}

// 자주 헷갈린 쌍 (사용자가 '틀려요'로 고친 것)
async function tickPairs() {
  let pairs = [];
  try { pairs = (await fetch("/api/metrics?range=all").then((r) => r.json())).pairs || []; } catch (e) { return; }
  $("#pairs").innerHTML = pairs.length ? pairs.slice(0, 6).map((p) => `<div class="pair inner">
      <div class="who"><img class="ava" src="${thumb(p.pred)}" alt=""><span class="x">${esc(p.pred)}</span></div>
      <span class="arrow">→</span>
      <div class="who"><img class="ava" src="${thumb(p.truth)}" alt=""><span class="o">${esc(p.truth)}</span></div>
      <span class="n">${num(p.n)}</span></div>`).join("") + `<div class="side-note" style="padding:6px 2px 0">숫자 = 사용자가 '틀려요'로 고친 횟수</div>`
    : `<div class="empty">아직 사용자가 고친 오답이 없어요</div>`;
}

// ───────── 버튼 ─────────
async function rtAction(action, question, msgEl) {
  if (!confirm(question)) return;
  msgEl.textContent = "요청 중…";
  try {
    const r = await post(`/api/retrain/${action}`);
    msgEl.textContent = r.ok ? (r.message || `${r.from} → ${r.version} 로 되돌렸어요`) : fail(r);
  } catch (e) { msgEl.textContent = "대시보드 서버 연결 끊김"; }
  tick();
}
$("#rtRun").addEventListener("click", () => rtAction("run", "쌓인 데이터로 지금 재학습을 시작할까요?\n캐글 GPU에서 학습 · 채점(약 20분)하고, 기준을 통과할 때만 모델을 바꿔요.", $("#rtMsg")));
$("#rtBack").addEventListener("click", () => rtAction("rollback", "이전 모델로 되돌릴까요?\n판별 서버가 바로 이전 버전을 쓰게 돼요.", $("#rtUpMsg")));

// 관리자가 모델 파일 올리기 → 시험 판별 → [교체]
$("#rtUpload").addEventListener("click", () => $("#rtFile").click());
$("#rtFile").addEventListener("change", async (e) => {
  const f = e.target.files[0];
  e.target.value = "";
  if (!f) return;
  const msg = $("#rtUpMsg");
  msg.textContent = `올리는 중… ${f.name} (${num(f.size / 1048576, 0)}MB) — 시험 판별까지 1~2분 걸려요`;
  $("#rtUpload").disabled = true;
  try {
    const r = await fetch("/api/model/upload", { method: "POST", body: f, headers: { "Content-Type": "application/zip", "X-Filename": encodeURIComponent(f.name) } })
      .then((x) => x.json());
    msg.innerHTML = r.ok ? `✅ <b>${esc(r.version)}</b> 등록 · 시험 판별 통과 — 위 목록에서 <b>교체</b>를 누르면 적용돼요${(r.warnings || []).length ? `<br><span class="muted">${esc(r.warnings.join(" · "))}</span>` : ""}`
      : esc(fail(r));
  } catch (err) { msg.textContent = "올리기 실패 (연결 끊김)"; }
  tick();
});
$("#rtVersions").addEventListener("click", async (e) => {
  const b = e.target.closest("[data-activate]");
  if (!b) return;
  const v = b.dataset.activate;
  if (!confirm(`${v} 로 교체할까요?\n판별 서버가 시험 판별을 한 번 더 한 뒤 바로 바꿔요. 문제가 있으면 [이전 모델로 되돌리기].`)) return;
  const msg = $("#rtUpMsg");
  msg.textContent = `${v} 로 교체 중…`;
  const r = await post("/api/model/activate", { version: v });
  msg.textContent = r.ok ? `${r.from} → ${r.version} 로 교체했어요` : fail(r);
  tick();
});

// ───────── 관리자 검토 ─────────
const RV = { classes: [], others: [], counts: {} };
function reviewCount() {
  const c = RV.counts;
  $("#tReview").innerHTML = `${num(c.pending ?? 0)}<em>건</em>`;
  $("#tReviewSub").textContent = `검토 필요 ${num(c.needs_review)}건 중 사진 있는 것`;
  $("#rvCount").textContent = `남은 것 ${num(c.pending)}건 · 끝낸 것 ${num(c.reviewed)}건`;
}
async function loadReview() {
  let d;
  try { d = await fetch("/api/review").then((r) => r.json()); } catch (e) { d = { error: "연결 끊김" }; }
  RV.counts = d.counts || {};
  RV.classes = d.classes || RV.classes;
  RV.others = d.others || RV.others;
  $("#rvNames").innerHTML = RV.classes.map((n) => `<option value="${esc(n)}">`).join("")
    + RV.others.map((n) => `<option value="${esc(n)}" label="학습 안 함">`).join("");
  if (d.error) { $("#rvCount").textContent = d.error; $("#rvGrid").innerHTML = ""; return; }
  reviewCount();
  $("#rvGrid").innerHTML = (d.items || []).map((it) => {
    const top = (it.top3 || []).slice(0, 3);
    const fb = it.feedback ? (it.feedback.is_correct ? "맞아요" : esc(it.feedback.correct_name || "틀려요")) : "응답 없음";
    return `<div class="rp-rv inner" data-id="${esc(it.req_id)}">
      <div class="rp-rv-img">${it.url ? `<img src="${esc(it.url)}" alt="">` : "사진 없음"}</div>
      <div class="rp-rv-body">
        <div class="rp-rv-meta"><span>모델 답</span><b>${esc(it.pred_name)} <em>${num((it.confidence || 0) * 100, 0)}%</em></b></div>
        <div class="rp-rv-meta"><span>사용자</span><b class="${it.feedback && !it.feedback.is_correct ? "x" : ""}">${fb}</b></div>
        ${it.ml_name && it.ml_name !== it.pred_name ? `<div class="rp-rv-meta"><span>ML</span><b>${esc(it.ml_name)}</b></div>` : ""}
        <div class="rp-rv-q">정답은?</div>
        <div class="rp-rv-picks">${top.map((t) => `<button data-label="${esc(t.name)}"><img src="${thumb(t.name)}" alt="">${esc(t.name)}</button>`).join("")}</div>
        <div class="rp-rv-in"><input list="rvNames" placeholder="다른 캐릭터 이름"><button class="rt-mini" data-pick>저장</button></div>
        <div class="rp-rv-etc"><button data-verdict="unlearned">학습 안 한 티니핑</button><button data-verdict="not_tiniping">티니핑 아님</button><button data-verdict="skip">모르겠음</button><small>${kst(it.created_at)}</small></div>
      </div>
    </div>`;
  }).join("") || `<div class="empty">검토할 사진이 없어요 ✨<br><small>사진이 저장된 판별만 여기에 나와요</small></div>`;
}
async function saveReview(card, verdict, label) {
  if (verdict === "label" && !label) { alert("이름을 입력하거나 골라 주세요"); return; }
  if (verdict === "label" && !RV.classes.includes(label)) {           // 도감(학습한 68종) 밖 이름 → 학습 안 한 티니핑
    if (!confirm(`'${label}' 은(는) 학습한 캐릭터가 아니에요.\n'학습 안 한 티니핑'으로 저장할까요? (재학습엔 안 쓰고 새 캐릭터 후보로 남겨요)`)) return;
    verdict = "unlearned";
  }
  if (verdict === "unlearned" && RV.classes.includes(label)) { alert("학습한 캐릭터예요 — 위 후보나 이름으로 정답을 골라 주세요"); return; }
  card.classList.add("saving");
  const r = await post("/api/review", { req_id: card.dataset.id, verdict, label });
  if (!r.ok) { card.classList.remove("saving"); alert(fail(r)); return; }
  card.classList.remove("saving");
  card.classList.add("done");
  const done = {
    label: `✅ <b>${esc(label)}</b> 로 저장<br><small>다음 재학습 재료가 돼요</small>`,
    unlearned: `🆕 학습 안 한 티니핑${label ? ` · <b>${esc(label)}</b>` : ""}<br><small>재학습엔 안 쓰고 새 캐릭터 후보로 남겨요</small>`,
    not_tiniping: "🚫 티니핑 아님<br><small>재학습에서 빼요</small>",
    skip: "⏭ 모르겠음<br><small>목록에서만 빼요</small>",
  };
  card.querySelector(".rp-rv-body").innerHTML = `<div class="rp-rv-done">${done[verdict]}</div>`;
  RV.counts.pending = Math.max(0, (RV.counts.pending || 1) - 1);
  RV.counts.reviewed = (RV.counts.reviewed || 0) + 1;
  reviewCount();
}
$("#rvGrid").addEventListener("click", (e) => {
  const card = e.target.closest(".rp-rv");
  const b = e.target.closest("button");
  if (!card || !b || card.classList.contains("done")) return;
  if (b.dataset.label) saveReview(card, "label", b.dataset.label);
  else if (b.hasAttribute("data-pick")) saveReview(card, "label", card.querySelector("input").value.trim());
  else if (b.dataset.verdict === "unlearned") saveReview(card, "unlearned", card.querySelector("input").value.trim() || null);
  else if (b.dataset.verdict) saveReview(card, b.dataset.verdict, null);
});
$("#rvGrid").addEventListener("keydown", (e) => {
  if (e.key === "Enter" && e.target.matches("input")) e.target.closest(".rp-rv").querySelector("[data-pick]").click();
});

setInterval(() => {
  if (RT.okAt) { const s = Math.floor((Date.now() - RT.okAt) / 1000); $("#updated").textContent = s < 2 ? "방금 갱신" : `${s}초 전`; }
}, 1000);
tick(); tickHealth(); tickPairs(); loadReview();
setInterval(tick, 10000);
setInterval(tickHealth, 5000);
setInterval(tickPairs, 60000);
