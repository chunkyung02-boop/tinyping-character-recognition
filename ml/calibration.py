"""확신도(confidence) 점검 — "confidence ○% 이상일 때 실제로 몇 % 맞았나"

실행:  python ml/calibration.py
결과:  ml/results/calibration_bins.csv · calibration_threshold.csv · ml/figures/01_확신도_점검.png
test 데이터만 사용 (학습에 안 쓴 사진). 모델은 읽기만 함.
"""
import sys
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import torch
from torch.utils.data import DataLoader

sys.stdout.reconfigure(encoding="utf-8")
plt.rcParams["font.family"] = "Malgun Gothic"
plt.rcParams["axes.unicode_minus"] = False

sys.path.insert(0, str(Path(__file__).resolve().parent))
from extract_embeddings import MODEL_DIR, ImageSet, device  # 학습과 같은 전처리 재사용
from transformers import AutoImageProcessor, AutoModelForImageClassification

ROOT = Path(__file__).resolve().parents[1]
OUT, FIG = ROOT / "ml" / "results", ROOT / "ml" / "figures"
OUT.mkdir(parents=True, exist_ok=True)

meta = pd.read_csv(ROOT / "ml" / "data" / "meta.csv")
test = meta[meta["split"] == "test"].reset_index(drop=True)

proc = AutoImageProcessor.from_pretrained(MODEL_DIR)
model = AutoModelForImageClassification.from_pretrained(MODEL_DIR).to(device).eval()
loader = DataLoader(ImageSet(test["path"], proc), batch_size=32)
probs = []
with torch.no_grad():
    for x in loader:
        probs.append(model(pixel_values=x.to(device)).logits.float().softmax(-1).cpu())
probs = torch.cat(probs).numpy()
conf, pred = probs.max(1), probs.argmax(1)
correct = pred == test["label"].to_numpy()
print(f"test {len(test):,}장 · 정답률 {correct.mean():.4f} · 평균 confidence {conf.mean():.4f}")

# 1) 구간별: confidence 가 이 구간일 때 실제 정답률
edges = [0, .3, .4, .5, .6, .7, .8, .9, 1.0001]
b = pd.cut(conf, edges, right=False, labels=[f"{lo:.0%}~{hi:.0%}".replace("100%", "100%") for lo, hi in zip(edges, edges[1:])])
bins = pd.DataFrame({"구간": b, "정답": correct, "conf": conf}).groupby("구간", observed=True).agg(
    장수=("정답", "size"), 실제정답률=("정답", "mean"), 평균confidence=("conf", "mean")).round(4)
print("\n[구간별] confidence 구간 → 실제 정답률"); print(bins.to_string())

# 2) 기준값별: 이 기준 이상만 답하면 몇 % 답하고, 답한 것 중 몇 % 맞나
rows = [{"기준": t, "답하는비율": (conf >= t).mean(), "답한것_정답률": correct[conf >= t].mean(),
         "거절된것중_정답": correct[conf < t].mean() if (conf < t).any() else np.nan}
        for t in (.3, .4, .5, .6, .7, .8)]
thr = pd.DataFrame(rows).round(4)
print("\n[기준값별]"); print(thr.to_string(index=False))

bins.to_csv(OUT / "calibration_bins.csv", encoding="utf-8-sig")
thr.to_csv(OUT / "calibration_threshold.csv", index=False, encoding="utf-8-sig")

fig, ax = plt.subplots(figsize=(6, 5))
ax.plot([0, 1], [0, 1], "--", c="gray", label="완벽한 보정 (확신도 = 정답률)")
ax.plot(bins["평균confidence"], bins["실제정답률"], "o-", c="#ff5fa2", label="우리 모델")
for (_, r) in bins.iterrows():
    ax.annotate(f"{int(r['장수'])}장", (r["평균confidence"], r["실제정답률"]), textcoords="offset points", xytext=(4, -12), fontsize=8)
ax.set(xlabel="모델이 말한 확신도", ylabel="실제 정답률", xlim=(0, 1), ylim=(0, 1.02), title="확신도 점검 (test)")
ax.legend(loc="lower right"); fig.tight_layout()
fig.savefig(FIG / "01_확신도_점검.png", dpi=300, facecolor="white")
print(f"\n저장 → {OUT} , {FIG / '01_확신도_점검.png'}")
