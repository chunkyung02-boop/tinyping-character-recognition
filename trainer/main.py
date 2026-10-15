"""재학습 서버(trainer) — 지휘만 함 (GPU 안 씀, 학습은 캐글)

  매일 03:00(한국 시간) 확인 → 새 사진 30장 이상이면 캐글 학습 → 채점 → 기준 통과하면 판별 서버 모델 교체
  노트북이 꺼져 있어서 못 한 날은 켜진 뒤 바로 확인
창구 (WAS 만 부름 · X-Trainer-Token): GET /status · POST /run · POST /rollback
실행: docker compose 가 자동 (포트는 도커 안에서만)
"""
import os
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

from urllib.parse import unquote

from fastapi import Body, FastAPI, Header, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse

from clients import InferClient, WasClient
from kaggle_client import Kaggle
from pipeline import KST, Pipeline, State, now_iso
from registry import Registry
from settings import Settings

TOKEN = os.getenv("TRAINER_TOKEN", "")
STATE_DIR = Path(os.getenv("STATE_DIR", "/app/state"))
MODEL_ROOT = Path(os.getenv("MODEL_ROOT", "/models"))

cfg = Settings.from_env()
state = State(STATE_DIR / "state.json")
reg = Registry(MODEL_ROOT, keep=cfg.keep_versions)
kaggle = Kaggle()
was = WasClient()
pipe = Pipeline(cfg, was, kaggle, reg, InferClient(), state, STATE_DIR / "work")
app = FastAPI(title="티니핑 재학습 서버", version="1.0.0")


def _auth(token: str) -> None:
    if not TOKEN or token != TOKEN:
        raise HTTPException(403, "WAS 전용")


def next_check(now: datetime) -> datetime:
    """오늘 확인했으면 내일 03:00, 아직이면 03:00 (이미 지났으면 지금 — 곧 확인)"""
    at = now.replace(hour=cfg.schedule_hour, minute=0, second=0, microsecond=0)
    if state.get("last_check_date") == now.date().isoformat():
        return at + timedelta(days=1)
    return max(at, now)


def due(now: datetime) -> bool:
    return now.hour >= cfg.schedule_hour and state.get("last_check_date") != now.date().isoformat()


def scheduler() -> None:
    time.sleep(20)                                   # 다른 서버가 먼저 켜지도록
    while True:
        now = datetime.now(KST)
        if due(now):
            state.set(last_check_date=now.date().isoformat())
            pipe.run("schedule")
        time.sleep(60)


_pending = {"at": 0.0, "data": None}


def pending() -> dict | None:
    """새 사진 n/30 — 5분마다 WAS 에 개수만 물어봄 (링크는 안 만듦)"""
    if time.time() - _pending["at"] > 300 and pipe.running is None:
        _pending["at"] = time.time()
        try:
            d = was.training_data(state.get("last_cutoff"), cfg.daily_cap, cfg.test_ratio, sign=False)
            _pending["data"] = {"new": d["counts"]["new"], "kept": d["counts"]["kept"], "dropped": d["dropped"],
                                "new_names": d["new_names"], "at": now_iso()}
        except Exception as e:
            _pending["data"] = {"error": str(e)[:150], "at": now_iso()}
    return _pending["data"]


@app.on_event("startup")
def start() -> None:
    threading.Thread(target=scheduler, daemon=True, name="retrain-scheduler").start()


@app.get("/status")
def status(x_trainer_token: str = Header("")):
    _auth(x_trainer_token)
    now = datetime.now(KST)
    streak = state.get("fail_streak", 0)
    return {
        "up": True, "kaggle_ready": kaggle.ready, "running": pipe.running,
        "kernel_url": f"https://www.kaggle.com/code/{kaggle.kernel}" if kaggle.ready else None,
        "serving": reg.current(), "previous": reg.previous(), "versions": reg.versions(),
        "versions_info": reg.versions_info(),
        "last_check_date": state.get("last_check_date"), "next_check": next_check(now).isoformat(),
        "last_cutoff": state.get("last_cutoff"), "last_run": state.get("last_run"), "pending": pending(),
        "publish": state.get("publish"),
        "fail_streak": streak, "warning": f"재학습이 {streak}번 연속 실패했어요" if streak >= 3 else None,
        "settings": cfg.as_dict(),
    }


def _background(fn, *args) -> None:
    threading.Thread(target=fn, args=args, daemon=True).start()


@app.post("/run")
def run(x_trainer_token: str = Header("")):
    """[지금 재학습] — 오래 걸리므로 뒤에서 돌리고 바로 대답"""
    _auth(x_trainer_token)
    if pipe.running:
        return JSONResponse({"ok": False, "reason": "이미 학습 중이에요", "running": pipe.running}, 409)
    if not kaggle.ready:
        return JSONResponse({"ok": False, "reason": "캐글 연결 전 (trainer/.env)"}, 400)
    _background(pipe.run, "manual")
    return {"ok": True, "message": "재학습을 시작했어요"}


@app.post("/rollback")
def rollback(x_trainer_token: str = Header("")):
    _auth(x_trainer_token)
    r = pipe.rollback()
    return JSONResponse(r, 200 if r.get("ok") else r.get("code", 400))


MAX_UPLOAD = 2 * 1024 ** 3


@app.post("/upload")
async def upload(request: Request, x_trainer_token: str = Header(""), x_filename: str = Header("model.zip")):
    """관리자가 올린 모델 zip (본문 그대로) → 새 버전 등록 + 시험 판별 (교체는 /activate)"""
    _auth(x_trainer_token)
    dest = STATE_DIR / "work" / "_incoming.zip"
    dest.parent.mkdir(parents=True, exist_ok=True)
    size = 0
    with dest.open("wb") as f:
        async for chunk in request.stream():
            size += len(chunk)
            if size > MAX_UPLOAD:
                raise HTTPException(413, "2GB 넘는 파일은 받지 않아요")
            f.write(chunk)
    r = await run_in_threadpool(pipe.register_upload, dest, unquote(x_filename))
    dest.unlink(missing_ok=True)
    return JSONResponse(r, 200 if r.get("ok") else r.get("code", 400))


@app.post("/activate")
def activate(version: str = Body(..., embed=True), x_trainer_token: str = Header("")):
    """관리자 [교체]: 올린 모델(또는 예전 버전)을 서비스에 적용"""
    _auth(x_trainer_token)
    r = pipe.activate(version)
    return JSONResponse(r, 200 if r.get("ok") else r.get("code", 400))
