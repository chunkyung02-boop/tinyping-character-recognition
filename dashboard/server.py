"""티니핑 스캐너 운영 대시보드 — 집계 API + 화면 서버

실행:  도커실행.bat (또는 라이브러리 '서버 전체 켜기') → http://localhost:8501
구조:  브라우저(static/) ──3초마다──▶ /api/metrics ──▶ WAS /api/ops/logs   (WAS가 로그 DB = Supabase logs 폴더를 조회)
                              └──▶ /api/health  ──▶ WAS /api/ops/health (추론 서버 · WAS · DB 상태)
대시보드는 DB에 직접 접속하지 않음 — 데이터는 WAS를 통해서만 (서버마다 맡은 일만)
추론 서버와 분리된 프로세스 → 추론 서버가 죽어도 대시보드는 "장애"를 보여줄 수 있음
"""
from __future__ import annotations

import io
import json
import math
import os
import tempfile
import time
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path

import numpy as np
import pandas as pd
import plotly
import requests
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from PIL import Image, ImageOps

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
WAS = os.getenv("WAS_URL", "http://127.0.0.1:8765").rstrip("/")
OPS = {"X-Ops-Token": os.getenv("OPS_TOKEN", "")}   # WAS가 대시보드만 로그를 주도록 확인하는 값
KST = timezone(timedelta(hours=9))                   # DB 시각(UTC) → 한국 시각으로 표시
META = ROOT / "ml" / "data" / "meta.csv"
EMB = ROOT / "ml" / "data" / "emb_ft.npy"
CONF_THRESHOLD = 0.6
SLO = {"p95_ms": 200, "success": 99.0}   # 서비스 목표(SLO) — 필요하면 숫자만 바꾸면 됨
PLOTLY_JS = Path(plotly.__file__).parent / "package_data" / "plotly.min.js"

app = FastAPI(title="Tiniping Ops Dashboard", docs_url=None, redoc_url=None)
app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")


@app.get("/")
def index():
    return FileResponse(HERE / "static" / "index.html", headers={"Cache-Control": "no-cache"})


@app.get("/live")
def live_page():
    """발표 라이브 시연용 — 앱에서 방금 찍은 요청이 2초마다 쌓이는 작은 화면"""
    return FileResponse(HERE / "static" / "live.html", headers={"Cache-Control": "no-cache"})


@app.get("/retrain")
@app.get("/model")
def retrain_page():
    """모델 · 재학습 페이지 (사이드바 '모델 · 재학습') — 서비스 중 모델 성적 · 판별 품질 · 재학습 · 관리자 검토"""
    return FileResponse(HERE / "static" / "retrain.html", headers={"Cache-Control": "no-cache"})


@app.get("/vendor/plotly.min.js")
def plotly_js():
    return FileResponse(PLOTLY_JS, media_type="text/javascript", headers={"Cache-Control": "max-age=86400"})


# ───────────────────────── 캐릭터 정보 · 썸네일 ─────────────────────────
ASSETS = HERE / "assets"   # 도커용 준비물(make_assets.py): 썸네일 68장 + 시즌 표 → 사진 폴더 없이도 동작


@lru_cache
def catalog() -> tuple[pd.DataFrame | None, dict[str, str]]:
    extra = json.loads((ASSETS / "seasons.json").read_text(encoding="utf-8")) if (ASSETS / "seasons.json").exists() else {}
    if not META.exists():                 # 도커: 사진 목록 없이 시즌 표만
        return None, extra
    meta = pd.read_csv(META)
    return meta, {**meta.groupby("char")["season"].first().to_dict(), **extra}


@lru_cache
def embeddings() -> np.ndarray:
    return np.load(EMB)


@lru_cache(maxsize=128)
def thumbnail(name: str) -> bytes:
    """캐릭터 대표 이미지: 애니 사진 중 그 캐릭터 평균 특징에 가장 가까운 1장"""
    meta, _ = catalog()
    rows = meta.index[meta["char"] == name]
    if len(rows) == 0:
        raise KeyError(name)
    emb = embeddings()
    anime = rows[meta.loc[rows, "domain"] == "애니"]
    pool = anime if len(anime) else rows
    cen = emb[rows].mean(0)
    near = pool[np.argsort(-(emb[pool] @ (cen / np.linalg.norm(cen))))[:8]]   # 대표성 높은 8장 중

    def crop(i):
        img = Image.open(meta.at[i, "path"])
        if img.mode in ("P", "LA", "RGBA"):
            img = img.convert("RGBA")
            bg = Image.new("RGB", img.size, (255, 255, 255))
            bg.paste(img, mask=img.split()[-1])
            img = bg
        return ImageOps.fit(img.convert("RGB"), (160, 160), Image.LANCZOS, centering=(0.5, 0.35))

    crops = [crop(i) for i in near]
    white = [float((np.asarray(c.convert("L")) > 235).mean()) for c in crops]
    img = crops[int(np.argmin(white))]                                     # 흰 배경이 가장 적은 1장
    buf = io.BytesIO()
    img.save(buf, "WEBP", quality=86)
    return buf.getvalue()


