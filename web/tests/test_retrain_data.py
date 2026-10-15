"""재학습 재료 필터 시험 — DB 없이 순수 함수만"""
import retrain_data as rd

CLASSES = ["하츄핑(4기)", "하츄핑(5기)", "플로라 하츄핑", "뽀송핑", "고마핑"]


def row(req, label, user="u1", sha1=None, at="2026-09-28T01:00:00+00:00"):
    return {"req_id": req, "created_at": at, "path": f"2026/09/28/{req}.jpg", "label": label,
            "user_id": user, "sha1": sha1 or f"sha-{req}"}


# ── 이름 맞추기 ──
def test_exact_and_space_insensitive():
    assert rd.match_name("뽀송핑", CLASSES) == "뽀송핑"
    assert rd.match_name(" 뽀송 핑 ", CLASSES) == "뽀송핑"
    assert rd.match_name("플로라하츄핑", CLASSES) == "플로라 하츄핑"
    assert rd.match_name("하츄핑 4기", CLASSES) == "하츄핑(4기)"


def test_missing_ping_suffix_is_added():
    assert rd.match_name("고마", CLASSES) == "고마핑"


def test_ambiguous_or_unknown_is_rejected():
    assert rd.match_name("하츄핑", CLASSES) is None      # 4기 · 5기 · 플로라 중 무엇인지 모름
    assert rd.match_name("피카츄", CLASSES) is None
    assert rd.match_name("", CLASSES) is None
    assert rd.match_name(None, CLASSES) is None


# ── 필터 4가지 ──
def test_unknown_names_are_counted_as_new_names():
    out = rd.select([row("a", "피카츄"), row("b", "피카츄 "), row("c", "뽀송핑")], CLASSES)
    assert [i["req_id"] for i in out["items"]] == ["c"]
    assert out["dropped"]["unknown_name"] == 2
    assert out["new_names"] == {"피카츄": 2}


def test_conflicting_labels_on_same_photo_drop_all():
    rows = [row("a", "뽀송핑", sha1="same"), row("b", "고마핑", user="u2", sha1="same"), row("c", "뽀송핑")]
    out = rd.select(rows, CLASSES)
    assert [i["req_id"] for i in out["items"]] == ["c"]
    assert out["dropped"]["conflict"] == 2


def test_duplicate_photo_keeps_earliest():
    rows = [row("late", "뽀송핑", sha1="x", at="2026-09-28T05:00:00+00:00"),
            row("early", "뽀송 핑", sha1="x", at="2026-09-28T01:00:00+00:00")]
    out = rd.select(rows, CLASSES)
    assert [i["req_id"] for i in out["items"]] == ["early"]
    assert out["items"][0]["label"] == "뽀송핑"
    assert out["dropped"]["duplicate"] == 1


def test_daily_cap_per_user_per_kst_day():
    # 한국 시간 9/28 하루에 25장 → 20장만. 9/28 15:00 UTC = 9/29 00:00 KST → 다른 날
    rows = [row(f"p{n:02d}", "뽀송핑", at=f"2026-09-28T{n % 10:02d}:{n:02d}:00+00:00") for n in range(25)]
    rows.append(row("next-day", "뽀송핑", at="2026-09-28T15:00:00+00:00"))
    rows.append(row("other-user", "뽀송핑", user="u2"))
    out = rd.select(rows, CLASSES, daily_cap=20)
    ids = {i["req_id"] for i in out["items"]}
    assert out["dropped"]["daily_cap"] == 5
    assert "next-day" in ids and "other-user" in ids
    assert len(ids) == 22


# ── 시험용 나누기 ──
def test_split_is_deterministic_and_about_20_percent():
    keys = [f"{n:040x}" for n in range(2000)]
    first = [rd.split_of(k, 0.2) for k in keys]
    assert first == [rd.split_of(k, 0.2) for k in keys]
    assert 0.16 < first.count("test") / len(keys) < 0.24


def test_items_carry_split_and_new_count():
    rows = [row("old", "뽀송핑", at="2026-09-27T01:00:00+00:00"), row("new", "고마핑", at="2026-09-28T09:00:00+00:00")]
    out = rd.select(rows, CLASSES, since="2026-09-28T00:00:00+00:00")
    assert {i["split"] for i in out["items"]} <= {"train", "test"}
    assert out["counts"]["new"] == 1
    assert out["counts"]["kept"] == 2
    assert out["counts"]["train"] + out["counts"]["test"] == 2
