"""사용자가 올린 사진 → Supabase Storage(user-images, 비공개) + users.images 표

- 판별이 끝난 사진만 저장 (뒤에서 처리 → 사용자 응답이 느려지지 않음)
- 긴 변 768px JPEG(품질 85)로 줄이고 EXIF(촬영 위치 등)는 지움 → 용량 절약 · 개인정보 보호
- 올리기에 실패하면 data/pending_images/ 에 두고 60초마다 다시 올림 (끊겨도 사진이 안 사라짐)
표 SQL: docs/supabase/02_user_images.sql
"""
import hashlib
import io
import json
import queue
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

import requests
from PIL import Image, ImageOps

import supa

BUCKET = "user-images"
MAX_SIDE, QUALITY = 768, 85
PENDING = supa.OUTBOX.parent / "pending_images"

_q: "queue.Queue[tuple]" = queue.Queue(maxsize=200)
status = {"saved": 0, "failed": 0, "last_error": None}


def _shrink(data: bytes) -> tuple[bytes, dict]:
    with Image.open(io.BytesIO(data)) as im:
        meta = {"orig_w": im.width, "orig_h": im.height, "orig_type": (im.format or "").lower() or None}
        im = ImageOps.exif_transpose(im).convert("RGB")      # 폰 사진 회전 바로잡기
        im.thumbnail((MAX_SIDE, MAX_SIDE))
        out = io.BytesIO()
        im.save(out, "JPEG", quality=QUALITY, optimize=True)  # EXIF 없이 저장
        meta.update(width=im.width, height=im.height)
    jpg = out.getvalue()
    meta.update(kb=round(len(jpg) / 1024, 1), orig_kb=round(len(data) / 1024, 1), sha1=hashlib.sha1(data).hexdigest())
    return jpg, meta


def _upload(path: str, jpg: bytes) -> None:
    supa._check(requests.post(f"{supa.URL}/storage/v1/object/{BUCKET}/{path}", data=jpg, timeout=20,
                              headers={"apikey": supa.KEY, "Authorization": f"Bearer {supa.KEY}",
                                       "Content-Type": "image/jpeg", "x-upsert": "true"}))


def _store(jpg: bytes, row: dict) -> None:
    _upload(row["path"], jpg)
    supa._post({"schema": "users", "table": "images", "rows": [row], "upsert_on": "req_id"})
    status["saved"] += 1


def _park(jpg: bytes, row: dict, e: Exception) -> None:
    status["failed"] += 1
    status["last_error"] = f"{type(e).__name__}: {str(e)[:200]}"
    PENDING.mkdir(parents=True, exist_ok=True)
    (PENDING / f"{row['req_id']}.jpg").write_bytes(jpg)
    (PENDING / f"{row['req_id']}.json").write_text(json.dumps(row, ensure_ascii=False), encoding="utf-8")


def _retry() -> None:
    for meta in sorted(PENDING.glob("*.json")) if PENDING.exists() else []:
        jpg = meta.with_suffix(".jpg")
        try:
            _store(jpg.read_bytes(), json.loads(meta.read_text(encoding="utf-8")))
            jpg.unlink(missing_ok=True)
            meta.unlink(missing_ok=True)
        except Exception:
            return                                            # 아직 안 됨 → 다음에


def _worker() -> None:
    last_retry = 0.0
    while True:
        try:
            uid, req_id, data, body = _q.get(timeout=5)
            try:
                jpg, meta = _shrink(data)
            except Exception as e:                            # 열 수 없는 사진은 건너뜀
                status["failed"] += 1
                status["last_error"] = f"shrink: {type(e).__name__}"
                continue
            day = datetime.now(timezone.utc).strftime("%Y/%m/%d")
            row = {"req_id": req_id, "user_id": uid, "path": f"{day}/{req_id}.jpg", **meta,
                   "pred_name": body.get("name"), "confidence": body.get("confidence"),
                   "answered": not body.get("needs_review", False)}
            try:
                _store(jpg, row)
            except Exception as e:
                _park(jpg, row, e)
        except queue.Empty:
            pass
        if time.time() - last_retry > 60:
            last_retry = time.time()
            _retry()


def save(uid: str, req_id: str, data: bytes, body: dict) -> None:
    """판별이 끝난 사진 저장 (뒤에서, 기다리지 않음 · 줄이 가득 차면 건너뜀)"""
    if supa.enabled:
        try:
            _q.put_nowait((uid, req_id, data, body))
        except queue.Full:
            status["failed"] += 1
            status["last_error"] = "queue full"


def info() -> dict:
    pending = len(list(PENDING.glob("*.json"))) if PENDING.exists() else 0
    return {"bucket": BUCKET, "queued": _q.qsize(), "pending": pending, **status}


if supa.enabled:
    threading.Thread(target=_worker, daemon=True, name="image-saver").start()
