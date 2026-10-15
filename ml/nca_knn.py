"""Step 2~7 — NCA + kNN 비교 · 새 캐릭터 일반화 · 비슷한 티니핑 Top3 · 발표용 그림

실행:  python ml/nca_knn.py        (먼저 python ml/extract_features.py 1회)
입력:  ml/data/meta.csv · emb_ft.npy(파인튜닝 특징) · emb_base.npy(원본 SigLIP2 특징)
결과:  ml/results/  compare_knn.csv · unseen_groupkfold.csv · similar_top3.json/csv · similar_answer_template.csv
       ml/figures/  02_방식비교 · 03_tSNE_원본vsNCA · 04_비슷한핑_Top3 · 05_새캐릭터_일반화 (300dpi)
       ml/models/   nca64.joblib (추천 함수가 불러 씀)
"""
from __future__ import annotations

import json
import sys
import time
import warnings
from pathlib import Path

import joblib
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from PIL import Image
from sklearn.decomposition import PCA
from sklearn.discriminant_analysis import LinearDiscriminantAnalysis
from sklearn.exceptions import ConvergenceWarning
from sklearn.manifold import TSNE
from sklearn.metrics import accuracy_score, f1_score, silhouette_score
from sklearn.model_selection import GroupKFold
from sklearn.neighbors import KNeighborsClassifier, NeighborhoodComponentsAnalysis

sys.stdout.reconfigure(encoding="utf-8")
warnings.filterwarnings("ignore", category=ConvergenceWarning)
plt.rcParams.update({
    "font.family": "Malgun Gothic", "axes.unicode_minus": False, "font.size": 14,
    "axes.titlesize": 20, "axes.labelsize": 15, "axes.spines.top": False, "axes.spines.right": False,
})

ROOT = Path(__file__).resolve().parents[1]
DATA, OUT, FIG, MDL = (ROOT / "ml" / d for d in ("data", "results", "figures", "models"))
for d in (OUT, FIG, MDL):
    d.mkdir(parents=True, exist_ok=True)

SEED, NCA_ITER, NCA_TOL, DPI = 42, 300, 1e-8, 300
# "NCA" = sklearn 기본값(init=auto) → 67종이면 LDA 좌표에서 출발해 추가 학습 / "순수 NCA" = PCA 좌표에서 출발
COLORS = {"원본 768": "#FFC2DD", "PCA 64": "#FF8DC0", "순수 NCA 64": "#E0C8FF", "LDA 64": "#B388FF", "NCA 64": "#FF4F9A"}
SHOW = {"NCA 64": "LDA→NCA 64"}
INK = "#3A2340"
GRID_CHARS = ["하츄핑(4기)", "플로라 하츄핑", "포실핑", "꾸래핑", "빛나핑", "딩동핑"]

meta = pd.read_csv(DATA / "meta.csv")
names = pd.read_csv(DATA / "class_names.csv")["char"].tolist()
C = len(names)
y = meta["label"].to_numpy()
dom = meta["domain"].to_numpy()
season = meta.groupby("label")["season"].first().reindex(range(C)).tolist()
fit = meta["split"].isin(["train", "val"]).to_numpy()   # DL 학습에 쓴 사진
test = (meta["split"] == "test").to_numpy()              # DL도 ML도 안 본 사진
EMB = np.load(DATA / "emb_ft.npy")
BASE = np.load(DATA / "emb_base.npy")


def l2(z: np.ndarray) -> np.ndarray:
    return z / (np.linalg.norm(z, axis=1, keepdims=True) + 1e-12)


def project(kind: str, dim: int, X_fit, y_fit, *Xs):
    """변환기(PCA/LDA/NCA)를 X_fit으로 학습 → 각 X를 변환 후 L2 정규화. 원본이면 그대로."""
    r = None
    if kind == "PCA":
        r = PCA(dim, random_state=SEED).fit(X_fit)
    elif kind == "LDA":
        r = LinearDiscriminantAnalysis(n_components=dim).fit(X_fit, y_fit)
    elif kind in ("NCA", "NCA-PCA"):
        r = NeighborhoodComponentsAnalysis(dim, init="pca" if kind == "NCA-PCA" else "auto", random_state=SEED,
                                           max_iter=NCA_ITER, tol=NCA_TOL).fit(X_fit, y_fit)
    return [l2(r.transform(x) if r else x) for x in Xs], r


def knn(Zg, yg, Zq, k: int):
    return KNeighborsClassifier(k, metric="cosine").fit(Zg, yg).predict(Zq)


def score(yt, yp):
    return round(accuracy_score(yt, yp) * 100, 2), round(f1_score(yt, yp, average="macro") * 100, 2)


# ───────────────────────── Step 2. 분할 ─────────────────────────
print(f"[Step 2] DL과 같은 분할 사용 — 학습 {fit.sum():,}장(train+val) / 평가 {test.sum():,}장(test) / {C}종")

