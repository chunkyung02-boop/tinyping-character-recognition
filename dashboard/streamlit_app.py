"""티니핑 분류기 운영 대시보드 (Streamlit)

실행:   (예비 버전) python -m streamlit run streamlit_app.py → http://localhost:8501
읽는 곳: inference-server/data/usage.db  (추론 서버가 요청마다 1줄씩 기록)
        서버 상태는 추론 서버의 /health 로 확인
실시간: 5초마다 자동 새로고침 (왼쪽 사이드바에서 끌 수 있음)
"""
from __future__ import annotations

import json
import os
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

import pandas as pd
import plotly.graph_objects as go
import requests
import streamlit as st

ROOT = Path(__file__).resolve().parents[1]
DB = Path(os.getenv("LOG_DB", ROOT / "inference-server" / "data" / "usage.db"))
SERVER = os.getenv("SERVER_URL", "http://127.0.0.1:8010")
CONF_THRESHOLD = 0.6

PINK, PINK_LIGHT, LILAC, INK, GRID = "#FF4F9A", "#FFB3D1", "#B388FF", "#3A2340", "#F3E6EE"
FONT = "Pretendard, 'Malgun Gothic', sans-serif"

st.set_page_config(page_title="티니핑 분류기 대시보드", page_icon="🎀", layout="wide")


# ───────────────────────── 데이터 ─────────────────────────
@st.cache_data(ttl=2)
def load() -> tuple[pd.DataFrame, pd.DataFrame]:
    if not DB.exists():
        return pd.DataFrame(), pd.DataFrame()
    with sqlite3.connect(DB, timeout=5) as con:
        logs = pd.read_sql("SELECT * FROM inference_logs", con, parse_dates=["created_at"])
        fb = pd.read_sql("SELECT * FROM feedback", con, parse_dates=["created_at"])
    return logs, fb


@st.cache_data(ttl=5)
def health() -> dict | None:
    try:
        return requests.get(f"{SERVER}/health", timeout=1.5).json()
    except requests.RequestException:
        return None


def style(fig: go.Figure, height: int = 320) -> go.Figure:
    fig.update_layout(height=height, margin=dict(l=48, r=48, t=36, b=36), font=dict(family=FONT, color=INK, size=13),
                      plot_bgcolor="white", paper_bgcolor="rgba(0,0,0,0)", bargap=0.08,
                      legend=dict(orientation="h", yanchor="bottom", y=1.02, x=0))
    fig.update_xaxes(showgrid=False, linecolor=GRID, automargin=True)
    fig.update_yaxes(gridcolor=GRID, zeroline=False, automargin=True)
    return fig


def chart(fig: go.Figure):
    st.plotly_chart(fig, theme=None, config={"displayModeBar": False})


# ───────────────────────── 사이드바 ─────────────────────────
with st.sidebar:
    st.header("보기 설정")
    source = st.segmented_control("데이터", ["전체", "실사용", "테스트"], default="전체", required=True,
                                  help="실사용 = 앱에서 온 요청 · 테스트 = test_traffic.py 가 보낸 test 사진")
    period = st.selectbox("기간", ["최근 1시간", "오늘", "최근 7일", "전체"], index=3)
    auto = st.toggle("5초마다 자동 새로고침", value=True)
    st.divider()
    st.caption(f"기록 파일\n\n`{DB}`")
    st.caption(f"추론 서버 `{SERVER}`")


