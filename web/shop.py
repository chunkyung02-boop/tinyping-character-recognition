"""더티니핑 샵 상품 추천 — 샵 전체를 주기적으로 확인해 DB(public.shop_products) 최신화 + 티니핑 태그

- 샵: NHN 쇼핑몰(shopby) 공개 상품 창구 (사이트 자신이 쓰는 창구 · clientId 는 사이트 JS 에 공개) — 공식 제휴 아님
- 새 상품 · 이름 바뀐 상품만 Gemini 가 '어떤 티니핑 상품인지' 태그 + 한 줄 설명 (공개 상품명만 보냄)
  태그 이름 = DB 캐릭터 이름(시즌 1~6 전체) — 모델 이름(하츄핑(4기) 등)은 WAS 가 DB 이름으로 바꿔서 찾음
  키 없음 · 한도 초과 · 오류면 이름 규칙으로 태그하고 다음 확인 때 Gemini 가 다시
- 이번 확인에서 안 보인 상품은 판매 중지(active=false) — 지우지 않음
- 링크는 상품 번호로 여기서 만듦 (LLM 이 링크를 만들 일이 없음)
설계: docs/shop/2026-09-28-티니핑샵-상품추천-설계.md · 표 SQL: docs/supabase/05_shop.sql
"""
import json
import os
import re
import threading
import time
from datetime import datetime, timezone

import requests

import supa

API = "https://shop-api.e-ncp.com"
CLIENT_ID = os.getenv("SHOP_CLIENT_ID", "Ib2d9tazkJW/xu5pX3HjFw==")
PRODUCT_URL = "https://theteenieping.com/products/{}"
GEMINI_KEY = os.getenv("GEMINI_API_KEY") or os.getenv("Gemini_API", "")   # web/.env 에 사용자가 넣은 이름 둘 다
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")      # 2.5-flash 는 새 사용자에게 닫힘 (9/28 확인)
GEMINI_BACKUPS = ["gemini-flash-lite-latest", "gemini-3.1-flash-lite"]   # 사용량 폭주(503)면 차례로
SYNC_MIN = int(os.getenv("SHOP_SYNC_MIN", "60"))
TABLE = ("public", "shop_products")


class SyncError(RuntimeError):
    pass


class LlmError(RuntimeError):
    pass


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# ───────── 샵에서 받기 ─────────
def fetch_all(size: int = 100, max_pages: int = 40) -> list[dict]:
    """전체 상품 (품절 포함) — 100개씩 모든 쪽"""
    head = {"clientId": CLIENT_ID, "platform": "PC", "Version": "1.0", "Accept": "application/json"}
    out: list[dict] = []
    for page in range(1, max_pages + 1):
        r = requests.get(f"{API}/products/search", headers=head, timeout=20,
                         params={"pageNumber": page, "pageSize": size, "order.by": "RECENT_PRODUCT", "filter.soldout": "true"})
        r.raise_for_status()
        items = r.json().get("items") or []
        out += items
        if len(items) < size:
            break
    return out


def normalize(it: dict, now: str) -> dict:
    img = (it.get("listImageUrls") or it.get("imageUrls") or [None])[0]
    if img and img.startswith("//"):
        img = "https:" + img
    price, disc = it.get("salePrice"), it.get("immediateDiscountAmt") or 0
    if price is not None:
        price = int(price - disc) if 0 <= disc < price else int(price)
    reg = it.get("registerYmdt")                                          # "2026-09-23 17:45:37" (한국 시각)
    return {"product_no": int(it["productNo"]), "name": str(it.get("productName") or "").strip(), "price": price,
            "image_url": img, "sale_status": it.get("saleStatusType"), "soldout": bool(it.get("isSoldOut")),
            "popularity": int((it.get("saleCnt") or 0) + (it.get("totalReviewCount") or 0) + (it.get("likeCount") or 0)),
            "registered_at": reg.replace(" ", "T") + "+09:00" if reg else None,
            "last_seen": now, "active": True, "ended_at": None}


