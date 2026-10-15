"""WAS → Supabase 연결 (REST API 직접 호출, 라이브러리 추가 없음)

- web/.env 의 SUPABASE_URL · SUPABASE_SECRET_KEY 사용 (Secret 키는 이 서버 안에서만 씀 — 화면·브라우저로 절대 안 나감)
- 폴더(스키마) 2개: logs(서버 로그 DB) · users(사용자 DB) — Supabase Data API 에 두 폴더가 열려 있어야 함
- 키가 없으면 enabled=False → WAS 는 예전처럼 추론 서버 SQLite 에 저장 (켜지는 데 문제 없음)
- 기록은 줄 세워 뒤에서 보냄 → 사용자 응답이 느려지지 않음
  보내다 실패하면 data/outbox.jsonl 에 모아 두고 30초마다 다시 보냄 (인터넷이 잠깐 끊겨도 기록이 안 사라짐)
"""
import json
import os
import queue
import threading
import time
from pathlib import Path

import requests

URL = os.getenv("SUPABASE_URL", "").rstrip("/")
KEY = os.getenv("SUPABASE_SECRET_KEY", "")
OUTBOX = Path(os.getenv("OUTBOX", Path(__file__).resolve().parent / "data" / "outbox.jsonl"))
enabled = bool(URL and KEY)

_q: "queue.Queue[dict]" = queue.Queue()
_lock = threading.Lock()
status = {"sent": 0, "failed": 0, "last_error": None}


def _headers(schema: str, write: bool, extra: dict | None = None) -> dict:
    """schema = 폴더 이름. 읽기는 Accept-Profile, 쓰기는 Content-Profile 로 알려줌"""
    return {"apikey": KEY, "Authorization": f"Bearer {KEY}", "Content-Type": "application/json",
            ("Content-Profile" if write else "Accept-Profile"): schema, **(extra or {})}


def _check(r: requests.Response) -> requests.Response:
    if r.status_code >= 400:
        raise requests.HTTPError(f"{r.status_code} {r.text[:200]}", response=r)
    return r


def _post(job: dict, timeout: int = 10) -> None:
    params = {"on_conflict": job["upsert_on"]} if job.get("upsert_on") else None
    prefer = "resolution=merge-duplicates,return=minimal" if job.get("upsert_on") else "return=minimal"
    _check(requests.post(f"{URL}/rest/v1/{job['table']}", params=params, json=job["rows"],
                         headers=_headers(job["schema"], True, {"Prefer": prefer}), timeout=timeout))


def _worker() -> None:
    last_retry = 0.0
    while True:
        try:
            job = _q.get(timeout=5)
            try:
                _post(job)
                status["sent"] += 1
            except Exception as e:  # 실패 → 파일에 모아 두기
                status["failed"] += 1
                status["last_error"] = f"{type(e).__name__}: {str(e)[:200]}"
                with _lock, OUTBOX.open("a", encoding="utf-8") as f:
                    f.write(json.dumps(job, ensure_ascii=False) + "\n")
        except queue.Empty:
            pass
        if time.time() - last_retry > 30:
            last_retry = time.time()
            _retry_outbox()


def _retry_outbox() -> None:
    with _lock:
        if not OUTBOX.exists():
            return
        jobs = [json.loads(line) for line in OUTBOX.read_text(encoding="utf-8").splitlines() if line.strip()]
        OUTBOX.unlink()
    left = []
    for job in jobs:
        try:
            _post(job)
            status["sent"] += 1
        except Exception:
            left.append(job)
    if left:
        with _lock, OUTBOX.open("a", encoding="utf-8") as f:
            f.writelines(json.dumps(j, ensure_ascii=False) + "\n" for j in left)


def send(schema: str, table: str, rows: dict | list, upsert_on: str | None = None) -> None:
    """기록 보내기 (뒤에서, 기다리지 않음)"""
    if enabled:
        _q.put({"schema": schema, "table": table, "rows": rows if isinstance(rows, list) else [rows], "upsert_on": upsert_on})


def upsert(schema: str, table: str, rows: list, on: str, timeout: int = 30) -> None:
    """여러 줄을 바로(기다려서) 저장 — 같은 on 값이 있으면 덮어씀 (한 번에 보내는 줄은 칸 이름이 같아야 함)"""
    _post({"schema": schema, "table": table, "rows": rows, "upsert_on": on}, timeout)


def select(schema: str, table: str, params: dict) -> list:
    return _check(requests.get(f"{URL}/rest/v1/{table}", params=params, headers=_headers(schema, False), timeout=10)).json()


def insert(schema: str, table: str, rows: dict | list) -> list:
    """바로 넣고 결과(새 id 등)를 받아야 할 때"""
    return _check(requests.post(f"{URL}/rest/v1/{table}", json=rows,
                                headers=_headers(schema, True, {"Prefer": "return=representation"}), timeout=10)).json()


def update(schema: str, table: str, params: dict, values: dict) -> list:
    return _check(requests.patch(f"{URL}/rest/v1/{table}", params=params, json=values,
                                 headers=_headers(schema, True, {"Prefer": "return=representation"}), timeout=10)).json()


def rpc(schema: str, fn: str, args: dict):
    return _check(requests.post(f"{URL}/rest/v1/rpc/{fn}", json=args, headers=_headers(schema, True), timeout=10)).json()


def info() -> dict:
    pending = 0
    if OUTBOX.exists():
        pending = sum(1 for line in OUTBOX.read_text(encoding="utf-8").splitlines() if line.strip())
    return {"enabled": enabled, "queued": _q.qsize(), "outbox": pending, **status}


if enabled:
    OUTBOX.parent.mkdir(parents=True, exist_ok=True)
    threading.Thread(target=_worker, daemon=True, name="supabase-sender").start()
