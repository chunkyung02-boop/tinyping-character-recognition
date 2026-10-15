"""사용자 DB (Supabase users 폴더) — 게스트 UUID별 기록

- Supabase(web/.env) → users.profiles · scans · feedback · collection · wrong_notes
- 키가 없으면 503 "사용자 DB 연결 전" → 앱은 브라우저 사본(localStorage)으로 계속 동작
화면에 돌려주는 모양은 둘 다 같음: {"collection": {이름: {first, count, last}}, "wrong_notes": [...]}  (시각은 ms 숫자)
"""
from datetime import datetime, timezone

import supa
from logs import now_iso

S = "users"   # Supabase 폴더(스키마) 이름


def _ms(iso: str | None) -> int | None:
    return int(datetime.fromisoformat(iso).timestamp() * 1000) if iso else None


def _iso(ms) -> str:
    return datetime.fromtimestamp(int(ms) / 1000, timezone.utc).isoformat() if ms else now_iso()


class Store:
    def __init__(self, infer_url: str):
        self.infer = infer_url

    @property
    def backend(self) -> str:
        return "supabase" if supa.enabled else "off"

    @staticmethod
    def _off():
        return {"error": "사용자 DB 연결 전 (web/.env 의 Supabase 키)"}, 503

    # ── 뒤에서 보내는 기록 (응답을 기다리지 않음)
    def touch(self, uid: str, device: str) -> None:
        """처음 본 날(첫 기록 때 자동) · 마지막 방문 · 기기"""
        supa.send(S, "profiles", {"user_id": uid, "last_seen": now_iso(), "device": device}, upsert_on="user_id")

    def scan(self, uid: str, req_id: str, body: dict) -> None:
        supa.send(S, "scans", {"req_id": req_id, "created_at": now_iso(), "user_id": uid, "pred_name": body.get("name"),
                               "confidence": round(float(body.get("confidence") or 0), 4), "answered": not body.get("needs_review")})

    def feedback(self, uid: str, req_id: str, ok: bool, name: str | None) -> None:
        supa.send(S, "feedback", {"req_id": req_id, "created_at": now_iso(), "user_id": uid,
                                  "is_correct": ok, "correct_name": name}, upsert_on="req_id")

    # ── 화면이 기다리는 동작
    def get_all(self, uid: str):
        if not supa.enabled:
            return self._off()
        col = supa.select(S, "collection", {"user_id": f"eq.{uid}", "select": "name,first_at,last_at,count"})
        notes = supa.select(S, "wrong_notes", {"user_id": f"eq.{uid}", "order": "created_at.desc",
                                               "select": "id,req_id,created_at,pred_name,pred_prob,candidates,thumb,status,answer"})
        return {"collection": {c["name"]: {"first": _ms(c["first_at"]), "count": c["count"], "last": _ms(c["last_at"])} for c in col},
                "wrong_notes": [{"id": n["id"], "req_id": n["req_id"], "date": _ms(n["created_at"]),
                                 "pred": {"name": n["pred_name"], "prob": n["pred_prob"]}, "candidates": n["candidates"] or [],
                                 "imageUrl": n["thumb"], "status": n["status"], "answer": n["answer"]} for n in notes]}, 200

    def collect(self, uid: str, name: str):
        if not supa.enabled:
            return self._off()
        row = supa.rpc(S, "collect", {"p_user": uid, "p_name": name})
        row = row[0] if isinstance(row, list) else row
        return {"first": _ms(row["first_at"]), "count": row["count"], "last": _ms(row["last_at"])}, 200

    def add_note(self, uid: str, b: dict):
        if not supa.enabled:
            return self._off()
        pred = b.get("pred") or {}
        row = supa.insert(S, "wrong_notes", {
            "user_id": uid, "req_id": b.get("req_id"), "pred_name": pred.get("name"), "pred_prob": pred.get("prob"),
            "candidates": [{"name": c.get("name"), "prob": c.get("prob")} for c in (b.get("candidates") or [])[:10]],
            "thumb": b.get("thumb")})[0]
        return {"id": row["id"]}, 200

    def resolve(self, uid: str, note_id: int, answer: str):
        if not supa.enabled:
            return self._off()
        rows = supa.update(S, "wrong_notes", {"id": f"eq.{note_id}", "user_id": f"eq.{uid}"},
                           {"status": "resolved", "answer": answer, "resolved_at": now_iso()})
        return ({"ok": True}, 200) if rows else ({"error": "그 오답 노트가 없어요"}, 404)

    def import_local(self, uid: str, b: dict):
        """브라우저에만 있던 기록을 처음 한 번 옮김 (서버에 이미 있으면 그대로 둠)"""
        if not supa.enabled:
            return self._off()
        now, status = self.get_all(uid)
        if now["collection"] or now["wrong_notes"]:
            return now, status
        cols = [{"user_id": uid, "name": n[:40], "first_at": _iso(v.get("first")), "last_at": _iso(v.get("last") or v.get("first")),
                 "count": int(v.get("count") or 1)} for n, v in (b.get("collection") or {}).items()]
        notes = [{"user_id": uid, "req_id": w.get("req_id"), "created_at": _iso(w.get("date")),
                  "pred_name": (w.get("pred") or {}).get("name"), "pred_prob": (w.get("pred") or {}).get("prob"),
                  "candidates": (w.get("candidates") or [])[:10],
                  "thumb": w["imageUrl"] if str(w.get("imageUrl") or "").startswith("data:image/") else None,
                  "status": "resolved" if w.get("status") == "resolved" else "unresolved", "answer": w.get("answer")}
                 for w in (b.get("wrong_notes") or [])[:500]]
        if cols:
            supa.insert(S, "collection", cols)
        if notes:
            supa.insert(S, "wrong_notes", notes)
        return self.get_all(uid)