# ───────── DB 와 비교 ─────────
def diff(existing: dict[int, dict], fetched: list[dict], llm_on: bool, min_keep: float = 0.5) -> dict:
    """retag = 태그가 필요한 상품(새 · 이름 바뀜 · 아직 없음 · 규칙 태그인데 Gemini 사용 가능) · keep = 값만 갱신 · ended = 판매 중지"""
    before = sum(1 for e in existing.values() if e.get("active"))
    if before >= 20 and len(fetched) < before * min_keep:
        raise SyncError(f"샵에서 받은 상품이 {len(fetched)}개로 기존 판매 중 {before}개의 절반도 안 돼요 — 창구 오류로 보고 그대로 둠")
    seen = {r["product_no"] for r in fetched}
    retag, keep = [], []
    for r in fetched:
        e = existing.get(r["product_no"])
        need = e is None or not e.get("tag_source") or e.get("name") != r["name"] or (llm_on and e.get("tag_source") == "rule")
        (retag if need else keep).append(r)
    ended = sorted(no for no, e in existing.items() if e.get("active") and no not in seen)
    return {"retag": retag, "keep": keep, "ended": ended, "new": sum(1 for r in fetched if r["product_no"] not in existing)}


# ───────── 태그 ─────────
def base_name(label: str) -> str:
    return re.sub(r"\(.*?\)", "", label).replace("플로라 ", "").replace(" ", "").strip()


def rule_tags(product_name: str, classes: list[str]) -> list[str]:
    """괄호 · '플로라 ' 뺀 이름이 상품명(띄어쓰기 무시)에 있으면 — '하츄핑'은 3종 모두"""
    flat = product_name.replace(" ", "")
    return [c for c in classes if base_name(c) and base_name(c) in flat]


PROMPT = """너는 '더티니핑' 공식 쇼핑몰 상품을 분류해.
[캐릭터 목록] 이 이름만 그대로 써: {classes}
[상품 목록] {items}
각 상품마다:
- characters: 상품명에 분명히 나오는 캐릭터만 (세트면 여러 개). 캐릭터가 없거나 목록에 없는 캐릭터면 [].
- desc: 아이와 부모가 보기 쉬운 한 줄 설명 (25자 안팎, 상품 종류와 특징. 가격 · 과장 · 없는 정보 금지).
JSON 으로만 답해: {{"items":[{{"no":상품번호,"characters":[...],"desc":"..."}}]}}"""


def parse_llm(text: str, nos: set[int], classes: list[str]) -> dict[int, dict]:
    """Gemini 답 검증 — 목록 밖 이름 · 목록 밖 상품은 버림, 설명은 60자까지"""
    try:
        data = json.loads(text)
    except (json.JSONDecodeError, TypeError) as e:
        raise ValueError(f"Gemini 답이 JSON 이 아니에요: {str(e)[:80]}")
    out: dict[int, dict] = {}
    for it in (data.get("items") if isinstance(data, dict) else data) or []:
        try:
            no = int(it.get("no"))
        except (TypeError, ValueError, AttributeError):
            continue
        if no not in nos:
            continue
        chars = list(dict.fromkeys(c for c in (it.get("characters") or []) if c in classes))
        desc = str(it.get("desc") or "").strip()[:60] or None
        out[no] = {"characters": chars, "description": desc}
    return out


def gemini(prompt: str) -> str:
    """Gemini 한 번 부르기 (키는 머리글로 — 주소 · 기록에 남지 않게)
    사용량 폭주(503) · 모델 없음(404)이면 다음 모델, 한도 초과(429)면 이번 회차는 멈춤"""
    last = ""
    for model in [GEMINI_MODEL] + [m for m in GEMINI_BACKUPS if m != GEMINI_MODEL]:
        r = requests.post(f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                          headers={"x-goog-api-key": GEMINI_KEY, "Content-Type": "application/json"}, timeout=180,
                          json={"contents": [{"parts": [{"text": prompt}]}],
                                "generationConfig": {"responseMimeType": "application/json", "temperature": 0}})
        if r.status_code == 200:
            try:
                return r.json()["candidates"][0]["content"]["parts"][0]["text"]
            except (KeyError, IndexError, ValueError) as e:
                raise LlmError(f"Gemini 답 모양이 달라요: {e}")
        last = f"Gemini {model} {r.status_code}: {r.text[:150]}"
        if r.status_code not in (404, 500, 503):
            break
    raise LlmError(last)