# ───────────────────── Step 3. 원본 vs PCA vs NCA ─────────────────────
METHODS = [("원본 768", "원본", 768), ("PCA 32", "PCA", 32), ("PCA 64", "PCA", 64), ("LDA 64", "LDA", 64),
           ("순수 NCA 64", "NCA-PCA", 64), ("NCA 32", "NCA", 32), ("NCA 64", "NCA", 64)]
ORDER = [lab for lab, _, _ in METHODS]
te_dom = dom[test]
rows, Z, preds = [], {}, {}
for lab, kind, dim in METHODS:
    t0 = time.time()
    (Zf, Zt), r = project(kind, dim, EMB[fit], y[fit], EMB[fit], EMB[test])
    sec = round(time.time() - t0, 1)
    Z[lab] = (Zf, Zt, r)
    for k in (1, 5):
        p = preds[(lab, k)] = knn(Zf, y[fit], Zt, k)
        for scope, m in (("전체", np.ones(len(p), bool)), ("애니", te_dom == "애니"), ("실사", te_dom == "실사")):
            acc, f1 = score(y[test][m], p[m])
            rows.append({"방식": lab, "k": k, "범위": scope, "장수": int(m.sum()),
                         "정확도": acc, "macro_F1": f1, "학습초": sec})
cmp = pd.DataFrame(rows)
cmp.to_csv(OUT / "compare_knn.csv", index=False, encoding="utf-8-sig")
print(f"\n[Step 3] kNN 정확도(%) — 학습 {fit.sum():,}장 전부 사용 / NCA 반복 횟수: "
      + ", ".join(f"{k} {v[2].n_iter_}회" for k, v in Z.items() if hasattr(v[2], "n_iter_")))
print(cmp.pivot_table(index="방식", columns=["k", "범위"], values="정확도").reindex(ORDER).to_string())

# ───────────────── Step 4. 새 캐릭터 일반화 (캐릭터 단위 GroupKFold) ─────────────────
urows = []
for tag, X in (("원본 SigLIP2", BASE), ("파인튜닝(참고)", EMB)):
    gkf = GroupKFold(n_splits=5, shuffle=True, random_state=SEED)
    for fold, (tr, te) in enumerate(gkf.split(X, y, groups=y), 1):
        gal, qry = te[fit[te]], te[test[te]]          # 새 캐릭터: 학습용 사진=갤러리, 평가용 사진=질문
        for lab, kind, dim in (("원본 768", "원본", 768), ("PCA 64", "PCA", 64), ("순수 NCA 64", "NCA-PCA", 64)):
            (Zg, Zq), _ = project(kind, dim, X[tr], y[tr], X[gal], X[qry])
            for k in (1, 5):
                acc, f1 = score(y[qry], knn(Zg, y[gal], Zq, k))
                urows.append({"특징": tag, "fold": fold, "방식": lab, "k": k,
                              "새캐릭터수": len(np.unique(y[te])), "정확도": acc, "macro_F1": f1})
    print(f"  GroupKFold 완료: {tag}")
uns = pd.DataFrame(urows)
uns.to_csv(OUT / "unseen_groupkfold.csv", index=False, encoding="utf-8-sig")
usum = uns.groupby(["특징", "방식", "k"])["정확도"].agg(["mean", "std"]).round(2)
print("\n[Step 4] 처음 보는 캐릭터 kNN 정확도(%) — 5-Fold 평균±표준편차")
print(usum.to_string())

# ───────────────────── Step 5. 비슷한 티니핑 Top3 ─────────────────────
nca = Z["NCA 64"][2]
Z_all = l2(nca.transform(EMB))
cent = l2(np.stack([Z_all[y == c].mean(0) for c in range(C)]))
D = 1 - cent @ cent.T
top3 = []
for c in range(C):
    near = [j for j in np.argsort(D[c]) if j != c][:3]
    top3.append({"character": names[c], "season": season[c],
                 "similar_top3": [{"name": names[j], "distance": round(float(D[c, j]), 4)} for j in near]})
(OUT / "similar_top3.json").write_text(json.dumps(top3, ensure_ascii=False, indent=2), encoding="utf-8")
pd.DataFrame([{"캐릭터": t["character"], "시즌": t["season"],
               **{f"{i + 1}위": s["name"] for i, s in enumerate(t["similar_top3"])},
               **{f"거리{i + 1}": s["distance"] for i, s in enumerate(t["similar_top3"])}} for t in top3]
             ).to_csv(OUT / "similar_top3.csv", index=False, encoding="utf-8-sig")