@app.get("/api/thumb/{name}")
def thumb(name: str):
    pre = ASSETS / "thumbs" / f"{name}.webp"
    if pre.exists():                      # 미리 만든 썸네일 우선
        return FileResponse(pre, media_type="image/webp", headers={"Cache-Control": "max-age=86400"})
    try:
        data = thumbnail(name)
    except KeyError:
        raise HTTPException(404, "unknown character")
    return Response(data, media_type="image/webp", headers={"Cache-Control": "max-age=86400"})


# ───────────────────────── 서버 상태 ─────────────────────────
@app.get("/api/health")
def health():
    """WAS에 서버 전체 상태를 물어봄 (추론 서버 up · 모델 · ping 은 WAS가 직접 확인한 값)"""
    try:
        return requests.get(f"{WAS}/api/ops/health", headers=OPS, timeout=3).json()
    except requests.RequestException:
        return {"up": False, "was_down": True}


# ───────────────────────── 자동 재학습 (WAS → trainer) ─────────────────────────
@app.get("/api/retrain")
def retrain():
    """재학습 상태 + 최근 회차 (WAS 가 trainer 상태와 logs.retrain_runs 를 모아 줌)"""
    try:
        return requests.get(f"{WAS}/api/ops/retrain", headers=OPS, timeout=20).json()
    except (requests.RequestException, ValueError):
        return {"runs": [], "trainer": {"up": False}, "error": "WAS 응답 없음"}


@app.post("/api/retrain/{action}")
def retrain_action(action: str):
    """[지금 재학습] · [이전 모델로 되돌리기] 버튼"""
    if action not in ("run", "rollback"):
        raise HTTPException(404)
    try:
        r = requests.post(f"{WAS}/api/ops/retrain/{action}", headers=OPS, timeout=30)
        return JSONResponse(r.json(), r.status_code)
    except (requests.RequestException, ValueError):
        return JSONResponse({"ok": False, "reason": "WAS 응답 없음"}, 502)


def _relay(method: str, path: str, timeout: int = 30, **kw) -> JSONResponse:
    try:
        r = requests.request(method, f"{WAS}{path}", timeout=timeout, headers={**OPS, **kw.pop("headers", {})}, **kw)
        return JSONResponse(r.json(), r.status_code)
    except (requests.RequestException, ValueError):
        return JSONResponse({"ok": False, "reason": "WAS 응답 없음"}, 502)


@app.post("/api/model/upload")
async def model_upload(request: Request):
    """관리자가 올린 모델 zip → WAS → trainer (새 버전 등록 + 시험 판별)"""
    tmp = Path(tempfile.gettempdir()) / f"upload_{os.getpid()}_{time.time_ns()}.zip"
    try:
        with tmp.open("wb") as f:
            async for chunk in request.stream():
                f.write(chunk)

        def send():
            with tmp.open("rb") as f:
                return _relay("POST", "/api/ops/model/upload", timeout=900, data=f,
                              headers={"X-Filename": request.headers.get("x-filename", "model.zip")})
        return await run_in_threadpool(send)
    finally:
        tmp.unlink(missing_ok=True)


@app.post("/api/model/activate")
async def model_activate(request: Request):
    return _relay("POST", "/api/ops/model/activate", timeout=150, json=await request.json())


@app.get("/api/review")
def review_list():
    return _relay("GET", "/api/ops/review", timeout=60)


@app.post("/api/review")
async def review_save(request: Request):
    return _relay("POST", "/api/ops/review", json=await request.json())


