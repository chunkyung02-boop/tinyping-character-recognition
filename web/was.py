"""티니핑고 WAS — 앱 화면(front_sv.html)을 내보내고, 추론 서버와 이어 주는 중간 서버 + 로그를 모으는 곳

브라우저(폰) ──같은 주소──▶ WAS :8765 ──▶ 추론 서버 :8010 (판별만 — DB·기록 없음)
                              ├──▶ Supabase public 폴더 : 캐릭터 정보 (읽어서 정제 후 결과에 붙임 · characters.py)
                              ├──▶ Supabase logs   폴더 : 서버 로그 DB (모든 API 요청 1건 = 1줄, 추론 결과 합쳐 정제)
                              ├──▶ Supabase users  폴더 : 사용자 DB (게스트 UUID별 방문·판별·피드백·컬렉션·오답 노트·사진 정보)
                              ├──▶ Supabase Storage    : 사용자가 올린 사진 (user-images, 비공개 · images.py)
                              └──▶ 더티니핑 샵 → public.shop_products : 추천 상품 (1시간마다 최신화 · shop.py)
대시보드 ──/api/ops/…──▶ WAS ──▶ 로그 DB   (대시보드는 DB에 직접 접속하지 않음)

- 사용자 = 브라우저가 만든 UUID (로그인 없는 게스트도 기록). 화면이 X-User-Id 헤더로 보냄, 없으면 쿠키
- 로그는 아래 access_log 가 모든 /api·/predict 요청마다 남김 (사진 썸네일·상태 확인처럼 잦은 요청은 제외)
- Supabase 키(web/.env)가 없으면: 로그·사용자 기록은 저장 안 됨, 캐릭터는 이름만 (앱은 동작)
실행: python -m uvicorn was:app --app-dir web --port 8765   (도커에선 docker compose 가 자동 실행)
"""
import os
import re
import tempfile
import threading
import time
import uuid
from pathlib import Path

import requests
from fastapi import FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse

import images
import retrain_data
import review
import shop
import supa
from characters import Characters
from logs import device_of, inference_fields, request_row
from userstore import Store

HERE = Path(__file__).resolve().parent
INFER = os.getenv("INFER_URL", "http://localhost:8010").rstrip("/")
THUMBS = Path(os.getenv("THUMB_DIR", HERE.parent / "dashboard" / "assets" / "thumbs"))  # DB 사진이 없을 때 쓰는 예비 썸네일
TOP_K = 10                      # "틀려요" 화면이 4개씩 넘겨 보므로 넉넉히
STATIC = {"home-bg.webp", "icon-camera.png", "icon-scan.png"}
MAX_BYTES = 15 * 1024 * 1024
UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I)
NO_LOG = ("/api/thumb/", "/api/health", "/api/ops/")   # 너무 잦아서 로그에서 뺌 (대시보드 3초 조회 포함)
OPS_TOKEN = os.getenv("OPS_TOKEN", "")                 # 대시보드만 로그를 읽도록 (도커가 두 서버에 같은 값을 넣어 줌)
TRAINER_URL = os.getenv("TRAINER_URL", "http://localhost:8020").rstrip("/")
TRAINER_TOKEN = os.getenv("TRAINER_TOKEN", "")         # 재학습 서버(trainer)만 재료를 받고 기록을 남기도록

app = FastAPI(title="티니핑고 WAS", version="1.4.0")
store = Store(INFER)
chars = Characters(INFER)
shop_sync = shop.Syncer(chars.dex_names)            # 상품 태그 = DB 캐릭터 이름 (도감 전 시즌)
if supa.enabled and shop.SYNC_MIN > 0:
    shop_sync.start()


# ── 사용자 번호 · 로그 ──
def user_id(request: Request) -> tuple[str, bool]:
    """화면이 보낸 UUID(헤더) → 없으면 쿠키 → 둘 다 없으면 새로 만듦 (요청 하나 안에서는 같은 값)"""
    if getattr(request.state, "uid", None):
        return request.state.uid, request.state.uid_new
    uid, new = None, False
    for v in (request.headers.get("x-user-id"), request.cookies.get("tng_uid")):
        if v and UUID_RE.match(v):
            uid = v.lower()
            break
    if not uid:
        uid, new = str(uuid.uuid4()), True
    request.state.uid, request.state.uid_new = uid, new
    return uid, new