joblib.dump({"nca": nca, "centroids": cent, "class_names": names,
             "gallery_z": Z["NCA 64"][0].astype(np.float32), "gallery_y": y[fit],   # kNN 두 번째 의견용
             "feature": "파인튜닝 SigLIP2 패치토큰 평균 768차원 → L2", "fit_split": "train+val"}, MDL / "nca64.joblib")
print(f"\n[Step 5] Top3 저장 · 모델 저장 → {MDL / 'nca64.joblib'}")
for t in top3:
    if t["character"] in GRID_CHARS:
        print(f"  {t['character']:<8} → " + ", ".join(f"{s['name']}({s['distance']:.2f})" for s in t["similar_top3"]))

# ───────────────────── Step 6. 정답표 템플릿 ─────────────────────
tpl = OUT / "similar_answer_template.csv"
if not tpl.exists():   # 팀이 채운 표를 덮어쓰지 않음
    pd.DataFrame({"캐릭터": names, "시즌": season, "정답1": "", "정답2": "", "정답3": ""}
                 ).to_csv(tpl, index=False, encoding="utf-8-sig")
print(f"\n[Step 6] 정답표 템플릿 → {tpl.name} (채운 뒤 python ml/similar_eval.py)")

# ───────────────────────── Step 7. 그림 ─────────────────────────
MAIN = ["원본 768", "PCA 64", "순수 NCA 64", "LDA 64", "NCA 64"]

# 02. 방식 비교 막대
sub = cmp[cmp["k"] == 5].set_index(["방식", "범위"])
scopes = ["전체", "애니", "실사"]
fig, ax = plt.subplots(figsize=(14, 6.5))
x, w = np.arange(len(scopes)), 0.16
lo = np.floor(sub.loc[MAIN, "정확도"].min() / 5) * 5 - 5
for i, mth in enumerate(MAIN):
    vals = [sub.loc[(mth, s), "정확도"] for s in scopes]
    bars = ax.bar(x + (i - 2) * w, vals, w, color=COLORS[mth], label=SHOW.get(mth, mth), edgecolor="white")
    for b, v in zip(bars, vals):
        ax.text(b.get_x() + b.get_width() / 2, v + 0.25, f"{v:.1f}", ha="center", va="bottom", fontsize=11,
                color=INK, fontweight="bold" if mth == "NCA 64" else "normal")
ax.set_xticks(x, [f"{s}\n({int(sub.loc[('원본 768', s), '장수']):,}장)" for s in scopes])
ax.set_ylim(lo, 100)
ax.set_ylabel("정확도 (%)")
e0, e1 = 100 - sub.loc[("원본 768", "전체"), "정확도"], 100 - sub.loc[("NCA 64", "전체"), "정확도"]
ax.set_title(f"성능을 올린 건 LDA (오답률 {e0:.1f}% → {e1:.1f}%) — NCA를 더해도 같고, 순수 NCA는 원본보다 낮아요",
             loc="left", pad=16, fontweight="bold", color=INK)
ax.legend(frameon=False, ncol=5, loc="upper center", bbox_to_anchor=(0.5, -0.16))
fig.tight_layout()
fig.savefig(FIG / "02_방식비교.png", dpi=DPI, facecolor="white")
plt.close(fig)

# 03. t-SNE: 원본 vs NCA (원본에서 가장 헷갈린 10종)
yt = y[test]
f1c = f1_score(yt, preds[("원본 768", 5)], labels=range(C), average=None)
hard = np.argsort(f1c)[:10]
m = np.isin(yt, hard)
sil = {k: silhouette_score(Z[k][1], yt, metric="cosine") for k in ("원본 768", "NCA 64")}
cmap = plt.get_cmap("tab10")
fig, axes = plt.subplots(1, 2, figsize=(16, 8))
for ax, key in zip(axes, ("원본 768", "NCA 64")):
    P = TSNE(2, perplexity=30, init="pca", metric="cosine", random_state=SEED).fit_transform(Z[key][1][m])
    for i, c in enumerate(hard):
        pts = P[yt[m] == c]
        ax.scatter(pts[:, 0], pts[:, 1], s=26, color=cmap(i), alpha=0.85, label=names[c], edgecolor="none")
    ax.set_title(f"{SHOW.get(key, key)}차원  (뭉침 점수 {sil[key]:.2f})", color=INK, fontweight="bold")
    ax.set_xticks([]), ax.set_yticks([])
    for s in ax.spines.values():
        s.set_visible(True), s.set_color("#EBD3E4")
h, lab = axes[0].get_legend_handles_labels()
fig.legend(h, lab, loc="lower center", ncol=5, frameon=False, fontsize=13, markerscale=2)
fig.suptitle("원본에서 가장 헷갈린 10종 — NCA 공간에선 같은 캐릭터끼리 뭉쳐요", fontsize=21, fontweight="bold", color=INK)
fig.tight_layout(rect=(0, 0.1, 1, 0.95))
fig.savefig(FIG / "03_tSNE_원본vsNCA.png", dpi=DPI, facecolor="white")
plt.close(fig)


