"""티니핑 샵 상품 — 정리 · 비교(판매 중지) · 태그(규칙 · Gemini 검증) · 동기화 · 추천"""
import json

import pytest

import shop

CLASSES = ["뽀송핑", "하츄핑(4기)", "하츄핑(5기)", "플로라 하츄핑", "오로라핑", "얌얌핑"]
NOW = "2026-09-28T12:00:00+00:00"


def item(no, name, **kw):
    return {"productNo": no, "productName": name, "salePrice": 16000.0, "immediateDiscountAmt": 0,
            "listImageUrls": ["//cdn.example/a.jpg"], "saleStatusType": "ONSALE", "isSoldOut": False,
            "saleCnt": 3, "totalReviewCount": 2, "likeCount": 1, "registerYmdt": "2026-09-23 17:45:37", **kw}


# ── 정리 ──
def test_normalize_makes_https_image_kst_time_and_discounted_price():
    r = shop.normalize(item(7, " 뽀송핑 인형 ", immediateDiscountAmt=1000.0), NOW)
    assert r["product_no"] == 7 and r["name"] == "뽀송핑 인형" and r["price"] == 15000
    assert r["image_url"] == "https://cdn.example/a.jpg" and r["popularity"] == 6
    assert r["registered_at"] == "2026-09-23T17:45:37+09:00" and r["active"] is True and r["last_seen"] == NOW


# ── 이름 규칙 ──
def test_rule_tags_ignore_spaces_and_hachuping_gets_all_three():
    assert shop.rule_tags("슈팅스타 뽀 송핑 피규어", CLASSES) == ["뽀송핑"]
    assert set(shop.rule_tags("하츄핑 키링", CLASSES)) == {"하츄핑(4기)", "하츄핑(5기)", "플로라 하츄핑"}
    assert shop.rule_tags("마이핑 가방 세트", CLASSES) == []


# ── 비교 ──
def test_diff_finds_new_changed_and_ended_products():
    existing = {1: {"name": "뽀송핑 인형", "active": True, "tag_source": "llm"},
                2: {"name": "옛 이름", "active": True, "tag_source": "llm"},
                3: {"name": "사라진 상품", "active": True, "tag_source": "llm"},
                4: {"name": "이미 끝난 상품", "active": False, "tag_source": "llm"}}
    fetched = [shop.normalize(item(1, "뽀송핑 인형"), NOW), shop.normalize(item(2, "새 이름"), NOW),
               shop.normalize(item(5, "오로라핑 원피스"), NOW)]
    d = shop.diff(existing, fetched, llm_on=True, min_keep=0.5)
    assert sorted(r["product_no"] for r in d["retag"]) == [2, 5]
    assert [r["product_no"] for r in d["keep"]] == [1]
    assert d["ended"] == [3] and d["new"] == 1


def test_rule_tags_are_redone_by_llm_only_when_llm_is_on():
    existing = {1: {"name": "뽀송핑 인형", "active": True, "tag_source": "rule"}}
    fetched = [shop.normalize(item(1, "뽀송핑 인형"), NOW)]
    assert len(shop.diff(existing, fetched, llm_on=True)["retag"]) == 1
    assert len(shop.diff(existing, fetched, llm_on=False)["retag"]) == 0


def test_diff_refuses_when_the_shop_suddenly_returns_too_few():
    """창구 오류로 거의 빈 목록이 오면 전부 '판매 중지'로 만들지 않음"""
    existing = {i: {"name": f"p{i}", "active": True, "tag_source": "llm"} for i in range(100)}
    with pytest.raises(shop.SyncError, match="절반"):
        shop.diff(existing, [shop.normalize(item(1, "p1"), NOW)], llm_on=True)


# ── Gemini 답 검증 ──
def test_parse_llm_drops_unknown_names_and_products():
    text = json.dumps({"items": [
        {"no": 1, "characters": ["뽀송핑", "피카츄", "뽀송핑"], "desc": "폭신한 28cm 봉제인형" + "!" * 80},
        {"no": 999, "characters": ["오로라핑"], "desc": "목록에 없는 상품"},
        {"no": "2", "characters": [], "desc": ""}]}, ensure_ascii=False)
    out = shop.parse_llm(text, {1, 2}, CLASSES)
    assert out[1]["characters"] == ["뽀송핑"] and len(out[1]["description"]) == 60
    assert out[2] == {"characters": [], "description": None} and 999 not in out


