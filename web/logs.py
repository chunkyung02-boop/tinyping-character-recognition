"""로그 합치기 · 정제 — WAS가 아는 정보(요청·사용자·기기·응답 시간) + 추론 서버 결과 → logs.requests 1줄

정제 규칙
- 사진 주소·캐릭터 정보처럼 화면용으로 붙은 큰 값은 빼고 기록에 필요한 값만
- 후보는 이름·확신도만 3개, 숫자는 반올림, 오류 글은 200자까지
- 값이 없는 칸은 아예 빼고 보냄 (표의 기본값 사용)
"""
from datetime import datetime, timezone


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def device_of(user_agent: str | None) -> str:
    ua = (user_agent or "").lower()
    return "mobile" if any(k in ua for k in ("iphone", "android", "mobile", "ipad")) else "desktop"


def _r(v, n: int = 1):
    return None if v is None else round(float(v), n)


def _drop_empty(row: dict) -> dict:
    return {k: v for k, v in row.items() if v is not None}


def request_row(*, req_id: str, user_id: str | None, method: str, path: str, status_code: int,
                was_ms: float, device: str, error: str | None = None, source: str = "app") -> dict:
    """WAS 쪽 공통 로그 (모든 API 요청)"""
    return _drop_empty({
        "req_id": req_id, "created_at": now_iso(), "user_id": user_id, "method": method, "path": path,
        "status_code": status_code, "ok": status_code < 400, "was_ms": _r(was_ms), "device": device, "source": source,
        "error": (error or None) and str(error)[:200],
    })


def inference_fields(b: dict) -> dict:
    """추론 서버가 돌려준 결과에서 로그에 남길 값만 추림 (/predict 일 때 request_row 에 합침)"""
    t, img, ml = b.get("timing_ms") or {}, b.get("image") or {}, b.get("ml_check") or {}
    return _drop_empty({
        "model_version": b.get("model_version"),
        "pred_name": b.get("name"), "confidence": _r(b.get("confidence"), 4),
        "needs_review": b.get("needs_review"), "ml_agree": ml.get("agree"), "ml_name": ml.get("name"),
        "top3": [{"name": c["name"], "confidence": _r(c["confidence"], 4)} for c in (b.get("top_k") or [])[:3]] or None,
        "similar_top3": [{"name": c["name"], "distance": _r(c.get("distance"), 4)} for c in (b.get("similar_top3") or [])] or None,
        "dl_ms": _r(t.get("dl")), "ml_ms": _r(t.get("ml"), 2), "infer_ms": _r(b.get("elapsed_ms")),
        "image_w": img.get("w"), "image_h": img.get("h"), "image_kb": _r(img.get("kb")),
    })