@app.middleware("http")
async def access_log(request: Request, call_next):
    """모든 API 요청 → 서버 로그 DB(logs.requests) 1줄. 판별이면 핸들러가 request.state.log 에 추론 결과를 담아 둠"""
    path = request.url.path
    if not (path == "/predict" or path.startswith("/api/")) or path.startswith(NO_LOG):
        return await call_next(request)
    t0 = time.perf_counter()
    request.state.req_id, request.state.log = str(uuid.uuid4()), {}
    uid, _ = user_id(request)
    error = None
    try:
        resp = await call_next(request)
    except Exception as e:  # 예상 못 한 오류도 로그로 남기고 화면엔 짧게
        error, resp = f"{type(e).__name__}: {e}", JSONResponse({"error": "서버 오류"}, 500)
    extra = dict(request.state.log)
    row = request_row(req_id=request.state.req_id, user_id=uid, method=request.method,
                      path=re.sub(r"/\d+(?=/|$)", "/{id}", path),          # /api/wrong-notes/12/resolve → {id}
                      status_code=resp.status_code, was_ms=(time.perf_counter() - t0) * 1000,
                      device=device_of(request.headers.get("user-agent")), error=error or extra.pop("error", None))
    supa.send("logs", "requests", {**row, **extra})
    return resp


def reply(body, status: int, request: Request, error: str | None = None) -> JSONResponse:
    """화면에 응답 + (처음 온 사람이면) 쿠키로 번호 알려주기 + 로그에 남길 오류"""
    uid, new = user_id(request)
    if error:
        request.state.log["error"] = error
    resp = JSONResponse(body, status)
    if new:
        resp.set_cookie("tng_uid", uid, max_age=60 * 60 * 24 * 365, samesite="lax")
    return resp


# ── 화면 · 캐릭터 ──
@app.get("/")
def index():
    return FileResponse(HERE / "front_sv.html", headers={"Cache-Control": "no-cache"})


@app.get("/api/characters")
def api_characters():
    rows = chars.all()
    if not rows:
        raise HTTPException(503, "추론 서버에 연결할 수 없어요")
    return [{**r, "imageCount": 0} for r in rows]   # imageCount: 예전 화면 형식 맞춤


@app.get("/api/dex")
def api_dex():
    """도감 = DB 전체 캐릭터 (시즌 1~6) · label 이 있으면 스캔 가능(모델이 아는 68종)"""
    rows = chars.dex()
    if not rows:
        raise HTTPException(503, "캐릭터 DB 에 연결할 수 없어요")
    return rows


@app.get("/api/products")
def api_products(name: str, season: int | None = None):
    """추천 상품 (더티니핑 샵 · DB 에서 인기순) — 모델 이름(하츄핑(4기))이나 DB 이름 모두 받음
    그 티니핑 상품이 없으면 같은 시즌 티니핑 상품 (fallback)"""
    dex = chars.dex()
    me = next((d for d in dex if d["label"] == name), None)         or next((d for d in dex if d["name"] == name and season in (None, d.get("season"))), None)
    if not me:
        raise HTTPException(400, "도감에 있는 티니핑 이름이 아니에요")
    if not supa.enabled:
        return {"name": me["name"], "items": [], "fallback": False, "error": "상품 DB 연결 전"}
    same = sorted({d["name"] for d in dex if d.get("season") == me.get("season") and d["name"] != me["name"]})
    try:
        return {**shop.recommend_cached(me["name"], same), "season": me.get("season")}
    except requests.RequestException as e:
        return {"name": me["name"], "items": [], "fallback": False, "error": f"상품 DB 읽기 실패: {str(e)[:120]}"}


@app.get("/api/thumb/{name}")
def api_thumb(name: str):
    """캐릭터 얼굴 사진: DB(Supabase 버킷) 대표 사진 → 없으면 학습 사진 썸네일"""
    url = (chars.by_label(name) or {}).get("image_url")
    if url:
        return RedirectResponse(url, headers={"Cache-Control": "max-age=3600"})
    local = THUMBS / f"{name}.webp"
    if local.is_file():
        return FileResponse(local, headers={"Cache-Control": "max-age=3600"})
    raise HTTPException(404)