# 04. 비슷한 핑 Top3 그리드 (대표 이미지 = 애니 사진 중 캐릭터 평균에 가장 가까운 것)
def rep_image(c: int) -> Image.Image:
    idx = np.where((y == c) & (dom == "애니"))[0]
    idx = idx if len(idx) else np.where(y == c)[0]
    cen = l2(EMB[y == c].mean(0, keepdims=True))[0]
    img = Image.open(meta["path"][idx[np.argmax(EMB[idx] @ cen)]]).convert("RGB")
    s = 400 / max(img.size)   # 작은 사진도 같은 크기로
    img = img.resize((round(img.width * s), round(img.height * s)), Image.LANCZOS)
    sq = Image.new("RGB", (400, 400), "white")
    sq.paste(img, ((400 - img.width) // 2, (400 - img.height) // 2))
    return sq


fig = plt.figure(figsize=(20, 11))
gs = fig.add_gridspec(3, 9, width_ratios=[1, 1, 1, 1, 0.3, 1, 1, 1, 1], hspace=0.35, wspace=0.08)
for n, ch in enumerate(GRID_CHARS):
    c = names.index(ch)
    r, c0 = n % 3, 0 if n < 3 else 5
    cells = [(c, None)] + [(names.index(s["name"]), s["distance"]) for s in top3[c]["similar_top3"]]
    for j, (cc, dist) in enumerate(cells):
        ax = fig.add_subplot(gs[r, c0 + j])
        ax.imshow(rep_image(cc))
        ax.set_xticks([]), ax.set_yticks([])
        for s in ax.spines.values():
            s.set_visible(True), s.set_linewidth(4 if dist is None else 1), s.set_color("#FF4F9A" if dist is None else "#EBD3E4")
        ax.set_title(f"{names[cc]}" if dist is None else f"{j}위 {names[cc]}\n거리 {dist:.2f}",
                     fontsize=14, color="#FF4F9A" if dist is None else INK, fontweight="bold" if dist is None else "normal")
fig.suptitle("찍은 캐릭터(분홍 테두리)와 가장 비슷한 티니핑 Top3 — NCA 공간 거리", fontsize=22, fontweight="bold", color=INK)
fig.savefig(FIG / "04_비슷한핑_Top3.png", dpi=DPI, facecolor="white", bbox_inches="tight")
plt.close(fig)

# 05. 새 캐릭터 일반화 막대 (k=5)
u5 = uns[uns["k"] == 5].groupby(["특징", "방식"])["정확도"].agg(["mean", "std"])
groups = [("원본 SigLIP2", "원본 SigLIP2\n(67종을 전혀 모르는 모델)"), ("파인튜닝(참고)", "파인튜닝 SigLIP2\n(참고: 이미 67종을 학습)")]
fig, ax = plt.subplots(figsize=(12, 6.5))
x = np.arange(len(groups))
MAIN5, w = ["원본 768", "PCA 64", "순수 NCA 64"], 0.26
for i, mth in enumerate(MAIN5):
    mu = [u5.loc[(g, mth), "mean"] for g, _ in groups]
    sd = [u5.loc[(g, mth), "std"] for g, _ in groups]
    bars = ax.bar(x + (i - 1) * w, mu, w, yerr=sd, capsize=5, color=COLORS[mth], label=mth,
                  edgecolor="white", error_kw={"ecolor": "#9C7A92", "lw": 1.2})
    for b, v, s in zip(bars, mu, sd):
        ax.text(b.get_x() + b.get_width() / 2, v + s + 0.6, f"{v:.1f}", ha="center", va="bottom", fontsize=13,
                color=INK, fontweight="bold" if mth == "순수 NCA 64" else "normal")
ax.set_xticks(x, [g[1] for g in groups])
ax.set_ylim(np.floor(u5["mean"].min() / 10) * 10 - 10, 104)
ax.set_ylabel("정확도 (%)")
ax.set_title("처음 보는 캐릭터엔 NCA 효과가 없어요 (원본과 비슷) — 캐릭터 단위 5-Fold (k=5)", loc="left", pad=16, fontweight="bold", color=INK)
ax.legend(frameon=False, ncol=3, loc="upper center", bbox_to_anchor=(0.5, -0.16))
fig.tight_layout()
fig.savefig(FIG / "05_새캐릭터_일반화.png", dpi=DPI, facecolor="white")
plt.close(fig)

print(f"\n[Step 7] 그림 4종 저장 → {FIG}")
print(f"  뭉침 점수(실루엣, 평가 사진 전체): 원본 {sil['원본 768']:.3f} → NCA {sil['NCA 64']:.3f}")
print(f"  t-SNE 대상(원본에서 헷갈린 10종): {', '.join(names[c] for c in hard)}")