# ───────────────────────── 지표 계산 ─────────────────────────
def clean(v):
    """JSON 으로 보낼 수 있게 NaN/numpy 값 정리"""
    if isinstance(v, dict):
        return {k: clean(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [clean(x) for x in v]
    if isinstance(v, (np.integer,)):
        return int(v)
    if isinstance(v, (np.floating, float)):
        return None if math.isnan(v) or math.isinf(v) else round(float(v), 3)
    return v


def _kst(col: pd.Series) -> pd.Series:
    return pd.to_datetime(col, format="ISO8601", utc=True).dt.tz_convert(KST).dt.tz_localize(None)


def load() -> tuple[pd.DataFrame, pd.DataFrame]:
    """WAS가 로그 DB에서 꺼내 준 판별 로그 + 피드백 → 예전 지표 코드가 쓰던 칸 이름으로 맞춤"""
    try:
        d = requests.get(f"{WAS}/api/ops/logs", headers=OPS, timeout=10).json()
    except (requests.RequestException, ValueError):
        return pd.DataFrame(), pd.DataFrame()
    logs, fb = pd.DataFrame(d.get("logs") or []), pd.DataFrame(d.get("feedback") or [])
    if logs.empty:
        return pd.DataFrame(), pd.DataFrame()
    logs["created_at"] = _kst(logs["created_at"])
    logs = logs.sort_values("created_at").reset_index(drop=True)
    logs["id"] = np.arange(1, len(logs) + 1)                           # 화면용 순번 (기록 번호 req_id 는 UUID)
    logs["status"] = np.where(logs["ok"], "ok", logs["error"].fillna("error").astype(str).str.split(":").str[0])
    logs = logs.rename(columns={"infer_ms": "total_ms", "ml_agree": "agree", "ml_name": "ml_check"})
    for c in ("needs_review", "agree"):
        logs[c] = logs[c].map({True: 1, False: 0})
    if fb.empty:
        fb = pd.DataFrame(columns=["id", "log_id", "created_at", "is_correct", "correct_name"])
    else:
        fb["created_at"] = _kst(fb["created_at"])
        fb["log_id"] = fb["req_id"].map(dict(zip(logs["req_id"], logs["id"])))
        fb = fb.dropna(subset=["log_id"]).sort_values("created_at").reset_index(drop=True)
        fb["log_id"], fb["id"] = fb["log_id"].astype(int), np.arange(1, len(fb) + 1)
        fb["is_correct"] = fb["is_correct"].astype(int)
    return logs, fb


def kpis(logs: pd.DataFrame, fb: pd.DataFrame) -> dict | None:
    if logs.empty:
        return None
    ok = logs[logs["status"] == "ok"]
    lat = ok["total_ms"]
    err = (logs["status"] != "ok").mean()
    return {
        "requests": len(logs), "users": logs["user_id"].nunique(),
        "lat_mean": lat.mean(), "lat_p50": lat.quantile(0.5), "lat_p95": lat.quantile(0.95),
        "review_rate": ok["needs_review"].mean() * 100, "reviews": ok["needs_review"].sum(),
        "agree_rate": ok["agree"].mean() * 100,
        "feedback": len(fb), "corrected": int((fb["is_correct"] == 0).sum()),
        "correction_rate": (fb["is_correct"] == 0).mean() * 100 if len(fb) else float("nan"),
        "errors": int((logs["status"] != "ok").sum()), "error_rate": err * 100, "success_rate": (1 - err) * 100,
    }


FREQS = [("1min", "1분"), ("5min", "5분"), ("15min", "15분"), ("1h", "1시간"), ("6h", "6시간"), ("1D", "1일")]


def buckets(start: datetime, end: datetime) -> tuple[str, str, pd.DatetimeIndex]:
    span = max(end - start, timedelta(minutes=10))
    freq, label = next(((f, lab) for f, lab in FREQS if span / pd.Timedelta(f) <= 60), FREQS[-1])
    return freq, label, pd.date_range(pd.Timestamp(start).floor(freq), pd.Timestamp(end).floor(freq), freq=freq)


@app.get("/api/metrics")
def metrics(range: str = Query("all", pattern="^(1h|today|7d|all)$"),
            source: str = Query("all", pattern="^(all|app|test)$")):
    logs, fb = load()
    now = datetime.now(KST).replace(tzinfo=None)
    out: dict = {"generated_at": now.isoformat(timespec="seconds"), "slo": SLO, "threshold": CONF_THRESHOLD}
    if logs.empty:
        return clean({**out, "kpi": None})

    if source == "app":
        logs = logs[logs["source"] == "app"]
    elif source == "test":
        logs = logs[logs["source"] == "test_replay"]
    out["has_test"] = bool((logs["source"] == "test_replay").any())

    # 기간 + 바로 앞 같은 길이 기간(증감 비교용)
    if range == "all":
        start, prev = (logs["created_at"].min() if len(logs) else now), None
        end = logs["created_at"].max() if len(logs) else now
    else:
        start = {"1h": now - timedelta(hours=1), "today": now.replace(hour=0, minute=0, second=0, microsecond=0),
                 "7d": now - timedelta(days=7)}[range]
        prev, end = (start - (now - start), start), now
    cur = logs[logs["created_at"] >= start] if range != "all" else logs
    out["kpi"] = kpis(cur, fb[fb["log_id"].isin(cur["id"])])
    if prev is not None:
        p = logs[(logs["created_at"] >= prev[0]) & (logs["created_at"] < prev[1])]
        out["prev"] = kpis(p, fb[fb["log_id"].isin(p["id"])])
    if cur.empty:
        return clean(out)

    ok = cur[cur["status"] == "ok"].sort_values("created_at")
    fbc = fb[fb["log_id"].isin(cur["id"])]
    _, season = catalog()

    # 시간 흐름
    freq, unit, idx = buckets(start, end)
    ts = cur.set_index("created_at")
    tso = ok.set_index("created_at")
    tsf = fbc.set_index("created_at")
    res = lambda s: s.resample(freq)
    series = {
        "requests": res(ts["id"]).size().reindex(idx, fill_value=0),
        "users": res(ts["user_id"]).nunique().reindex(idx, fill_value=0),
        "p50": res(tso["total_ms"]).quantile(0.5).reindex(idx),
        "p95": res(tso["total_ms"]).quantile(0.95).reindex(idx),
        "review": (res(tso["needs_review"]).mean() * 100).reindex(idx),
        "errors": res((ts["status"] != "ok").astype(int)).sum().reindex(idx, fill_value=0),
        "corrected": res((tsf["is_correct"] == 0).astype(int)).sum().reindex(idx, fill_value=0),
    }
    out["timeline"] = {"unit": unit, "t": [t.isoformat() for t in idx], **{k: v.tolist() for k, v in series.items()}}

    # 모델 품질 — 확신도 분포는 '실제로 후보를 보여 줬는지'로 나눔 (확신도가 높아도 DL·ML 의견이 다르면 후보 제시)
    recent = ok.tail(5000)
    out["confidence"] = {"direct": recent.loc[recent["needs_review"] == 0, "confidence"].tolist(),
                         "review": recent.loc[recent["needs_review"] == 1, "confidence"].tolist()}
    review = ok[ok["needs_review"] == 1]
    out["funnel"] = {"total": len(ok), "direct": int((ok["needs_review"] == 0).sum()), "review": len(review),
                     "feedback": int(fbc["log_id"].isin(review["id"]).sum()), "corrected": int((fbc["is_correct"] == 0).sum())}
    wrong = fbc[fbc["is_correct"] == 0].merge(cur[["id", "pred_name"]], left_on="log_id", right_on="id")
    out["pairs"] = (wrong.groupby(["pred_name", "correct_name"]).size().sort_values(ascending=False).head(8)
                    .reset_index().rename(columns={0: "n", "pred_name": "pred", "correct_name": "truth"}).to_dict("records"))

    # 트래픽 — 많이 수집된 캐릭터
    top = ok["pred_name"].value_counts().head(8)
    out["top"] = [{"name": n, "n": c, "season": season.get(n, "")} for n, c in top.items()]
    out["seasons"] = ok["pred_name"].map(season).fillna("기타").value_counts().sort_index().to_dict()

    # 오답이 많은 캐릭터 — 사용자가 '틀려요'로 고친 판별을 모델 답 기준으로 (그 캐릭터 판별 수 대비 비율 + 주로 무엇이었는지)
    scans = ok["pred_name"].value_counts()
    wt = []
    for name, g in wrong.groupby("pred_name"):
        truth = g["correct_name"].dropna()
        wt.append({"name": name, "n": len(g), "scans": int(scans.get(name, 0)), "season": season.get(name, ""),
                   "rate": len(g) / max(1, scans.get(name, 0)) * 100,
                   "truth": truth.value_counts().index[0] if len(truth) else ""})
    out["wrong_top"] = sorted(wt, key=lambda x: (-x["n"], -x["rate"]))[:8]

    # 오류 — 종류별 · 최근 (서버가 요청을 처리하지 못한 것)
    bad = cur[cur["status"] != "ok"]
    out["error_types"] = bad["status"].value_counts().to_dict()
    out["recent_errors"] = [{"t": r.created_at.isoformat(), "status": r.status, "user": r.user_id}
                            for r in bad.sort_values("created_at", ascending=False).head(5).itertuples()]

    # 이용자 — 처음 온 시각 기준 새 이용자
    first = logs.groupby("user_id")["created_at"].min()
    first = first[first >= start] if range != "all" else first
    new = pd.Series(1, index=pd.DatetimeIndex(first.values)).resample(freq).sum() if len(first) else pd.Series(dtype=int)
    out["timeline"]["new_users"] = new.reindex(idx, fill_value=0).tolist()
    out["kpi"]["new_users"] = len(first)

    # 실시간 로그
    last_fb = fbc.sort_values("id").drop_duplicates("log_id", keep="last").set_index("log_id")
    live = []
    for r in cur.sort_values("id", ascending=False).head(14).itertuples():
        f = last_fb.loc[r.id] if r.id in last_fb.index else None
        live.append({"id": r.id, "t": r.created_at.isoformat(), "user": r.user_id, "source": r.source, "status": r.status,
                     "name": r.pred_name, "season": season.get(r.pred_name, "") if r.pred_name else "",
                     "conf": r.confidence, "ms": r.total_ms, "review": r.needs_review, "agree": r.agree,
                     "ml": r.ml_check, "fb": None if f is None else ("ok" if f["is_correct"] else f["correct_name"] or "?")})
    out["live"] = live
    return clean(out)
