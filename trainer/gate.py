"""교체 기준 — 같은 시험지로 채점한 두 모델 점수를 보고 새 모델로 바꿀지 정함 (캐글은 채점만, 결정은 여기서)

3개 모두 통과해야 교체
  예전 실력 유지      원본 시험지 macro-F1: 새 ≥ 지금 − f1_tolerance(%p)
  사용자에게 더 나음  사용자 시험 사진이 min_user_test 장 이상이면 사용자 시험 정확도 새 ≥ 지금, 적으면 원본 실사 정확도 새 ≥ 지금
  바로 답할 때        '확실한 답만' 정확도 ≥ direct_min(%)
안전 확인: 캐릭터 목록·순서가 같을 것 · 지금 서비스 중인 버전과 비교한 결과일 것
"""
from settings import Settings

EPS = 1e-9


def _ge(a, b) -> bool:
    """a ≥ b (점수가 없으면 통과 못 함)"""
    return a is not None and b is not None and a + EPS >= b


LABELS = {
    "same_classes": "캐릭터 목록이 지금 모델과 달라요",
    "graded_against": "지금 서비스 모델이 아닌 모델과 비교했어요",
    "keep_old": "예전 실력이 떨어졌어요 (원본 시험지 macro-F1)",
    "better_for_users": "사용자 사진에서 더 나아지지 않았어요",
    "direct_precision": "바로 답할 때 정확도가 기준보다 낮아요",
}


def evaluate(result: dict, serving_version: str | None, classes: list[str], cfg: Settings) -> dict:
    cur, new = result["current"], result["candidate"]
    n_user_test = int(result.get("n", {}).get("user_test", 0))
    basis = "user" if n_user_test >= cfg.min_user_test else "real"
    key = "user_acc" if basis == "user" else "orig_real_acc"
    rules = {
        "same_classes": {"ok": list(result.get("classes") or []) == list(classes)},
        "graded_against": {"ok": result.get("graded_against") == serving_version,
                           "graded": result.get("graded_against"), "serving": serving_version},
        "keep_old": {"ok": _ge(new["orig_macro_f1"], cur["orig_macro_f1"] - cfg.f1_tolerance),
                     "current": cur["orig_macro_f1"], "candidate": new["orig_macro_f1"],
                     "need": f"≥ {cur['orig_macro_f1'] - cfg.f1_tolerance:.2f}"},
        "better_for_users": {"ok": _ge(new.get(key), cur.get(key)),
                             "basis": basis, "current": cur.get(key), "candidate": new.get(key),
                             "need": f"≥ {cur.get(key)}", "user_test": n_user_test},
        "direct_precision": {"ok": _ge(new.get("direct_precision"), cfg.direct_min),
                             "candidate": new.get("direct_precision"), "need": f"≥ {cfg.direct_min}"},
    }
    failed = [LABELS[k] for k, v in rules.items() if not v["ok"]]
    return {"pass": not failed, "rules": rules, "reason": " · ".join(failed) or None}
