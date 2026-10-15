"""교체 기준 3개 + 안전 확인"""
from gate import evaluate
from settings import Settings

CLASSES = ["뽀송핑", "고마핑"]
CFG = Settings()


def result(cur=None, cand=None, n_user_test=30, graded="v001", classes=CLASSES):
    base = {"orig_macro_f1": 97.6, "orig_real_acc": 93.7, "user_acc": 80.0, "direct_precision": 99.9}
    return {"classes": classes, "graded_against": graded, "n": {"user_test": n_user_test},
            "current": {**base, **(cur or {})}, "candidate": {**base, **(cand or {})}}


def test_equal_scores_pass():
    g = evaluate(result(), "v001", CLASSES, CFG)
    assert g["pass"] is True and g["reason"] is None


def test_f1_may_drop_up_to_tolerance():
    assert evaluate(result(cand={"orig_macro_f1": 97.1}), "v001", CLASSES, CFG)["pass"] is True
    g = evaluate(result(cand={"orig_macro_f1": 97.09}), "v001", CLASSES, CFG)
    assert g["pass"] is False and g["rules"]["keep_old"]["ok"] is False
    assert "예전 실력" in g["reason"]


def test_user_accuracy_must_not_drop_when_enough_user_tests():
    g = evaluate(result(cand={"user_acc": 79.9}), "v001", CLASSES, CFG)
    assert g["pass"] is False and g["rules"]["better_for_users"]["basis"] == "user"


def test_few_user_tests_compare_real_photo_accuracy_instead():
    r = result(cand={"user_acc": 10.0, "orig_real_acc": 93.8}, n_user_test=19)
    g = evaluate(r, "v001", CLASSES, CFG)
    assert g["pass"] is True and g["rules"]["better_for_users"]["basis"] == "real"
    r = result(cand={"orig_real_acc": 93.6}, n_user_test=19)
    assert evaluate(r, "v001", CLASSES, CFG)["pass"] is False


def test_direct_answer_precision_floor():
    assert evaluate(result(cand={"direct_precision": 99.5}), "v001", CLASSES, CFG)["pass"] is True
    g = evaluate(result(cand={"direct_precision": 99.49}), "v001", CLASSES, CFG)
    assert g["pass"] is False and "바로 답" in g["reason"]


def test_missing_scores_fail_instead_of_crashing():
    g = evaluate(result(cand={"direct_precision": None, "user_acc": None}), "v001", CLASSES, CFG)
    assert g["pass"] is False
    assert not g["rules"]["direct_precision"]["ok"] and not g["rules"]["better_for_users"]["ok"]


def test_graded_against_old_model_or_different_classes_is_rejected():
    g = evaluate(result(graded="v000"), "v001", CLASSES, CFG)
    assert g["pass"] is False and g["rules"]["graded_against"]["ok"] is False
    g = evaluate(result(classes=["고마핑", "뽀송핑"]), "v001", CLASSES, CFG)
    assert g["pass"] is False and g["rules"]["same_classes"]["ok"] is False
