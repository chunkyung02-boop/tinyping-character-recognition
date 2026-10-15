"""관리자 검토 — '학습 안 한 티니핑' 판정 (도감 68종에 정답이 없는 사진)"""
import pytest

import retrain_data
import review

CLASSES = ["뽀송핑", "고마핑"]


def test_unlearned_saves_optional_name(monkeypatch):
    sent = []
    monkeypatch.setattr(review.supa, "_post", lambda job: sent.append(job))
    review.save("r1", "unlearned", "  새핑  ", CLASSES)
    review.save("r2", "unlearned", None, CLASSES)
    assert [j["rows"][0]["label"] for j in sent] == ["새핑", None]
    assert all(j["rows"][0]["verdict"] == "unlearned" for j in sent)


def test_unlearned_refuses_a_learned_name():
    with pytest.raises(ValueError, match="학습한 캐릭터"):
        review.save("r1", "unlearned", "뽀송핑", CLASSES)


def test_label_still_needs_a_learned_name():
    with pytest.raises(ValueError):
        review.save("r1", "label", "새핑", CLASSES)


def test_unlearned_photos_never_become_training_data(monkeypatch):
    """사용자가 '틀려요 + 학습한 이름'을 골랐어도 관리자가 '학습 안 한 티니핑'이라면 재학습에서 뺌"""
    rows = [{"req_id": "a", "label": "뽀송핑"}, {"req_id": "b", "label": "고마핑"}]

    def fake_select(schema, table, params):
        if table == "training_candidates":
            return rows if params.get("offset", 0) == 0 else []
        assert table == "admin_reviews" and params["verdict"] == "eq.unlearned"
        return [{"req_id": "b"}]

    monkeypatch.setattr(retrain_data.supa, "select", fake_select)
    assert [r["req_id"] for r in retrain_data.fetch_rows()] == ["a"]
