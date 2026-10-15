"""관리자 검토 — 모델이 확실히 답하지 못한 판별(후보를 보여 준 경우)을 관리자가 사진을 보고 정답을 고름

목록: logs.requests(needs_review) 중 사진이 저장돼 있고(users.images) 아직 검토 안 한 것 · 최신 순
저장: users.admin_reviews (label = 정답 · not_tiniping = 티니핑 아님 · unlearned = 학습 안 한 티니핑 · skip = 보류)
      → users.training_candidates 보기가 관리자 정답을 사용자 답보다 우선해서 재학습 재료로 씀
      → unlearned 는 재학습에서 빼고(retrain_data.fetch_rows) 이름이 있으면 새 캐릭터 후보로 남음
표 SQL: docs/supabase/04_admin_review.sql
"""
import supa
from retrain_data import sign_urls

VERDICTS = ("label", "not_tiniping", "unlearned", "skip")


def _in(schema: str, table: str, ids: list[str], select: str) -> list[dict]:
    """id 목록으로 가져오기 (주소가 너무 길어지지 않게 100개씩)"""
    out = []
    for i in range(0, len(ids), 100):
        out += supa.select(schema, table, {"select": select, "req_id": f"in.({','.join(ids[i:i + 100])})"})
    return out


def queue(limit: int = 30, window: int = 500) -> dict:
    logs = supa.select("logs", "requests", {
        "select": "req_id,created_at,pred_name,confidence,top3,ml_name,ml_agree,source",
        "path": "eq./predict", "needs_review": "is.true", "order": "created_at.desc", "limit": window})
    ids = [r["req_id"] for r in logs]
    reviewed = {r["req_id"] for r in _in("users", "admin_reviews", ids, "req_id")} if ids else set()
    photos = {r["req_id"]: r["path"] for r in _in("users", "images", ids, "req_id,path")} if ids else {}
    fb = {r["req_id"]: r for r in _in("users", "feedback", ids, "req_id,is_correct,correct_name")} if ids else {}
    todo = [r for r in logs if r["req_id"] in photos and r["req_id"] not in reviewed]
    page = todo[:limit]
    urls = sign_urls([photos[r["req_id"]] for r in page], 3600) if page else {}
    items = [{**r, "url": urls.get(photos[r["req_id"]]), "feedback": fb.get(r["req_id"])} for r in page]
    return {"items": items, "counts": {"needs_review": len(logs), "with_photo": sum(i in photos for i in ids),
                                       "reviewed": len(reviewed), "pending": len(todo)}}


def save(req_id: str, verdict: str, label: str | None, classes: list[str]) -> None:
    if verdict not in VERDICTS:
        raise ValueError("verdict 는 label · not_tiniping · unlearned · skip 중 하나")
    if verdict == "label" and label not in classes:
        raise ValueError("도감에 있는 캐릭터 이름이 아니에요")
    name = (label or "").strip()[:40] or None
    if verdict == "unlearned" and name in classes:
        raise ValueError("학습한 캐릭터예요 — 정답으로 골라 주세요")
    keep = label if verdict == "label" else name if verdict == "unlearned" else None
    supa._post({"schema": "users", "table": "admin_reviews", "upsert_on": "req_id",
                "rows": [{"req_id": req_id, "verdict": verdict, "label": keep}]})
