"""사용자별 데이터 담당 — 컬렉션(찾은 티니핑) · 오답 노트를 사용 기록과 같은 SQLite 파일에 저장

- 사용자 = 앱(WAS)이 쿠키로 붙인 익명 번호 (로그인 없음 → 같은 브라우저면 이어짐)
- 시각은 앱과 같은 ms 숫자(Date.now())로 저장
- 오답 노트 사진은 앱이 줄인 작은 사진(256px JPEG, data URL)만 저장 — 원본 사진은 저장하지 않음
"""
import json
import time

from usage_log import _connect

SCHEMA = """
CREATE TABLE IF NOT EXISTS collection (
    user_id   TEXT NOT NULL,
    name      TEXT NOT NULL,             -- 캐릭터 이름 (모델 표기)
    first_at  INTEGER NOT NULL,          -- 처음 찾은 시각 (ms)
    last_at   INTEGER NOT NULL,
    count     INTEGER NOT NULL DEFAULT 1,
    PRIMARY KEY (user_id, name)
);
CREATE TABLE IF NOT EXISTS wrong_notes (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id     TEXT NOT NULL,
    log_id      INTEGER,                 -- 어느 판별의 오답인지 (inference_logs.id)
    created_at  INTEGER NOT NULL,
    pred_name   TEXT,
    pred_prob   REAL,
    candidates  TEXT,                    -- 후보 목록 (JSON)
    thumb       TEXT,                    -- 작은 사진 (data URL)
    status      TEXT NOT NULL DEFAULT 'unresolved',   -- unresolved | resolved
    answer      TEXT,                    -- 나중에 찾은 진짜 이름
    resolved_at INTEGER
);
CREATE INDEX IF NOT EXISTS idx_wn_user ON wrong_notes(user_id, created_at);
"""


def _ms() -> int:
    return int(time.time() * 1000)


def init():
    with _connect() as con:
        con.executescript(SCHEMA)


def get_all(user_id: str) -> dict:
    """앱이 쓰는 모양 그대로: collection = {이름: {first, count, last}}, wrong_notes = [최신순]"""
    with _connect() as con:
        col = {n: {"first": f, "count": c, "last": l} for n, f, l, c in con.execute(
            "SELECT name, first_at, last_at, count FROM collection WHERE user_id = ?", (user_id,))}
        notes = [{"id": i, "log_id": lid, "date": at, "pred": {"name": pn, "prob": pp},
                  "candidates": json.loads(cands or "[]"), "imageUrl": thumb, "status": st, "answer": ans}
                 for i, lid, at, pn, pp, cands, thumb, st, ans in con.execute(
                     "SELECT id, log_id, created_at, pred_name, pred_prob, candidates, thumb, status, answer "
                     "FROM wrong_notes WHERE user_id = ? ORDER BY created_at DESC", (user_id,))]
    return {"collection": col, "wrong_notes": notes}


def add_collection(user_id: str, name: str, at: int | None = None, count: int = 1) -> dict:
    at = at or _ms()
    with _connect() as con:
        con.execute(
            "INSERT INTO collection (user_id, name, first_at, last_at, count) VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(user_id, name) DO UPDATE SET count = count + excluded.count, last_at = excluded.last_at",
            (user_id, name, at, at, count))
        f, l, c = con.execute("SELECT first_at, last_at, count FROM collection WHERE user_id = ? AND name = ?",
                              (user_id, name)).fetchone()
    return {"first": f, "count": c, "last": l}


def add_wrong_note(user_id: str, log_id: int | None, pred: dict, candidates: list, thumb: str | None,
                   at: int | None = None, status: str = "unresolved", answer: str | None = None) -> int:
    with _connect() as con:
        cur = con.execute(
            "INSERT INTO wrong_notes (user_id, log_id, created_at, pred_name, pred_prob, candidates, thumb, status, answer) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (user_id, log_id, at or _ms(), pred.get("name"), pred.get("prob"),
             json.dumps(candidates[:10], ensure_ascii=False), thumb, status, answer))
        return cur.lastrowid


def resolve_wrong_note(user_id: str, note_id: int, answer: str) -> bool:
    with _connect() as con:
        cur = con.execute("UPDATE wrong_notes SET status = 'resolved', answer = ?, resolved_at = ? WHERE id = ? AND user_id = ?",
                          (answer, _ms(), note_id, user_id))
        return cur.rowcount > 0


def import_local(user_id: str, collection: dict, notes: list) -> None:
    """예전에 브라우저에만 저장돼 있던 컬렉션·오답 노트를 처음 한 번 서버로 옮김"""
    with _connect() as con:
        for name, v in collection.items():
            first = int(v.get("first") or _ms())
            con.execute("INSERT OR IGNORE INTO collection (user_id, name, first_at, last_at, count) VALUES (?, ?, ?, ?, ?)",
                        (user_id, name[:40], first, int(v.get("last") or first), int(v.get("count") or 1)))
        for w in notes[:500]:
            thumb = w.get("imageUrl") if str(w.get("imageUrl") or "").startswith("data:image/") else None  # blob: 주소는 새로고침하면 못 씀
            pred = w.get("pred") or {}
            con.execute(
                "INSERT INTO wrong_notes (user_id, log_id, created_at, pred_name, pred_prob, candidates, thumb, status, answer) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (user_id, w.get("log_id"), int(w.get("date") or _ms()), pred.get("name"), pred.get("prob"),
                 json.dumps((w.get("candidates") or [])[:10], ensure_ascii=False), thumb,
                 "resolved" if w.get("status") == "resolved" else "unresolved", w.get("answer")))


def is_empty(user_id: str) -> bool:
    with _connect() as con:
        return not (con.execute("SELECT 1 FROM collection WHERE user_id = ? LIMIT 1", (user_id,)).fetchone()
                    or con.execute("SELECT 1 FROM wrong_notes WHERE user_id = ? LIMIT 1", (user_id,)).fetchone())


def info() -> dict:
    with _connect() as con:
        users = con.execute("SELECT COUNT(DISTINCT user_id) FROM (SELECT user_id FROM collection UNION SELECT user_id FROM wrong_notes)").fetchone()[0]
        n_col = con.execute("SELECT COUNT(*) FROM collection").fetchone()[0]
        n_wn = con.execute("SELECT COUNT(*) FROM wrong_notes").fetchone()[0]
    return {"users": users, "collection": n_col, "wrong_notes": n_wn}