LLM = {"error": None, "at": None}                                     # 마지막 Gemini 오류 (상태 화면용)


def tag(rows: list[dict], classes: list[str], llm, batch: int = 40, max_calls: int = 40, pause: float = 4,
        sleep=time.sleep, max_fail: int = 3) -> dict[int, dict]:
    """상품 번호 → {characters, description, tag_source, tagged_at} — Gemini 가 못 한 묶음은 이름 규칙
    한도 초과(429)거나 3번 연속 실패하면 이번 회차는 더 안 부름 (나머지는 다음 확인 때 다시)"""
    at, out = now_iso(), {}
    calls, fails, stop = 0, 0, llm is None
    for i in range(0, len(rows), batch):
        part = rows[i:i + batch]
        if not stop and calls < max_calls:
            if calls:
                sleep(pause)
            calls += 1
            try:
                items = json.dumps([{"no": r["product_no"], "name": r["name"]} for r in part], ensure_ascii=False)
                got = parse_llm(llm(PROMPT.format(classes=json.dumps(classes, ensure_ascii=False), items=items)),
                                {r["product_no"] for r in part}, classes)
                for no, t in got.items():
                    out[no] = {**t, "tag_source": "llm", "tagged_at": at}
                fails = 0
            except (LlmError, ValueError, requests.RequestException) as e:
                fails += 1
                LLM.update(error=f"{type(e).__name__}: {str(e)[:200]}", at=now_iso())
                stop = " 429" in str(e) or "429 " in str(e) or fails >= max_fail
        for r in part:
            out.setdefault(r["product_no"], {"characters": rule_tags(r["name"], classes), "description": None,
                                             "tag_source": "rule", "tagged_at": at})
    return out


# ───────── DB ─────────
class Db:
    def load(self) -> dict[int, dict]:
        out, step = {}, 1000
        while True:
            rows = supa.select(*TABLE, {"select": "product_no,name,active,tag_source", "order": "product_no",
                                        "limit": step, "offset": len(out)})
            out.update({int(r["product_no"]): r for r in rows})
            if len(rows) < step:
                return out

    def save(self, rows: list[dict]) -> None:
        groups: dict[tuple, list] = {}                                    # 한 번에 보내는 줄은 칸 이름이 같아야 함
        for r in rows:
            groups.setdefault(tuple(sorted(r)), []).append(r)
        for group in groups.values():
            for i in range(0, len(group), 300):
                supa.upsert(*TABLE, group[i:i + 300], "product_no")

    def end(self, nos: list[int], now: str) -> None:
        for i in range(0, len(nos), 200):
            supa.update(*TABLE, {"product_no": f"in.({','.join(map(str, nos[i:i + 200]))})"},
                        {"active": False, "ended_at": now})


