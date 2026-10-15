/* 모델 · 재학습 페이지의 '모델' 부분 — 서비스 중 모델 · 시험 성적 · 실제 판별 품질 (확신도 분포 · 검토 퍼널)
   재학습 · 검토 부분은 retrain.js. 이름이 겹치지 않게 이 파일의 이름은 M 으로 시작 */
"use strict";

const M = { metrics: null, health: null, runs: null };
const M_SCORES = [
  ["orig_acc", "전체 정확도", "시험 사진 전부"], ["orig_macro_f1", "macro-F1", "캐릭터별 점수 평균"],
  ["orig_anime_acc", "애니 장면", ""], ["orig_real_acc", "장난감 사진(실사)", ""],
  ["direct_precision", "바로 답 정확도", "확신도 ≥ 기준 + ML 같은 답"], ["direct_rate", "바로 답 비율", "나머지는 후보 3개"],
];

function mRenderModel() {
  const h = M.health, m = M.metrics, c = C();
  const up = h && h.up;
  const hero = $("#hero");
  hero.style.setProperty("--status", up ? c.mint : c.red);
  hero.style.setProperty("--status-glow", rgba(up ? c.mint : c.red, 0.3));
  const ver = up ? (h.model?.version || "") : "";
  const [name, date] = ver.split("@");
  $("#mName").textContent = up ? (name || "—") : "추론 서버 응답 없음";
  $("#mSub").textContent = up ? `SigLIP2 판별(DL) + LDA·kNN 교차 확인(ML) · ${date ? date + " 학습" : ""}` : "도커실행.bat 로 다시 켜세요";
  $("#mClasses").textContent = up ? `${num(h.model?.num_classes)}종` : "—";
  $("#mDevice").textContent = up ? (h.model?.device || "—").toUpperCase() : "—";
  $("#mTh").textContent = m ? `확신도 ${m.threshold}` : "—";
  $("#mChips").innerHTML = up ? `<span class="chip"><i style="background:${c.pink}"></i>DL ${esc(ver)}</span>`
    + `<span class="chip"><i style="background:${c.lilac}"></i>ML ${esc(h.ml?.version || "없음")}</span>`
    + `<span class="chip">추론 ${num(h.ping_ms, 1)}ms</span>` : "";

  // 시험 성적 — 서비스 중 모델을 채점한 가장 최근 회차(리허설 제외)의 '지금 모델' 점수
  // 단, 그 회차가 채점한 모델이 지금 서비스 중인 버전이 아니면(관리자가 직접 교체) 그 버전의 학습 기록 점수(version.json scores)를 보여 줌
  const serving = h?.serving?.version, own = ((M.trainer || {}).versions_info || []).find((v) => v.version === serving);
  let run = (M.runs || []).find((r) => r.metrics && r.metrics.current && r.trigger !== "rehearsal");
  if (run && serving && run.prev_version && run.prev_version !== serving && own?.scores) run = null;
  let cur, sub;
  if (run) {
    cur = run.metrics.current;
    sub = `원본 시험지 ${num((run.metrics.n || {}).orig_test)}장 · 학습에 안 쓴 사진 · ${kst(run.finished_at || run.created_at)} 채점`;
  } else if (own?.scores) {
    cur = own.scores;
    sub = `${esc(serving)} 학습 회차 시험지 ${num(cur.n_test)}장 · 학습에 안 쓴 사진 · ${kst(cur.graded_at)} 채점`;
  } else { $("#scores").innerHTML = `<div class="empty">아직 채점 기록이 없어요</div>`; return; }
  $("#scoreSub").textContent = sub;
  $("#scores").innerHTML = M_SCORES.map(([k, label, sub]) => {
    const v = cur[k], w = v == null ? 0 : Math.max(2, Math.min(100, ((v - 80) / 20) * 100));   // 80~100% 구간을 막대 전체로
    const bg = k === "direct_precision" ? c.mint : k === "orig_real_acc" ? c.amber : `linear-gradient(90deg, ${c.pink}, ${c.lilac})`;
    return `<div class="score"><span>${label}${sub ? `<small>${sub}</small>` : ""}</span>
      <div class="fbar"><i style="width:${w}%;background:${bg}"></i></div><b>${v == null ? "—" : num(v, 2) + "%"}</b></div>`;
  }).join("") + `<div class="muted" style="font-size:11.5px">막대는 80~100% 구간 · 기준점은 재학습 교체 기준에 그대로 쓰여요</div>`;
}

