"""재학습 재료 — 사용자가 확인해 준 사진을 거르고, 캐글이 받을 임시 링크를 만듦 (trainer 전용 창구가 씀)

재료 = users.training_candidates (사진 + "맞아요" → 모델 답 / "틀려요 + 이름" → 그 이름)
필터 4가지 (순서대로)
  1) 이름: 도감 캐릭터와 비교 — 띄어쓰기·괄호 무시, 끝에 '핑'이 빠졌으면 붙여 봄. 안 맞으면 '새 캐릭터 후보'로 셈
  2) 같은 사진(sha1)에 서로 다른 정답 → 모두 제외
  3) 같은 사진은 가장 먼저 온 1장만
  4) 한 사람이 하루(한국 시간)에 올린 사진은 먼저 온 daily_cap 장까지
나누기: 사진 지문으로 정해서 항상 같은 결과 — test_ratio 만큼 영구 시험용, 나머지 학습용
임시 링크: Storage 비공개 버킷의 서명 주소 (expires 초 뒤 사라짐) → Secret 키를 넘기지 않고 캐글이 직접 받음
"""
import hashlib
import re
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone

import requests

import supa

BUCKET = "user-images"
KST = timezone(timedelta(hours=9))
_STRIP = re.compile(r"[\s()\[\]]")


def _norm(name: str) -> str:
    return _STRIP.sub("", name).lower()


def match_name(raw: str | None, classes: list[str]) -> str | None:
    """사용자가 입력한 이름 → 도감 이름 (정확히 하나로 정해질 때만)"""
    if not raw or not raw.strip():
        return None
    table = {_norm(c): c for c in classes}
    key = _norm(raw)
    if key in table:
        return table[key]
    if not key.endswith("핑") and key + "핑" in table:
        return table[key + "핑"]
    return None


def split_of(key: str, test_ratio: float) -> str:
    """사진 지문 → train / test (같은 사진은 언제나 같은 쪽)"""
    return "test" if int(hashlib.sha1(key.encode()).hexdigest()[:8], 16) % 1000 < test_ratio * 1000 else "train"


def _when(ts: str) -> datetime:
    return datetime.fromisoformat(ts.replace("Z", "+00:00"))


def select(rows: list[dict], classes: list[str], since: str | None = None,
           daily_cap: int = 20, test_ratio: float = 0.2) -> dict:
    """training_candidates 행 → 학습 재료 목록 + 빠진 이유 + 새 이름 후보"""
    dropped = {"unknown_name": 0, "conflict": 0, "duplicate": 0, "daily_cap": 0}
    new_names: Counter = Counter()

    named = []
    for r in rows:
        label = match_name(r.get("label"), classes)
        if label is None:
            dropped["unknown_name"] += 1
            if (r.get("label") or "").strip():
                new_names[r["label"].strip()] += 1
            continue
        named.append({**r, "label": label, "_t": _when(r["created_at"]), "_key": r.get("sha1") or r["req_id"]})

    groups = defaultdict(list)
    for r in named:
        groups[r["_key"]].append(r)
    unique = []
    for same in groups.values():
        if len({r["label"] for r in same}) > 1:
            dropped["conflict"] += len(same)
            continue
        same.sort(key=lambda r: r["_t"])
        unique.append(same[0])
        dropped["duplicate"] += len(same) - 1

    unique.sort(key=lambda r: r["_t"])
    per_day: Counter = Counter()
    kept = []
    for r in unique:
        day = (r.get("user_id"), r["_t"].astimezone(KST).date())
        per_day[day] += 1
        if per_day[day] > daily_cap:
            dropped["daily_cap"] += 1
            continue
        kept.append(r)

    cut = _when(since) if since else None
    items = [{"req_id": r["req_id"], "created_at": r["created_at"], "path": r["path"], "label": r["label"],
              "split": split_of(r["_key"], test_ratio)} for r in kept]
    n_test = sum(i["split"] == "test" for i in items)
    return {
        "items": items,
        "dropped": dropped,
        "new_names": dict(new_names.most_common()),
        "counts": {"pool": len(rows), "kept": len(items), "train": len(items) - n_test, "test": n_test,
                   "new": sum(1 for r in kept if cut is None or r["_t"] > cut)},
    }


def fetch_rows() -> list[dict]:
    """users.training_candidates 전부 (Supabase 는 한 번에 1000줄까지 → 나눠서)
    관리자가 '학습 안 한 티니핑'으로 표시한 사진은 뺌 — 사용자가 학습한 이름을 골랐어도 정답이 도감 밖이라서"""
    out, step = [], 1000
    while True:
        rows = supa.select("users", "training_candidates",
                           {"select": "req_id,created_at,path,label,user_id,sha1", "order": "created_at.asc",
                            "limit": step, "offset": len(out)})
        out += rows
        if len(rows) < step:
            break
    unlearned = {r["req_id"] for r in supa.select("users", "admin_reviews", {"select": "req_id", "verdict": "eq.unlearned"})}
    return [r for r in out if r["req_id"] not in unlearned]


def sign_urls(paths: list[str], expires: int) -> dict[str, str]:
    """비공개 버킷 사진 → 임시 링크 (여러 장 한 번에)"""
    urls: dict[str, str] = {}
    for i in range(0, len(paths), 200):
        r = supa._check(requests.post(f"{supa.URL}/storage/v1/object/sign/{BUCKET}", timeout=20,
                                      json={"expiresIn": expires, "paths": paths[i:i + 200]},
                                      headers={"apikey": supa.KEY, "Authorization": f"Bearer {supa.KEY}"}))
        for s in r.json():
            if s.get("signedURL") and not s.get("error"):
                urls[s["path"]] = f"{supa.URL}/storage/v1{s['signedURL']}"
    return urls


def training_data(classes: list[str], since: str | None = None, daily_cap: int = 20,
                  test_ratio: float = 0.2, expires: int = 6 * 3600, sign: bool = True) -> dict:
    """trainer 에게 줄 재료: 필터 통과 사진 + 임시 링크 + 개수 (sign=False 면 개수만 — 대시보드 'n/30' 용)"""
    out = select(fetch_rows(), classes, since, daily_cap, test_ratio)
    if not sign:
        out.update(items=[], classes=classes)
        return out
    urls = sign_urls([i["path"] for i in out["items"]], expires) if out["items"] else {}
    items = [{**{k: i[k] for k in ("req_id", "created_at", "label", "split")}, "url": urls[i["path"]]}
             for i in out["items"] if i["path"] in urls]
    out["counts"]["unsigned"] = len(out["items"]) - len(items)
    out["items"] = items
    out["classes"] = classes
    out["expires_at"] = (datetime.now(timezone.utc) + timedelta(seconds=expires)).isoformat()
    return out
