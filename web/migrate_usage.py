"""예전 기록(추론 서버 SQLite usage.db) → Supabase 로그 DB·사용자 DB 로 한 번 옮기기

- 판별 기록 → logs.requests (path=/predict),  피드백 → users.feedback
- 예전 번호(1, 2, 3…)와 예전 사용자 ID(16자리 등)는 UUID 가 아니라서, 같은 입력이면 항상 같은 UUID가 나오는 방식(uuid5)으로 바꿈
  → 여러 번 실행해도 같은 줄에 덮어써서 중복이 안 생김
- 시각: 예전 기록 중 1~641번은 PC(한국 시각), 642번부터는 도커(UTC)에서 쌓임 → --kst-until 로 구분
실행 (WAS 도커 안에서):  python migrate_usage.py /app/data/usage.db
"""
import argparse
import json
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone

import requests

import supa

NS = uuid.UUID("6f2b5c1e-4d7a-4c9b-9a51-7e0d3f1a2b3c")   # 이 프로젝트 전용 고정값
UUID_OK = lambda v: len(v or "") == 36 and v.count("-") == 4
KST = timezone(timedelta(hours=9))
CODE = {"ok": 200, "bad_image": 400, "too_large": 413}


def uid_of(v: str) -> str:
    return v.lower() if UUID_OK(v) else str(uuid.uuid5(NS, f"user:{v or 'anonymous'}"))


def req_of(log_id: int) -> str:
    return str(uuid.uuid5(NS, f"usage-log:{log_id}"))


def when(ts: str, log_id: int, kst_until: int) -> str:
    t = datetime.fromisoformat(ts)
    return t.replace(tzinfo=KST if log_id <= kst_until else timezone.utc).isoformat()


def upsert(schema: str, table: str, rows: list, key: str) -> None:
    for i in range(0, len(rows), 500):
        r = requests.post(f"{supa.URL}/rest/v1/{table}", params={"on_conflict": key}, json=rows[i:i + 500],
                          headers=supa._headers(schema, True, {"Prefer": "resolution=merge-duplicates,return=minimal"}), timeout=30)
        if r.status_code >= 400:
            raise SystemExit(f"{schema}.{table} 실패: {r.status_code} {r.text[:300]}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("db")
    ap.add_argument("--kst-until", type=int, default=641)
    a = ap.parse_args()
    if not supa.enabled:
        raise SystemExit("web/.env 의 Supabase 키가 없어요")
    con = sqlite3.connect(a.db)
    con.row_factory = sqlite3.Row
    logs = [dict(r) for r in con.execute("SELECT * FROM inference_logs ORDER BY id")]
    users = {r["id"]: uid_of(r["user_id"]) for r in logs}
    rows = []
    for r in logs:
        row = {
            "req_id": req_of(r["id"]), "created_at": when(r["created_at"], r["id"], a.kst_until), "user_id": users[r["id"]],
            "method": "POST", "path": "/predict", "status_code": CODE.get(r["status"], 500), "ok": r["status"] == "ok",
            "source": r["source"] or "app", "error": None if r["status"] == "ok" else r["status"],
            "model_version": r["model_version"], "pred_name": r["pred_name"], "confidence": r["confidence"],
            "needs_review": None if r["needs_review"] is None else bool(r["needs_review"]),
            "ml_agree": None if r["agree"] is None else bool(r["agree"]), "ml_name": r["ml_check"],
            "top3": json.loads(r["top3"]) if r["top3"] else None,
            "similar_top3": json.loads(r["similar_top3"]) if r["similar_top3"] else None,
            "dl_ms": r["dl_ms"], "ml_ms": r["ml_ms"], "infer_ms": r["total_ms"],
            "image_w": r["image_w"], "image_h": r["image_h"], "image_kb": r["image_kb"],
        }
        rows.append(row)
    upsert("logs", "requests", rows, "req_id")
    fb = {}
    for f in con.execute("SELECT * FROM feedback ORDER BY id"):               # 같은 판별은 마지막 답만
        if f["log_id"] in users:
            fb[f["log_id"]] = {"req_id": req_of(f["log_id"]), "created_at": when(f["created_at"], f["log_id"], a.kst_until),
                               "user_id": users[f["log_id"]], "is_correct": bool(f["is_correct"]), "correct_name": f["correct_name"]}
    upsert("users", "feedback", list(fb.values()), "req_id")
    print(f"옮김: 판별 기록 {len(rows)}줄 → logs.requests · 피드백 {len(fb)}줄 → users.feedback")


if __name__ == "__main__":
    main()