function mRenderQuality() {
  const m = M.metrics;
  if (!m || !m.kpi || !m.confidence) return;
  const c = C(), th = m.threshold, conf = m.confidence;
  const bins = { start: 0, end: 1.0001, size: 0.025 };
  plot("cConf", [
    { type: "histogram", x: conf.review || [], xbins: bins, name: "후보 제시", marker: { color: rgba(c.lilac, 0.8) }, hovertemplate: "후보 제시 · 확신도 %{x}<br>%{y}건<extra></extra>" },
    { type: "histogram", x: conf.direct || [], xbins: bins, name: "바로 결과", marker: { color: c.pink }, hovertemplate: "바로 결과 · 확신도 %{x}<br>%{y}건<extra></extra>" },
  ], layout({
    barmode: "stack", xaxis: { range: [0, 1.01], tickformat: ".0%", gridcolor: "rgba(0,0,0,0)" },
    shapes: [{ type: "line", x0: th, x1: th, yref: "paper", y0: 0, y1: 1, line: { color: c.ink2, width: 1.5, dash: "dot" } },
      { type: "rect", x0: 0, x1: th, yref: "paper", y0: 0, y1: 1, fillcolor: rgba(c.lilac, 0.06), line: { width: 0 }, layer: "below" }],
    annotations: [{ x: th, yref: "paper", y: 1, text: `기준 ${th}`, showarrow: false, xanchor: "right", xshift: -6, font: { color: c.ink2, size: 12 } },
      { x: th / 2, yref: "paper", y: 0.92, text: "확신도 낮음 → 후보 제시", showarrow: false, font: { color: c.lilac, size: 12 } }],
  }));

  const f = m.funnel, k = m.kpi;
  const steps = [
    ["전체 판별", f.total, `linear-gradient(90deg, ${c.pink}, ${c.lilac})`],
    ["바로 결과", f.direct, c.mint],
    ["후보 제시", f.review, c.amber],
    ["사용자 응답", f.feedback, c.lilac],
    ["오답 신고", f.corrected, c.red],
  ];
  $("#funnel").innerHTML = steps.map(([name, n, bg]) => {
    const w = f.total ? (n / f.total) * 100 : 0;
    return `<div class="fstep"><span>${name}</span><div class="fbar"><i style="width:${Math.max(w, n ? 2 : 0)}%;background:${bg}"></i><em>${num(w, 1)}%</em></div><b>${num(n)}</b></div>`;
  }).join("");
  $("#agree").innerHTML = `<div class="ring" id="ringAgree" style="width:58px;height:58px"></div>
    <div><b>${num(k.agree_rate, 1)}%</b>DL과 ML(kNN)의 판단 일치율 — 의견이 다르거나 확신도가 ${th} 미만이면 자동으로 사용자에게 후보를 보여줘요.</div>`;
  ring($("#ringAgree"), (k.agree_rate || 0) / 100, c.lilac, "");
}

async function mTick() {
  try {
    const [m, h] = await Promise.all([
      fetch("/api/metrics?range=all").then((r) => r.json()),
      fetch("/api/health").then((r) => r.json()).catch(() => null),
    ]);
    M.metrics = m; M.health = h;
    mRenderModel(); mRenderQuality();
  } catch (e) { /* 연결 끊김 표시는 retrain.js 가 함 */ }
}
async function mTickRuns() {
  try { const d = await fetch("/api/retrain").then((r) => r.json()); M.runs = d.runs || []; M.trainer = d.trainer || {}; mRenderModel(); } catch (e) {}
}
window.addEventListener("themechange", () => { mRenderModel(); mRenderQuality(); });
mTick(); setInterval(mTick, 5000);
mTickRuns(); setInterval(mTickRuns, 15000);