# ── 판별 · 피드백 ──
@app.post("/predict")
async def predict(request: Request):
    """화면이 보낸 사진(본문 그대로) → 추론 서버 → 화면 형식으로 바꿔서 돌려줌 (로그는 access_log 가 합쳐서 보냄)"""
    data = await request.body()
    uid, _ = user_id(request)
    if not 0 < len(data) <= MAX_BYTES:
        return reply({"error": "이미지가 없거나 너무 커요 (최대 15MB)"}, 400, request, "too_large" if data else "empty")
    try:
        r = requests.post(f"{INFER}/predict", files={"file": ("photo.jpg", data, request.headers.get("content-type") or "image/jpeg")},
                          data={"user_id": uid, "source": "app", "top_k": TOP_K}, timeout=30)
    except requests.RequestException as e:
        return reply({"error": "추론 서버가 꺼져 있어요"}, 503, request, f"inference_down: {type(e).__name__}")
    body = r.json()
    if r.status_code != 200:
        return reply({"error": body.get("detail", "판별 실패")}, r.status_code, request, f"inference_{r.status_code}: {body.get('detail')}")
    req_id = request.state.req_id
    request.state.log.update(inference_fields(body))                 # 추론 서버 결과 → 로그에 합치기
    for c in body["top_k"] + body.get("similar_top3", []):           # 캐릭터 정보는 WAS가 붙임
        row = chars.by_label(c["name"]) or {}
        c["db_id"], c["image_url"] = row.get("id"), row.get("image_url")
    store.touch(uid, device_of(request.headers.get("user-agent")))
    store.scan(uid, req_id, body)
    images.save(uid, req_id, data, body)                             # 사진 → Storage + users.images (뒤에서)
    return reply({
        "top": [{"name": c["name"], "prob": c["confidence"], "image_url": c.get("image_url")} for c in body["top_k"]],
        "known": not body["needs_review"],
        "threshold": 0.6,
        "req_id": req_id,                  # 기록 번호 (logs.requests · users.scans · users.feedback 공통)
        "character": chars.by_label(body["name"]),
        "similar": body.get("similar_top3", []),
        "elapsed_ms": body.get("elapsed_ms"),
    }, 200, request)


@app.post("/api/feedback")
async def feedback(request: Request):
    """화면의 "맞아요 / 틀려요" → users.feedback (같은 판별에 다시 보내면 마지막 답으로 덮어씀)"""
    b = await request.json()
    uid, _ = user_id(request)
    if not (b.get("req_id") and UUID_RE.match(str(b["req_id"]))):
        return reply({"error": "req_id 가 없어요"}, 400, request, "no_req_id")
    ok = bool(b.get("is_correct"))
    store.feedback(uid, b["req_id"], ok, None if ok else ((b.get("correct_name") or "").strip()[:40] or None))
    return reply({"ok": True}, 200, request)


# ── 사용자 DB (컬렉션 · 오답 노트) ──
def _user(request: Request, fn, *args) -> JSONResponse:
    uid, _ = user_id(request)
    try:
        body, status = fn(uid, *args)
        return reply(body, status, request)
    except requests.RequestException as e:
        return reply({"error": f"저장소 연결 실패 ({store.backend})"}, 503, request, f"{store.backend}: {str(e)[:150]}")


@app.get("/api/me")
def me(request: Request):
    """앱 첫 화면: 내 컬렉션 + 오답 노트 (방문 기록도 여기서)"""
    uid, _ = user_id(request)
    store.touch(uid, device_of(request.headers.get("user-agent")))
    return _user(request, store.get_all)


@app.post("/api/collection")
async def collect(request: Request):
    name = str((await request.json()).get("name") or "")
    known = {c["name"] for c in chars.all()} or {name}
    if name not in known:
        return reply({"error": "모델이 아는 캐릭터 이름이 아니에요"}, 400, request, "unknown_name")
    return _user(request, store.collect, name)


@app.post("/api/wrong-notes")
async def add_note(request: Request):
    b = await request.json()
    if b.get("thumb") and (not str(b["thumb"]).startswith("data:image/") or len(b["thumb"]) > 150_000):
        return reply({"error": "사진은 150KB 이하 data:image/… 만 받아요"}, 400, request, "bad_thumb")
    return _user(request, store.add_note, b)


@app.post("/api/wrong-notes/{note_id}/resolve")
async def resolve_note(note_id: int, request: Request):
    answer = str((await request.json()).get("answer") or "")[:40]
    return _user(request, store.resolve, note_id, answer)


@app.post("/api/import")
async def import_local(request: Request):
    return _user(request, store.import_local, await request.json())


@app.get("/api/health")
def health():
    try:
        infer = requests.get(f"{INFER}/health", timeout=3).json().get("status")
    except requests.RequestException:
        infer = "down"
    return {"was": "ok", "inference": infer, "db": supa.enabled}


# ── 대시보드용 (로그 DB 조회) — OPS_TOKEN 이 맞는 요청만 ──
def _ops_check(request: Request) -> None:
    if not OPS_TOKEN or request.headers.get("x-ops-token") != OPS_TOKEN:
        raise HTTPException(403, "대시보드 전용")


_ops_cache: dict = {"at": 0.0, "data": None}