# ───────── 동기화 ─────────
class Syncer:
    def __init__(self, classes, db=None, fetch=fetch_all, llm="auto", every_min: int = SYNC_MIN,
                 sleep=time.sleep, now=now_iso):
        self.classes, self.db, self.fetch = classes, db or Db(), fetch
        self.llm = (gemini if GEMINI_KEY else None) if llm == "auto" else llm
        self.every, self.sleep, self.now = every_min, sleep, now
        self._lock = threading.Lock()
        self.status = {"every_min": every_min, "llm": GEMINI_MODEL if self.llm else None, "running": False,
                       "last_run": None, "ok": None, "error": None}

    def run_once(self) -> dict:
        if not self._lock.acquire(blocking=False):
            return {**self.status, "error": "이미 확인 중이에요"}
        now = self.now()
        self.status.update(running=True, started=now)
        try:
            classes = self.classes()
            if not classes:
                raise SyncError("캐릭터 목록이 비어 있어요 (추론 서버 /classes)")
            fetched = [normalize(it, now) for it in self.fetch()]
            d = diff(self.db.load(), fetched, llm_on=self.llm is not None)
            tags = tag(d["retag"], classes, self.llm, sleep=self.sleep)
            self.db.save([{**r, **tags[r["product_no"]]} for r in d["retag"]] + d["keep"])
            if d["ended"]:
                self.db.end(d["ended"], now)
            src = [t["tag_source"] for t in tags.values()]
            self.status.update(ok=True, error=None, fetched=len(fetched), new=d["new"], ended=len(d["ended"]),
                               tagged_llm=src.count("llm"), tagged_rule=src.count("rule"), llm_error=LLM["error"])
        except Exception as e:  # 실패 → DB 는 그대로 (마지막 내용으로 계속 추천)
            self.status.update(ok=False, error=f"{type(e).__name__}: {str(e)[:200]}")
        finally:
            self.status.update(running=False, last_run=now)
            self._lock.release()
        return dict(self.status)

    def loop(self, first_delay: int = 30) -> None:
        self.sleep(first_delay)                                           # 추론 서버(캐릭터 목록)가 먼저 켜지도록
        while True:
            try:
                st = self.run_once()
                print(f"[shop] 확인 {st.get('last_run')} ok={st.get('ok')} 받음={st.get('fetched')} 새={st.get('new')} "
                      f"중지={st.get('ended')} llm={st.get('tagged_llm')} 규칙={st.get('tagged_rule')} 오류={st.get('error')}", flush=True)
                wait = self.every * 60 if st.get("ok") and not st.get("error") else min(600, self.every * 60)   # 실패 · 확인 중이면 10분 뒤
            except Exception as e:  # 루프는 절대 멈추지 않게
                print(f"[shop] 루프 오류 {type(e).__name__}: {e}", flush=True)
                wait = 600
            self.status["next_run"] = datetime.fromtimestamp(time.time() + wait, timezone.utc).isoformat(timespec="seconds")
            self.sleep(wait)

    def start(self) -> None:
        threading.Thread(target=self.loop, daemon=True, name="shop-sync").start()


# ───────── 추천 ─────────
def _arr(names: list[str]) -> str:
    return "{" + ",".join('"' + n.replace('"', "") + '"' for n in names) + "}"


MAIN = "하츄핑"                                                       # 모든 시즌 주인공 → 시즌 대체 목록에선 마지막에


def recommend(name: str, season_names: list[str], limit: int = 6, select=None) -> dict:
    """그 티니핑 태그 + 판매 중 + 품절 아님 → 인기순 · 없으면 같은 시즌 친구들 상품 (fallback)
    하츄핑은 어느 시즌에나 있고 상품도 가장 많아서, 친구들 상품이 하나도 없을 때만 씀"""
    sel = select or supa.select
    base = {"select": "product_no,name,price,image_url,description", "active": "is.true", "soldout": "is.false",
            "order": "popularity.desc,registered_at.desc.nullslast", "limit": limit}
    rows, fallback = sel(*TABLE, {**base, "characters": f"cs.{_arr([name])}"}), False
    friends = [n for n in season_names if n != MAIN]
    for group in ([friends] if friends else []) + ([[MAIN]] if MAIN in season_names else []):
        if rows:
            break
        rows, fallback = sel(*TABLE, {**base, "characters": f"ov.{_arr(group)}"}), True
    return {"name": name, "fallback": fallback,
            "items": [{"no": r["product_no"], "name": r["name"], "price": r.get("price"), "image": r.get("image_url"),
                       "url": PRODUCT_URL.format(r["product_no"]), "desc": r.get("description")} for r in rows]}


_cache: dict[str, tuple[float, dict]] = {}


def recommend_cached(name: str, season_names: list[str], ttl: int = 300) -> dict:
    key = f"{name}|{','.join(season_names)}"
    hit = _cache.get(key)
    if hit and time.time() - hit[0] < ttl:
        return hit[1]
    out = recommend(name, season_names)
    _cache[key] = (time.time(), out)
    return out
