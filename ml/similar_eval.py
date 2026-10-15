"""Step 6 — 비슷한 핑 추천 평가 (Precision@3)

1) ml/results/similar_answer_template.csv 의 정답1~3 칸을 팀이 직접 채움 (모르면 비워둠)
2) python ml/similar_eval.py → 캐릭터별 적중 수 + 평균 Precision@3
   Precision@3 = 모델 Top3 중 사람이 고른 정답과 겹친 수 ÷ 3
"""
import json
import sys
from pathlib import Path

import pandas as pd

sys.stdout.reconfigure(encoding="utf-8")
RES = Path(__file__).resolve().parents[1] / "ml" / "results"


def precision_at_3(answer_csv=RES / "similar_answer_template.csv", pred_json=RES / "similar_top3.json") -> pd.DataFrame:
    pred = {t["character"]: [s["name"] for s in t["similar_top3"]]
            for t in json.loads(Path(pred_json).read_text(encoding="utf-8"))}
    ans = pd.read_csv(answer_csv).fillna("")
    rows = []
    for _, r in ans.iterrows():
        gold = {str(r[f"정답{i}"]).strip() for i in (1, 2, 3)} - {""}
        if not gold:
            continue
        top = pred[r["캐릭터"]]
        hits = len(gold & set(top))
        rows.append({"캐릭터": r["캐릭터"], "사람정답": ", ".join(sorted(gold)), "모델Top3": ", ".join(top),
                     "적중": hits, "P@3": round(hits / 3, 3)})
    return pd.DataFrame(rows)


if __name__ == "__main__":
    df = precision_at_3()
    if df.empty:
        print("정답표가 비어 있어요. similar_answer_template.csv 의 정답1~3 칸을 먼저 채워주세요.")
    else:
        print(df.to_string(index=False))
        print(f"\n평가 캐릭터 {len(df)}종 · 평균 Precision@3 = {df['P@3'].mean():.3f}")
        df.to_csv(RES / "similar_eval_result.csv", index=False, encoding="utf-8-sig")