def test_parse_llm_broken_json_raises():
    with pytest.raises(ValueError):
        shop.parse_llm("미안해요 JSON 이 아니에요", {1}, CLASSES)


def test_tag_uses_llm_then_falls_back_to_rules_when_it_fails():
    rows = [shop.normalize(item(1, "뽀송핑 인형"), NOW), shop.normalize(item(2, "오로라핑 원피스"), NOW)]
    calls = []

    def llm(prompt):
        calls.append(prompt)
        raise shop.LlmError("429 한도 초과")

    tags = shop.tag(rows, CLASSES, llm, batch=1, pause=0, sleep=lambda s: None)
    assert tags[1]["tag_source"] == "rule" and tags[1]["characters"] == ["뽀송핑"]
    assert tags[2]["characters"] == ["오로라핑"] and len(calls) == 1   # 한도 초과면 그 회차는 더 안 부름

    ok = lambda prompt: json.dumps({"items": [{"no": 1, "characters": ["뽀송핑"], "desc": "폭신한 인형"},
                                              {"no": 2, "characters": ["오로라핑"], "desc": "원피스"}]}, ensure_ascii=False)
    tags = shop.tag(rows, CLASSES, ok, batch=40, pause=0, sleep=lambda s: None)
    assert tags[1] == {"characters": ["뽀송핑"], "description": "폭신한 인형", "tag_source": "llm", "tagged_at": tags[1]["tagged_at"]}


# ── 동기화 한 번 ──
class FakeDb:
    def __init__(self, existing):
        self.existing, self.saved, self.ended = existing, [], []

    def load(self):
        return self.existing

    def save(self, rows):
        self.saved += rows

    def end(self, nos, now):
        self.ended += nos


def test_sync_once_saves_tags_and_ends_missing():
    db = FakeDb({9: {"name": "사라진 상품", "active": True, "tag_source": "llm"}})
    s = shop.Syncer(lambda: CLASSES, db=db, fetch=lambda: [item(1, "뽀송핑 인형")], llm=None,
                    sleep=lambda s: None, now=lambda: NOW)
    st = s.run_once()
    assert st["ok"] and st["fetched"] == 1 and st["new"] == 1 and st["ended"] == 1 and st["tagged_rule"] == 1
    saved = db.saved[0]
    assert saved["product_no"] == 1 and saved["characters"] == ["뽀송핑"] and saved["tag_source"] == "rule"
    assert db.ended == [9]


def test_sync_failure_keeps_db_and_reports():
    db = FakeDb({})

    def boom():
        raise RuntimeError("창구 응답 없음")

    st = shop.Syncer(lambda: CLASSES, db=db, fetch=boom, llm=None, sleep=lambda s: None, now=lambda: NOW).run_once()
    assert st["ok"] is False and "창구 응답 없음" in st["error"] and db.saved == [] and db.ended == []


# ── 추천 ──
def test_recommend_uses_character_then_season_fallback():
    calls = []

    def select(schema, table, params):
        calls.append(params)
        if params["characters"] == 'cs.{"얌얌핑"}':
            return []
        return [{"product_no": 5, "name": "꾸래핑 인형", "price": 20000, "image_url": "https://x/5.jpg", "description": "인형"}]

    r = shop.recommend("얌얌핑", ["꾸래핑", "하츄핑", "간호핑"], select=select)
    assert r["fallback"] is True and r["items"][0]["url"] == "https://theteenieping.com/products/5"
    assert calls[1]["characters"] == 'ov.{"꾸래핑","간호핑"}'                 # 하츄핑은 빼고 친구들 먼저
    assert calls[0]["active"] == "is.true" and calls[0]["soldout"] == "is.false"


def test_recommend_uses_hachuping_only_when_friends_have_nothing():
    calls = []

    def select(schema, table, params):
        calls.append(params["characters"])
        return [{"product_no": 1, "name": "하츄핑 인형", "price": 1, "image_url": None}] if "하츄핑" in params["characters"] else []

    r = shop.recommend("얌얌핑", ["간호핑", "하츄핑"], select=select)
    assert calls == ['cs.{"얌얌핑"}', 'ov.{"간호핑"}', 'ov.{"하츄핑"}'] and r["items"][0]["name"] == "하츄핑 인형"