def _all_rows(schema: str, table: str, params: dict) -> list:
    """Supabase 는 한 번에 1000줄까지 → 나눠서 모두 가져오기"""
    out, step = [], 1000
    while True:
        rows = supa.select(schema, table, {**params, "limit": step, "offset": len(out)})
        out += rows
        if len(rows) < step:
            return out


@app.get("/api/ops/logs")
def ops_logs(request: Request):
    """판별 로그 + 피드백 (대시보드가 3초마다 부름 → 5초 보관)"""
    _ops_check(request)
    if not supa.enabled:
        return {"logs": [], "feedback": [], "error": "로그 DB 연결 전 (web/.env 의 Supabase 키)"}
    if _ops_cache["data"] is None or time.time() - _ops_cache["at"] > 5:
        try:
            logs = _all_rows("logs", "requests", {"path": "eq./predict", "order": "created_at.asc",
                                                  "select": "req_id,created_at,user_id,source,status_code,ok,error,was_ms,model_version,"
                                                            "pred_name,confidence,needs_review,ml_agree,ml_name,top3,similar_top3,dl_ms,ml_ms,infer_ms"})
            fb = _all_rows("users", "feedback", {"order": "created_at.asc", "select": "req_id,created_at,is_correct,correct_name"})
            _ops_cache.update(at=time.time(), data={"logs": logs, "feedback": fb})
        except requests.RequestException as e:
            return {"logs": [], "feedback": [], "error": f"로그 DB 읽기 실패: {str(e)[:150]}"}
    return _ops_cache["data"]


@app.get("/api/ops/health")
def ops_health(request: Request):
    """서버 전체 상태: 추론 서버(모델) · WAS(로그 보내기) · DB · 캐릭터 정보"""
    _ops_check(request)
    t0 = time.perf_counter()
    try:
        infer = {"up": True, **requests.get(f"{INFER}/health", timeout=1.5).json(),
                 "ping_ms": round((time.perf_counter() - t0) * 1000, 1)}
    except requests.RequestException:
        infer = {"up": False}
    return {**infer, "was": {"supabase": supa.info(), "images": images.info(), "user_store": store.backend},
            "characters": chars.info(), "shop": shop_sync.status}


@app.get("/api/ops/shop")
def ops_shop(request: Request):
    _ops_check(request)
    return shop_sync.status


@app.post("/api/ops/shop/sync")
def ops_shop_sync(request: Request):
    """샵 지금 확인 (뒤에서 · 1~3분)"""
    _ops_check(request)
    if shop_sync.status.get("running"):
        return JSONResponse({"ok": False, "reason": "이미 확인 중이에요"}, 409)
    threading.Thread(target=shop_sync.run_once, daemon=True).start()
    return {"ok": True, "message": "샵 확인을 시작했어요"}


# ── 재학습 ── trainer 는 재료(필터 + 임시 링크)를 받고 회차 기록을 남김, 대시보드는 기록을 보고 버튼을 누름
def _trainer_check(request: Request) -> None:
    if not TRAINER_TOKEN or request.headers.get("x-trainer-token") != TRAINER_TOKEN:
        raise HTTPException(403, "재학습 서버 전용")


@app.get("/api/ops/training-data")
def training_data(request: Request, since: str | None = None, daily_cap: int = 20, test_ratio: float = 0.2,
                  sign: bool = True, link_hours: int = 6):
    """필터 통과 사진 목록 + 임시 링크 + 개수 · 빠진 이유 · 새 이름 후보 (sign=false 면 개수만)"""
    _trainer_check(request)
    if not supa.enabled:
        raise HTTPException(503, "사용자 DB 연결 전 (web/.env 의 Supabase 키)")
    try:
        classes = requests.get(f"{INFER}/classes", timeout=5).json()
        names = [classes[k] for k in sorted(classes, key=int)]
        return retrain_data.training_data(names, since, daily_cap, test_ratio, max(1, min(link_hours, 24)) * 3600, sign)
    except requests.RequestException as e:
        raise HTTPException(502, f"재료 준비 실패: {str(e)[:150]}")


@app.post("/api/ops/retrain-runs")
async def retrain_run_log(request: Request):
    """trainer 의 회차 기록 → logs.retrain_runs (같은 run_id 는 덮어씀)"""
    _trainer_check(request)
    row = await request.json()
    if not row.get("run_id"):
        raise HTTPException(400, "run_id 가 없어요")
    supa.send("logs", "retrain_runs", row, upsert_on="run_id")
    return {"ok": True, "saved": supa.enabled}


