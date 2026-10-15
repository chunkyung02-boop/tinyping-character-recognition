"""사용 기록 담당 — 요청 1건마다 1줄씩 SQLite 파일에 저장 (대시보드가 이 파일을 읽음)

- 파일: inference-server/data/usage.db  (무료, 설치 불필요, 내 PC에만 저장)
- 사진 자체는 저장하지 않음 (크기 정보만)
- 표 2개
    inference_logs : 판별 요청 기록 (누가·언제·결과·확신도·검토필요·처리시간)
    feedback       : 사용자가 "맞아요/틀려요"를 눌렀을 때의 기록
"""
import json
import os
import sqlite3
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
DB_PATH = (HERE / os.getenv("LOG_DB", "data/usage.db")).resolve()

SCHEMA = """
CREATE TABLE IF NOT EXISTS inference_logs (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at    TEXT NOT NULL,     -- 요청 시각 (내 PC 시간, ms 단위)
    user_id       TEXT NOT NULL,     -- 앱이 보내는 익명 ID (없으면 anonymous)
    source        TEXT NOT NULL,     -- app | test_replay | docs
    status        TEXT NOT NULL,     -- ok | bad_image | too_large
    model_version TEXT,
    pred_id       INTEGER,
    pred_name     TEXT,
    confidence    REAL,
    top3          TEXT,              -- DL 후보 3개 (JSON)
    ml_check      TEXT,              -- ML(kNN)이 고른 캐릭터
    agree         INTEGER,           -- DL·ML 의견 일치 1/0
    needs_review  INTEGER,           -- 확신도 < 기준 또는 의견 불일치 → 1
    similar_top3  TEXT,              -- 비슷한 핑 3개 (JSON)
    dl_ms         REAL,
    ml_ms         REAL,
    total_ms      REAL,
    image_w       INTEGER,
    image_h       INTEGER,
    image_kb      REAL
);
CREATE TABLE IF NOT EXISTS feedback (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    log_id       INTEGER NOT NULL REFERENCES inference_logs(id),
    created_at   TEXT NOT NULL,
    is_correct   INTEGER NOT NULL,   -- 1 맞아요 / 0 틀려요
    correct_name TEXT,               -- 틀렸을 때 사용자가 고른 진짜 캐릭터
    source       TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_logs_time ON inference_logs(created_at);
CREATE INDEX IF NOT EXISTS idx_feedback_log ON feedback(log_id);
"""


def _now() -> str:
    return datetime.now().isoformat(timespec="milliseconds")  # 요청 간격 분석용 ms 단위


def _connect() -> sqlite3.Connection:
    con = sqlite3.connect(DB_PATH, timeout=10)
    con.execute("PRAGMA journal_mode=WAL")  # 대시보드가 읽는 중에도 서버가 쓸 수 있게
    return con


def init():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    with _connect() as con:
        con.executescript(SCHEMA)
    print(f"[log] 기록 파일: {DB_PATH}")


def log_request(*, user_id: str, source: str, status: str, model_version: str = "",
                result: dict | None = None, image: dict | None = None) -> int:
    r, img = result or {}, image or {}
    t = r.get("timing_ms", {})
    row = {
        "created_at": _now(), "user_id": user_id or "anonymous", "source": source, "status": status,
        "model_version": model_version,
        "pred_id": r.get("id"), "pred_name": r.get("name"), "confidence": r.get("confidence"),
        "top3": json.dumps(r["top_k"][:3], ensure_ascii=False) if "top_k" in r else None,   # 후보를 더 받아도 기록은 3개
        "ml_check": (r.get("ml_check") or {}).get("name"),
        "agree": None if "ml_check" not in r else int(r["ml_check"]["agree"]),
        "needs_review": None if "needs_review" not in r else int(r["needs_review"]),
        "similar_top3": json.dumps(r["similar_top3"], ensure_ascii=False) if "similar_top3" in r else None,
        "dl_ms": t.get("dl"), "ml_ms": t.get("ml"), "total_ms": r.get("elapsed_ms"),
        "image_w": img.get("w"), "image_h": img.get("h"), "image_kb": img.get("kb"),
    }
    cols = ", ".join(row)
    with _connect() as con:
        cur = con.execute(f"INSERT INTO inference_logs ({cols}) VALUES ({', '.join('?' * len(row))})",
                          list(row.values()))
        return cur.lastrowid


def log_feedback(log_id: int, is_correct: bool, correct_name: str | None, source: str) -> tuple[int, bool] | None:
    """(feedback id, 고쳐 쓴 건지) — 같은 판별에 다시 보내면 새로 쌓지 않고 마지막 답으로 고침 (정정률 중복 집계 방지)"""
    with _connect() as con:
        if not con.execute("SELECT 1 FROM inference_logs WHERE id = ?", (log_id,)).fetchone():
            return None
        old = con.execute("SELECT id FROM feedback WHERE log_id = ? ORDER BY id LIMIT 1", (log_id,)).fetchone()
        if old:
            con.execute("UPDATE feedback SET created_at = ?, is_correct = ?, correct_name = ?, source = ? WHERE id = ?",
                        (_now(), int(is_correct), correct_name, source, old[0]))
            return old[0], True
        cur = con.execute(
            "INSERT INTO feedback (log_id, created_at, is_correct, correct_name, source) VALUES (?, ?, ?, ?, ?)",
            (log_id, _now(), int(is_correct), correct_name, source))
        return cur.lastrowid, False


def info() -> dict:
    try:
        with _connect() as con:
            n = con.execute("SELECT COUNT(*) FROM inference_logs").fetchone()[0]
        return {"path": str(DB_PATH), "requests": n}
    except sqlite3.Error as e:
        return {"path": str(DB_PATH), "error": str(e)}