# ───────────────────────── 본문 ─────────────────────────
@st.fragment(run_every=5 if auto else None)
def body():
    h = health()
    head_l, head_r = st.columns([3, 2], vertical_alignment="bottom")
    head_l.title("🎀 티니핑 분류기 · 운영 대시보드")
    if h:
        m, ml = h.get("model", {}), h.get("ml", {})
        head_r.success(f"**서버 정상** · {m.get('device', '?').upper()} · {m.get('version', '')} + {ml.get('version', 'ML 없음')}",
                       icon="🟢")
    else:
        head_r.error("**서버 꺼짐** — inference-server/서버실행.bat 을 실행하세요", icon="🔴")

    logs, fb = load()
    if logs.empty:
        st.info("아직 기록이 없어요. 앱에서 사진을 찍거나 `python inference-server/test_traffic.py` 로 테스트 기록을 만들어 보세요.")
        return

    now = datetime.now()
    today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    if source == "실사용":
        logs = logs[logs["source"] == "app"]
    elif source == "테스트":
        logs = logs[logs["source"] == "test_replay"]
    start = {"최근 1시간": now - timedelta(hours=1), "오늘": today, "최근 7일": now - timedelta(days=7)}.get(period)
    if start is not None:
        logs = logs[logs["created_at"] >= start]
    fb = fb[fb["log_id"].isin(logs["id"])]
    ok = logs[logs["status"] == "ok"]

    if (logs["source"] == "test_replay").any():
        st.caption("🧪 **테스트 트래픽 포함** — 모델이 학습에 쓰지 않은 test 사진을 실제 서버에 보낸 기록입니다. "
                   "사용자 ID는 가상(test_user_NN)이며, 사이드바에서 **실사용**만 따로 볼 수 있어요.")
    if logs.empty:
        st.info("선택한 조건에 맞는 기록이 없어요.")
        return

    # 시간 단위: 기록 범위에 맞춰 분/시간/일
    span = logs["created_at"].max() - logs["created_at"].min()
    freq, unit = ("1min", "1분") if span <= timedelta(hours=2) else ("1h", "1시간") if span <= timedelta(days=2) else ("1D", "1일")
    per = logs.set_index("created_at").resample(freq).size()
    lat_per = ok.set_index("created_at")["total_ms"].resample(freq).mean()

    # ── 핵심 지표 ──
    lat = ok["total_ms"]
    fixed = int((fb["is_correct"] == 0).sum())
    c = st.columns(6)
    c[0].metric("총 요청", f"{len(logs):,}건", f"오늘 {int((logs['created_at'] >= today).sum()):,}건",
                delta_color="off", delta_arrow="off", border=True)
    c[1].metric("사용자 수", f"{logs['user_id'].nunique():,}명",
                f"1인당 {len(logs) / max(1, logs['user_id'].nunique()):.1f}건", delta_color="off", delta_arrow="off",
                border=True, help="앱이 보내는 익명 ID 기준 고유 사용자 수")
    c[2].metric("평균 추론 시간", f"{lat.mean():.1f}ms", f"느린 5%: {lat.quantile(0.95):.0f}ms 이상",
                delta_color="off", delta_arrow="off", border=True,
                help="사진 수신 → 판별 → 추천까지 서버 처리 시간 (네트워크 제외)")
    c[3].metric("검토 필요", f"{ok['needs_review'].mean() * 100:.1f}%", f"{int(ok['needs_review'].sum()):,}건",
                delta_color="off", delta_arrow="off", border=True,
                help=f"확신도 {CONF_THRESHOLD} 미만이거나 DL·ML 의견이 달라 사용자에게 후보를 보여준 비율")
    c[4].metric("사용자 정정", f"{fixed / max(1, len(fb)) * 100:.1f}%", f"피드백 {len(fb):,}건 중 {fixed}건",
                delta_color="off", delta_arrow="off", border=True,
                help="사용자가 '틀려요'를 누르고 정답을 고른 비율 (피드백을 보낸 요청 기준)")
    err = (logs["status"] != "ok").mean() * 100
    c[5].metric("오류율", f"{err:.1f}%", f"{int((logs['status'] != 'ok').sum())}건", delta_color="off",
                delta_arrow="off", border=True, help="이미지가 아니거나 15MB를 넘는 파일")

    # ── 요청 추이 + 추론 시간 분포 ──
    l, r = st.columns([3, 2])
    with l:
        st.subheader(f"{unit} 단위 요청 수 · 평균 추론 시간")
        fig = go.Figure()
        fig.add_bar(x=per.index, y=per.values, name="요청 수", marker_color=PINK_LIGHT)
        fig.add_scatter(x=lat_per.index, y=lat_per.values, name="평균 추론 시간(ms)", yaxis="y2",
                        mode="lines+markers", line=dict(color=PINK, width=3), connectgaps=False)
        fig.update_layout(yaxis=dict(rangemode="tozero"),
                          yaxis2=dict(overlaying="y", side="right", showgrid=False, rangemode="tozero", ticksuffix="ms"))
        chart(style(fig))
    with r:
        st.subheader("추론 시간 분포")
        p50, p95 = lat.quantile(0.5), lat.quantile(0.95)
        fig = go.Figure(go.Histogram(x=lat, nbinsx=40, marker_color=PINK_LIGHT, name="요청"))
        for v, name, color in ((p50, "중앙값", LILAC), (p95, "느린 5%", PINK)):
            fig.add_vline(x=v, line=dict(color=color, width=2, dash="dash"),
                          annotation_text=f"{name} {v:.0f}ms", annotation_position="top right")
        fig.update_layout(xaxis=dict(ticksuffix="ms"), showlegend=False)
        chart(style(fig))
        st.caption(f"평균 구성: DL(판별) **{ok['dl_ms'].mean():.1f}ms** + ML(추천·검토) **{ok['ml_ms'].mean():.1f}ms**")

    # ── 요청 간격과 추론 시간 (GPU 절전 영향) ──
    gap = ok.sort_values("created_at").assign(
        간격=lambda d: d["created_at"].diff().dt.total_seconds()).dropna(subset=["간격"])
    if len(gap) >= 10:
        cuts = [-1, 0.2, 1, 5, float("inf")]
        labels = ["0.2초 미만 (연달아)", "0.2~1초", "1~5초", "5초 이상"]
        gap["구간"] = pd.cut(gap["간격"], cuts, labels=labels)
        g = gap.groupby("구간", observed=False)["total_ms"].agg(["median", "size"])
        l, r = st.columns([3, 2])
        with l:
            st.subheader("직전 요청과의 간격별 추론 시간")
            fig = go.Figure(go.Bar(x=[x.replace(" (", "<br>(") for x in g.index.astype(str)], y=g["median"],
                                   marker_color=[PINK_LIGHT, PINK, PINK, PINK],
                                   text=[f"{m:.0f}ms<br>({n}건)" if n else "기록 없음" for m, n in zip(g["median"].fillna(0), g["size"])],
                                   textposition="outside"))
            fig.update_layout(yaxis=dict(ticksuffix="ms", rangemode="tozero"), showlegend=False)
            chart(style(fig, 300))
        with r:
            st.subheader("모니터링으로 찾은 점")
            fast = g.loc[g.index[0], "median"]
            slow = gap.loc[gap["간격"] >= 0.2, "total_ms"].median()
            if pd.notna(fast) and pd.notna(slow) and slow > fast * 1.5:
                st.warning(f"요청이 **연달아 올 때 {fast:.0f}ms**, **잠시 쉬었다 오면 {slow:.0f}ms** — "
                           f"약 **{slow / fast:.1f}배** 느려요.", icon="🔍")
            st.markdown("- **원인 (측정으로 확인):** 노트북 GPU가 대기 중 절전 상태(630MHz)로 내려가 있다가, "
                        "요청이 오면 다시 올라오는 동안 모델 계산이 느려짐 (9.6ms → 79.8ms)\n"
                        "- **대응:** 서버 PC의 GPU 전원 설정을 '최대 성능'으로 두거나, 실제 서비스는 상시 가동 서버에서 운영")

    # ── 확신도 분포 + 많이 찍힌 캐릭터 ──
    l, r = st.columns([3, 2])
    with l:
        st.subheader("확신도 분포")
        bins = dict(start=0, end=1.0001, size=0.025)
        fig = go.Figure()
        fig.add_histogram(x=ok.loc[ok["confidence"] < CONF_THRESHOLD, "confidence"], xbins=bins,
                          marker_color=LILAC, name=f"{CONF_THRESHOLD} 미만 (후보 보여줌)")
        fig.add_histogram(x=ok.loc[ok["confidence"] >= CONF_THRESHOLD, "confidence"], xbins=bins,
                          marker_color=PINK, name=f"{CONF_THRESHOLD} 이상 (바로 결과)")
        fig.add_vline(x=CONF_THRESHOLD, line=dict(color=INK, width=1.5, dash="dot"),
                      annotation_text=f"기준 {CONF_THRESHOLD}", annotation_position="top left")
        fig.update_layout(barmode="stack", xaxis=dict(range=[0, 1]))
        chart(style(fig))
    with r:
        st.subheader("많이 찍힌 캐릭터 Top 10")
        top = ok["pred_name"].value_counts().head(10).iloc[::-1]
        fig = go.Figure(go.Bar(x=top.values, y=top.index, orientation="h", marker_color=PINK,
                               text=top.values, textposition="outside"))
        fig.update_layout(showlegend=False)
        chart(style(fig))

    # ── 검토가 필요했던 요청 + 사용자가 고친 오답 ──
    l, r = st.columns([3, 2])
    fb_last = fb.sort_values("id").drop_duplicates("log_id", keep="last").set_index("log_id")
    with l:
        st.subheader("검토가 필요했던 요청 (최근 20건)")
        rev = ok[ok["needs_review"] == 1].sort_values("created_at", ascending=False).head(20)
        if rev.empty:
            st.caption("검토가 필요했던 요청이 없어요.")
        else:
            def fb_text(i):
                if i not in fb_last.index:
                    return "—"
                f = fb_last.loc[i]
                return "✅ 맞아요" if f["is_correct"] else f"❌ → {f['correct_name'] or '?'}"

            table = pd.DataFrame({
                "시각": rev["created_at"].dt.strftime("%m-%d %H:%M:%S"),
                "사용자": rev["user_id"],
                "DL 판별": rev["pred_name"],
                "확신도": rev["confidence"],
                "ML 의견": rev["ml_check"],
                "일치": rev["agree"].map({1: "✅", 0: "❌"}),
                "후보 3개": rev["top3"].map(lambda s: " · ".join(c["name"] for c in json.loads(s)) if s else ""),
                "사용자 피드백": rev["id"].map(fb_text),
            })
            st.dataframe(table, hide_index=True, height=420, column_config={
                "확신도": st.column_config.ProgressColumn(min_value=0, max_value=1, format="%.2f")})
    with r:
        st.subheader("사용자가 고친 오답 · 재학습 후보")
        wrong = fb[fb["is_correct"] == 0].merge(logs[["id", "pred_name"]], left_on="log_id", right_on="id")
        if wrong.empty:
            st.caption("아직 사용자가 고친 오답이 없어요.")
        else:
            pairs = (wrong.groupby(["pred_name", "correct_name"]).size().rename("건수").reset_index()
                     .sort_values("건수", ascending=False)
                     .rename(columns={"pred_name": "모델 답", "correct_name": "실제 정답"}))
            st.dataframe(pairs, hide_index=True, height=420)
        st.caption("이 사진들을 모아 재학습하면 자주 헷갈리는 캐릭터를 집중 보강할 수 있어요.")

    st.caption(f"마지막 갱신 {now:%H:%M:%S} · 모델 {ok['model_version'].iloc[-1] if len(ok) else '-'} · "
               f"사진은 저장하지 않고 결과·시간·크기만 기록합니다.")


body()