def _to_trainer(method: str, path: str, json: dict | None = None, timeout: int = 15, **kw) -> dict:
    try:
        r = requests.request(method, f"{TRAINER_URL}{path}", json=json, timeout=timeout,
                             headers={"X-Trainer-Token": TRAINER_TOKEN, **kw.pop("headers", {})}, **kw)
        return {"status": r.status_code, **r.json()}
    except (requests.RequestException, ValueError) as e:
        return {"status": 503, "up": False, "error": f"재학습 서버 연결 실패: {type(e).__name__}"}


@app.get("/api/ops/retrain")
def retrain_view(request: Request):
    """대시보드 '재학습': 최근 회차 30개 + trainer 상태"""
    _ops_check(request)
    runs, error = [], None
    if supa.enabled:
        try:
            runs = supa.select("logs", "retrain_runs", {"order": "created_at.desc", "limit": 30})
        except requests.RequestException as e:
            error = f"기록 읽기 실패: {str(e)[:150]}"
    else:
        error = "로그 DB 연결 전 (web/.env 의 Supabase 키)"
    return {"runs": runs, "trainer": _to_trainer("GET", "/status"), "error": error}


@app.post("/api/ops/retrain/{action}")
def retrain_action(action: str, request: Request):
    """대시보드 버튼 → trainer ([지금 재학습] · [이전 모델로 되돌리기])"""
    _ops_check(request)
    if action not in ("run", "rollback"):
        raise HTTPException(404)
    r = _to_trainer("POST", f"/{action}")
    return JSONResponse(r, r.get("status", 200) if r.get("status", 200) < 500 else 502)


# ── 관리자가 직접 올리는 모델 (기본은 자동 재학습) ── 대시보드 → WAS → trainer
@app.post("/api/ops/model/upload")
async def model_upload(request: Request):
    """모델 zip (본문 그대로) → trainer 가 새 버전 등록 + 시험 판별"""
    _ops_check(request)
    tmp = Path(tempfile.gettempdir()) / f"upload_{uuid.uuid4().hex}.zip"
    size = 0
    try:
        with tmp.open("wb") as f:
            async for chunk in request.stream():
                size += len(chunk)
                if size > 2 * 1024 ** 3:
                    return JSONResponse({"ok": False, "reason": "2GB 넘는 파일은 받지 않아요"}, 413)
                f.write(chunk)

        def send():
            with tmp.open("rb") as f:
                return _to_trainer("POST", "/upload", data=f, timeout=900,
                                   headers={"X-Filename": request.headers.get("x-filename", "model.zip")})
        r = await run_in_threadpool(send)
    finally:
        tmp.unlink(missing_ok=True)
    return JSONResponse(r, r.get("status", 200) if r.get("status", 200) < 500 else 502)


@app.post("/api/ops/model/activate")
async def model_activate(request: Request):
    """관리자 [교체] → trainer"""
    _ops_check(request)
    version = str((await request.json()).get("version") or "")
    r = await run_in_threadpool(_to_trainer, "POST", "/activate", {"version": version}, 120)
    return JSONResponse(r, r.get("status", 200) if r.get("status", 200) < 500 else 502)


# ── 관리자 검토 ('검토 필요' 판별을 사진으로 보고 정답 고르기) ──
@app.get("/api/ops/review")
def review_list(request: Request, limit: int = 30):
    _ops_check(request)
    if not supa.enabled:
        return {"items": [], "counts": {}, "classes": [], "error": "사용자 DB 연결 전"}
    try:
        out = review.queue(max(1, min(limit, 60)))
    except requests.RequestException as e:
        why = "관리자 검토 표가 아직 없어요 — docs/supabase/04_admin_review.sql 을 실행해 주세요" \
            if "admin_reviews" in str(e) else f"검토 목록 읽기 실패: {str(e)[:150]}"
        return {"items": [], "counts": {}, "classes": [], "error": why}
    out["classes"] = [c["name"] for c in chars.all()]
    out["others"] = [n for n in chars.others() if n not in out["classes"]]   # 학습 안 한 캐릭터 (DB 에만 있음)
    return out


@app.post("/api/ops/review")
async def review_save(request: Request):
    _ops_check(request)
    b = await request.json()
    if not UUID_RE.match(str(b.get("req_id") or "")):
        raise HTTPException(400, "req_id 가 없어요")
    try:
        review.save(b["req_id"], b.get("verdict", ""), b.get("label"), [c["name"] for c in chars.all()])
    except ValueError as e:
        raise HTTPException(400, str(e))
    except requests.RequestException as e:
        raise HTTPException(502, f"저장 실패: {str(e)[:150]}")
    return {"ok": True}


@app.get("/{name}")
def static(name: str):
    if name not in STATIC:
        raise HTTPException(404)
    return FileResponse(HERE / name, headers={"Cache-Control": "max-age=86400"})
