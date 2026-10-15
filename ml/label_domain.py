"""Step 1-b — 애니/실사 라벨 정밀화

제로샷(글로 물어보기)만으로는 경계가 흐릿해서(3D CG 애니 vs 장난감 사진),
확신이 높은 사진만 정답으로 삼아 작은 판별기(로지스틱 회귀)를 학습시켜 전체를 다시 분류합니다.

실행:  python ml/label_domain.py
결과:  ml/data/meta.csv 의 domain 갱신 + ml/figures/00_도메인_판정확인.png
"""
from __future__ import annotations

import sys
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from PIL import Image
from sklearn.linear_model import LogisticRegression
from sklearn.model_selection import cross_val_score

sys.stdout.reconfigure(encoding="utf-8")
plt.rcParams["font.family"] = "Malgun Gothic"
plt.rcParams["axes.unicode_minus"] = False

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "ml" / "data"
FIG = ROOT / "ml" / "figures"
FIG.mkdir(parents=True, exist_ok=True)

CONF_RATIO = 0.2          # 상·하위 20%를 "확실한 예시"로 사용

meta = pd.read_csv(DATA / "meta.csv")
emb = np.load(DATA / "embeddings.npy")
margin = meta["domain_margin"].to_numpy()

# 1) 제로샷 결과 중 확신이 높은 사진만 정답으로 사용
hi = np.quantile(margin, 1 - CONF_RATIO)
lo = np.quantile(margin, CONF_RATIO)
seed_idx = np.where((margin >= hi) | (margin <= lo))[0]
seed_y = (margin[seed_idx] >= hi).astype(int)        # 1 = 애니, 0 = 실사
print(f"확실한 예시 {len(seed_idx):,}장 (애니 {seed_y.sum():,} / 실사 {(1 - seed_y).sum():,})")

# 2) 그 예시로 판별기 학습 → 전체 다시 분류
clf = LogisticRegression(max_iter=2000, C=1.0, class_weight="balanced")
cv = cross_val_score(clf, emb[seed_idx], seed_y, cv=5, scoring="accuracy")
print(f"판별기 교차검증 정확도: {cv.mean():.3f} (±{cv.std():.3f})")
clf.fit(emb[seed_idx], seed_y)

prob_anime = clf.predict_proba(emb)[:, 1]
meta["domain"] = np.where(prob_anime >= 0.5, "애니", "실사")
meta["domain_prob"] = prob_anime.round(4)
meta.to_csv(DATA / "meta.csv", index=False, encoding="utf-8-sig")

print("\n도메인 최종 분포")
print(meta["domain"].value_counts().to_frame("장수").assign(
    비율=lambda d: (d["장수"] / len(meta) * 100).round(1).astype(str) + "%"))
print("\n시즌별"); print(pd.crosstab(meta["season"], meta["domain"]))
print(f"\n애매한 사진(확률 0.4~0.6): {((prob_anime > 0.4) & (prob_anime < 0.6)).sum():,}장")

# 3) 눈으로 확인할 이미지 시트
groups = [
    ("애니 판정 (확신 높음)", meta.nlargest(8, "domain_prob")),
    ("실사 판정 (확신 높음)", meta.nsmallest(8, "domain_prob")),
    ("경계 (확률 0.5 근처)", meta.reindex((meta["domain_prob"] - 0.5).abs().nsmallest(8).index)),
]
fig, axes = plt.subplots(3, 8, figsize=(20, 8))
for row, (title, g) in zip(axes, groups):
    for ax, (_, r) in zip(row, g.iterrows()):
        ax.imshow(Image.open(r["path"]).convert("RGB"))
        ax.axis("off")
        ax.set_title(f"{r['char']}\n{r['domain']} ({r['domain_prob']:.2f})", fontsize=8)
    row[0].text(-0.1, 0.5, title, transform=row[0].transAxes, rotation=90,
                va="center", ha="right", fontsize=11)
fig.suptitle("애니/실사 자동 구분 결과 — 판별기 학습 후", fontsize=15)
fig.tight_layout()
fig.savefig(FIG / "00_도메인_판정확인.png", dpi=110, bbox_inches="tight", facecolor="white")
print(f"\n확인용 이미지 저장 → {FIG / '00_도메인_판정확인.png'}")