# ── WAS 창구 ──
def test_products_endpoint_rejects_unknown_names_and_ops_needs_token(monkeypatch):
    import os
    os.environ.setdefault("OPS_TOKEN", "o-test")
    from fastapi.testclient import TestClient
    import was
    dex = [{"db_id": 401, "name": "하츄핑", "label": "하츄핑(4기)", "season": 4},
           {"db_id": 402, "name": "포실핑", "label": "포실핑", "season": 4},
           {"db_id": 602, "name": "사뿐핑", "label": None, "season": 6}]
    monkeypatch.setattr(was.chars, "dex", lambda: dex)
    monkeypatch.setattr(was.supa, "enabled", True)
    seen = []
    monkeypatch.setattr(was.shop, "recommend_cached", lambda name, same: seen.append((name, same)) or {"name": name, "items": [], "fallback": False})
    c = TestClient(was.app)
    assert c.get("/api/products", params={"name": "피카츄"}).status_code == 400
    assert c.get("/api/products", params={"name": "하츄핑(4기)"}).json()["season"] == 4     # 모델 이름 → DB 이름
    assert c.get("/api/products", params={"name": "사뿐핑"}).status_code == 200            # 학습 안 한 6기도
    assert seen == [("하츄핑", ["포실핑"]), ("사뿐핑", [])]
    assert c.get("/api/ops/shop").status_code == 403 and c.post("/api/ops/shop/sync").status_code == 403


def test_gemini_moves_to_backup_model_when_busy(monkeypatch):
    class R:
        def __init__(self, code, body):
            self.status_code, self.text, self._b = code, json.dumps(body), body

        def json(self):
            return self._b

    tried = []

    def post(url, **kw):
        tried.append(url.split("/models/")[1].split(":")[0])
        if len(tried) == 1:
            return R(503, {"error": "high demand"})
        return R(200, {"candidates": [{"content": {"parts": [{"text": "{}"}]}}]})

    monkeypatch.setattr(shop.requests, "post", post)
    assert shop.gemini("hi") == "{}" and tried == [shop.GEMINI_MODEL, shop.GEMINI_BACKUPS[0]]

    tried.clear()
    monkeypatch.setattr(shop.requests, "post", lambda url, **kw: tried.append(1) or R(429, {"error": "quota"}))
    with pytest.raises(shop.LlmError, match="429"):
        shop.gemini("hi")
    assert len(tried) == 1                                              # 한도 초과면 다른 모델로 안 넘어감


def test_one_bad_batch_does_not_stop_the_rest():
    rows = [shop.normalize(item(n, f"뽀송핑 상품 {n}"), NOW) for n in (1, 2, 3)]
    answers = iter(["깨진 답", json.dumps({"items": [{"no": 2, "characters": ["뽀송핑"], "desc": "좋아요"}]}),
                    json.dumps({"items": [{"no": 3, "characters": ["뽀송핑"], "desc": "좋아요"}]})])
    tags = shop.tag(rows, CLASSES, lambda p: next(answers), batch=1, pause=0, sleep=lambda s: None)
    assert [tags[n]["tag_source"] for n in (1, 2, 3)] == ["rule", "llm", "llm"]


def test_loop_keeps_going_after_busy_or_error():
    """확인 중(잠금)이었거나 오류가 나도 루프는 계속 — 10분 뒤 다시"""
    waits, runs = [], []

    class Stop(Exception):
        pass

    s = shop.Syncer(lambda: CLASSES, db=FakeDb({}), fetch=lambda: [], llm=None, now=lambda: NOW)
    answers = iter([{"ok": None, "error": "이미 확인 중이에요"}, RuntimeError("boom"), {"ok": True, "error": None}])

    def run_once():
        a = next(answers)
        runs.append(a)
        if isinstance(a, Exception):
            raise a
        return a

    def sleep(sec):
        waits.append(sec)
        if len(waits) > 3:
            raise Stop

    s.run_once, s.sleep = run_once, sleep
    with pytest.raises(Stop):
        s.loop(first_delay=0)
    assert len(runs) == 3 and waits == [0, 600, 600, 3600] and s.status["next_run"]
