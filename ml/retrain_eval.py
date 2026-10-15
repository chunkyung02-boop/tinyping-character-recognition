"""재학습 모델 평가 — 발표 숫자 갱신용 (기존 ml/data·results·models 는 건드리지 않음)

실행:  python ml/retrain_eval.py                 (runs/ 에서 가장 최근 회차)
       python ml/retrain_eval.py 20260927_180440  (회차 지정)

하는 일
 1) 재학습 모델로 모든 사진의 특징(768) + 판별 확률 계산 (학습과 같은 전처리)
 2) ML 비교: 원본 / PCA / LDA / 순수 NCA / LDA→NCA 64차원 + kNN(k=5) — 학습 사진으로만 맞추고 시험 사진으로 채점
 3) '확실한 답만' 규칙: DL 확신도 ≥ 0.6 이고 ML(kNN)도 같은 답일 때만 바로 답함
 4) 하츄핑 3종 혼동표, 캐릭터별 성능
 5) 1차 모델과 같은 시험지 비교: 두 모델 모두 학습에 쓰지 않은 사진만 골라 채점
 6) 서버용 ML 파일(ml/v2/lda64.joblib) · 비슷한 핑 Top3 그림
결과:  ml/v2/  summary.json · compare_knn.csv · per_image.csv · figures/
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
import torch
from PIL import Image
from sklearn.decomposition import PCA
from sklearn.discriminant_analysis import LinearDiscriminantAnalysis
from sklearn.exceptions import ConvergenceWarning
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import accuracy_score, f1_score
from sklearn.neighbors import KNeighborsClassifier, NeighborhoodComponentsAnalysis
from torch.utils.data import DataLoader
from transformers import AutoImageProcessor, AutoModelForImageClassification

sys.path.insert(0, str(Path(__file__).resolve().parent))
from extract_embeddings import ImageSet, device  # 학습·서버와 같은 전처리(흰 여백 정사각형)

sys.stdout.reconfigure(encoding="utf-8")
warnings.filterwarnings("ignore", category=ConvergenceWarning)
plt.rcParams.update({"font.family": "Malgun Gothic", "axes.unicode_minus": False})

ROOT = Path(__file__).resolve().parents[1]
RUNS = ROOT / "runs"
RUN = RUNS / sys.argv[1] if len(sys.argv) > 1 else sorted(p for p in RUNS.iterdir() if (p / "split.csv").exists())[-1]
OLD_MODEL = ROOT / "models" / "teeniping_siglip2"         # 1차 모델 (서버가 쓰는 중)
OLD_META = ROOT / "ml" / "data" / "meta.csv"               # 1차 모델의 분할 + 애니/실사 라벨
MANIFEST = ROOT / "data" / "yt_fill" / "manifest.csv"      # AI 에이전트가 추가한 사진 목록 (전부 애니 장면)
OUT = ROOT / "ml" / "v2"
FIG = OUT / "figures"
FIG.mkdir(parents=True, exist_ok=True)
SEED, K, CONF = 42, 5, 0.6
HACHU = ["플로라 하츄핑", "하츄핑(4기)", "하츄핑(5기)"]


def l2(x):
    return x / (np.linalg.norm(x, axis=1, keepdims=True) + 1e-12)


def forward(model_dir: Path, paths) -> tuple[np.ndarray, np.ndarray, dict]:
    """특징(패치 평균 768, L2) + 확률. 서버·recommend.py 와 같은 계산"""
    proc = AutoImageProcessor.from_pretrained(model_dir)
    model = AutoModelForImageClassification.from_pretrained(model_dir).to(device).eval()
    loader = DataLoader(ImageSet(paths, proc), batch_size=32, num_workers=0)
    feats, probs, t0 = [], [], time.time()
    with torch.no_grad():
        for i, x in enumerate(loader):
            with torch.autocast(device_type=device.type, dtype=torch.bfloat16, enabled=device.type == "cuda"):
                f = model.vision_model(pixel_values=x.to(device)).last_hidden_state.mean(1)
                p = model.classifier(f).float().softmax(-1)
            feats.append(f.float().cpu().numpy())
            probs.append(p.cpu().numpy())
            if i % 20 == 0:
                print(f"\r  {model_dir.parent.name}/{model_dir.name} {min((i + 1) * 32, len(paths)):,}/{len(paths):,}장 ({time.time() - t0:.0f}초)", end="", flush=True)
    print()
    id2label = {int(k): v for k, v in model.config.id2label.items()}
    del model
    torch.cuda.empty_cache()
    return l2(np.concatenate(feats)), np.concatenate(probs), id2label


def project(kind, X_fit, y_fit, *Xs, dim=64):
    r = None
    if kind == "PCA":
        r = PCA(dim, random_state=SEED).fit(X_fit)
    elif kind == "LDA":
        r = LinearDiscriminantAnalysis(n_components=dim).fit(X_fit, y_fit)
    elif kind in ("NCA", "NCA-PCA"):   # NCA = sklearn 기본값(LDA에서 출발), NCA-PCA = 순수 NCA
        r = NeighborhoodComponentsAnalysis(dim, init="pca" if kind == "NCA-PCA" else "auto",
                                           random_state=SEED, max_iter=300, tol=1e-8).fit(X_fit, y_fit)
    return [l2(r.transform(x)) if r is not None else x for x in Xs], r


def pct(v):
    return round(float(np.mean(v)) * 100, 2) if len(v) else None


# ───────────────────────── 1. 목록 + 애니/실사 ─────────────────────────
split = pd.read_csv(RUN / "split.csv", encoding="utf-8-sig")
cfg = json.loads((RUN / "config.json").read_text(encoding="utf-8"))
names = split.drop_duplicates("label").sort_values("label")["char"].tolist()
C = len(names)
print(f"회차 {RUN.name} · {C}종 · 사진 {len(split):,}장 {split['split'].value_counts().to_dict()}")

old = pd.read_csv(OLD_META, encoding="utf-8-sig")
old_dom = dict(zip(old["path"], old["domain"]))
added = set()
if MANIFEST.exists():
    man = pd.read_csv(MANIFEST, encoding="utf-8-sig")
    added = {Path(p).name.lower() + "|" + Path(p).parent.parent.name + "/" + Path(p).parent.name
             for p in man.loc[man["작업"].str.startswith("추가"), "새위치"]}


def drive_key(p: str) -> str:
    """merged 폴더는 드라이브 폴더로 연결(Junction)돼 있음 → 드라이브 폴더 이름으로 비교"""
    q = Path(p).parent.resolve()
    return Path(p).name.lower() + "|" + q.parent.name + "/" + q.name


split["domain"] = split["path"].map(old_dom)
split["added"] = split["path"].map(lambda p: drive_key(p) in added)
split.loc[split["domain"].isna() & split["added"], "domain"] = "애니"      # 유튜브 장면 = 애니
print(f"애니/실사 라벨: 1차 기록 {split['path'].isin(old_dom).sum():,}장 · 보강(유튜브) {split['added'].sum():,}장 · "
      f"모름 {split['domain'].isna().sum():,}장 → 판별기로 채움")

# ───────────────────────── 2. 재학습 모델 계산 ─────────────────────────
X, P, id2label = forward(RUN / "model", split["path"])
assert [id2label[i] for i in range(C)] == names, "모델 라벨 순서와 split.csv 가 다름"
y = split["label"].to_numpy()
fit = split["split"].isin(["train", "val"]).to_numpy()
test = (split["split"] == "test").to_numpy()
pred, conf = P.argmax(1), P.max(1)

unk = split["domain"].isna().to_numpy()
if unk.any():   # 1차 라벨이 있는 사진으로 애니/실사 판별기 학습 → 나머지 채움
    known = ~unk
    clf = LogisticRegression(max_iter=3000, class_weight="balanced").fit(X[known], split.loc[known, "domain"])
    split.loc[unk, "domain"] = clf.predict(X[unk])
dom = split["domain"].to_numpy()

yt, pt = y[test], pred[test]
res = {"회차": RUN.name, "캐릭터수": C, "학습": int((split["split"] == "train").sum()), "검증": int((split["split"] == "val").sum()),
       "시험": int(test.sum()), "학습_캐릭터당": cfg["TRAIN_PER_CLASS"],
       "DL": {"정확도": pct(pt == yt), "macro_F1": round(f1_score(yt, pt, average="macro") * 100, 2),
              "오답": int((pt != yt).sum()),
              "애니": pct(pt[dom[test] == "애니"] == yt[dom[test] == "애니"]), "애니_장수": int((dom[test] == "애니").sum()),
              "실사": pct(pt[dom[test] == "실사"] == yt[dom[test] == "실사"]), "실사_장수": int((dom[test] == "실사").sum())}}
per = pd.DataFrame({"char": [names[i] for i in yt], "ok": pt == yt})
res["DL"]["캐릭터별_최저"] = per.groupby("char")["ok"].mean().sort_values().head(5).round(4).to_dict()
res["시험_캐릭터당"] = {"최소": int(per["char"].value_counts().min()), "최대": int(per["char"].value_counts().max())}
print(json.dumps(res["DL"], ensure_ascii=False))

# ───────────────────────── 3. ML 비교 (kNN k=5) ─────────────────────────
rows, Z = [], {}
for lab, kind in (("원본 768", None), ("PCA 64", "PCA"), ("LDA 64", "LDA"), ("순수 NCA 64", "NCA-PCA"), ("LDA→NCA 64", "NCA")):
    t0 = time.time()
    (Zf, Zt), r = project(kind, X[fit], y[fit], X[fit], X[test])
    sec = round(time.time() - t0, 1)
    Z[lab] = (Zf, Zt, r)
    p = KNeighborsClassifier(K, metric="cosine").fit(Zf, y[fit]).predict(Zt)
    for scope, m in (("전체", np.ones(len(p), bool)), ("애니", dom[test] == "애니"), ("실사", dom[test] == "실사")):
        rows.append({"방식": lab, "범위": scope, "장수": int(m.sum()), "정확도": pct(p[m] == yt[m]),
                     "macro_F1": round(f1_score(yt[m], p[m], average="macro") * 100, 2), "변환_계산초": sec,
                     "반복": int(getattr(r, "n_iter_", 0) or 0)})
    print(f"  {lab:<12} {rows[-3]['정확도']:>6}%  ({sec}초)")
cmp = pd.DataFrame(rows)
cmp.to_csv(OUT / "compare_knn.csv", index=False, encoding="utf-8-sig")
res["ML_kNN"] = {f"{r['방식']}|{r['범위']}": r["정확도"] for r in rows}
res["ML_계산초"] = {r["방식"]: r["변환_계산초"] for r in rows if r["범위"] == "전체"}

# ───────────────────────── 4. 확실한 답만 (DL 확신도 + ML 두 번째 의견) ─────────────────────────
Zf, Zt, lda = Z["LDA 64"]
second = KNeighborsClassifier(K, metric="cosine").fit(Zf, y[fit]).predict(Zt)
ct = conf[test]
direct = (ct >= CONF) & (second == pt)
wrong = pt != yt
res["확실한_답만"] = {
    "바로답_비율": pct(direct), "바로답_장수": int(direct.sum()), "바로답_정확도": pct(pt[direct] == yt[direct]),
    "바로답_오답": int((wrong & direct).sum()),
    "후보제시_비율": pct(~direct), "후보제시_장수": int((~direct).sum()),
    "전체_DL오답": int(wrong.sum()), "후보제시로_잡힌_오답": int((wrong & ~direct).sum()),
    "확신도만_쓸때": {"바로답_비율": pct(ct >= CONF), "바로답_정확도": pct(pt[ct >= CONF] == yt[ct >= CONF]),
                  "잡힌_오답": int((wrong & (ct < CONF)).sum())},
    "실사": {"바로답_비율": pct(direct[dom[test] == "실사"]),
           "바로답_정확도": pct((pt == yt)[direct & (dom[test] == "실사")])},
}
print(json.dumps(res["확실한_답만"], ensure_ascii=False))

# ───────────────────────── 5. 하츄핑 3종 혼동표 ─────────────────────────
hid = [names.index(h) for h in HACHU if h in names]
cm = [[int(((yt == a) & (pt == b)).sum()) for b in hid] for a in hid]
res["하츄핑_혼동"] = {"순서": [names[i] for i in hid], "표(정답행_예측열)": cm,
                   "3종끼리_혼동": int(sum(cm[i][j] for i in range(len(hid)) for j in range(len(hid)) if i != j)),
                   "다른핑→하츄핑": int(sum(((yt == o) & np.isin(pt, hid)).sum() for o in range(C) if o not in hid)),
                   "하츄핑→다른핑": int(sum(((yt == h) & ~np.isin(pt, hid)).sum() for h in hid)),
                   "F1": {names[i]: round(f1_score(yt == i, pt == i) * 100, 1) for i in hid}}
print(json.dumps(res["하츄핑_혼동"], ensure_ascii=False))

# ───────────────────────── 6. 1차 모델과 같은 시험지 ─────────────────────────
old_fit = set(old.loc[old["split"].isin(["train", "val"]), "path"])
new_fit = set(split.loc[fit, "path"])
common = split[test & ~split["path"].isin(old_fit)].copy()          # 두 모델 모두 안 본 사진
old_test = set(old.loc[old["split"] == "test", "path"])
_, Po, id2o = forward(OLD_MODEL, common["path"])
old_names = [id2o[i] for i in range(len(id2o))]
common["old_pred"] = [old_names[i] for i in Po.argmax(1)]
common["new_pred"] = [names[i] for i in P[common.index].argmax(1)]
both = common["char"].isin(old_names)                               # 1차 모델이 아는 캐릭터만 (훌라핑 제외)
sets = {"1차 시험지": common["path"].isin(old_test) & both,           # 1차 때 시험 사진 중 재학습도 안 본 것
        "보강 사진 포함 전체": both}
res["같은_시험지"] = {}
for k, m in sets.items():
    c = common[m]
    res["같은_시험지"][k] = {"장수": len(c), "1차": pct(c["old_pred"] == c["char"]), "재학습": pct(c["new_pred"] == c["char"]),
                         "1차_오답": int((c["old_pred"] != c["char"]).sum()), "재학습_오답": int((c["new_pred"] != c["char"]).sum()),
                         "실사_1차": pct((c["old_pred"] == c["char"])[c["domain"] == "실사"]),
                         "실사_재학습": pct((c["new_pred"] == c["char"])[c["domain"] == "실사"]),
                         "실사_장수": int((c["domain"] == "실사").sum())}
print(json.dumps(res["같은_시험지"], ensure_ascii=False))

# ───────────────────────── 7. 서버용 ML 파일 + Top3 그림 ─────────────────────────
Z_all = l2(lda.transform(X))
cent = l2(np.stack([Z_all[y == c].mean(0) for c in range(C)]))
joblib.dump({"nca": lda, "centroids": cent, "class_names": names, "gallery_z": Zf.astype(np.float32), "gallery_y": y[fit],
             "feature": "재학습 SigLIP2 패치 평균 768 → LDA 64 → L2", "fit_split": "train+val", "run": RUN.name},
            OUT / "lda64.joblib")   # 서버 recommender 가 읽는 키 이름 그대로 ('nca' 자리에 LDA)
D = 1 - cent @ cent.T
top3 = {names[c]: [names[j] for j in np.argsort(D[c]) if j != c][:3] for c in range(C)}
res["Top3_예시"] = {k: top3[k] for k in ("하츄핑(4기)", "하츄핑(5기)", "플로라 하츄핑", "포실핑", "빛나핑", "훌라핑") if k in top3}


def rep_image(c):
    idx = np.where((y == c) & (dom == "애니"))[0]
    idx = idx if len(idx) else np.where(y == c)[0]
    cen = l2(X[y == c].mean(0, keepdims=True))[0]
    img = Image.open(split["path"][idx[np.argmax(X[idx] @ cen)]]).convert("RGB")
    s = 400 / max(img.size)
    img = img.resize((round(img.width * s), round(img.height * s)), Image.LANCZOS)
    sq = Image.new("RGB", (400, 400), "white")
    sq.paste(img, ((400 - img.width) // 2, (400 - img.height) // 2))
    return sq


GRID = ["하츄핑(4기)", "플로라 하츄핑", "포실핑", "훌라핑", "빛나핑", "딩동핑"]
fig = plt.figure(figsize=(20, 11))
gs = fig.add_gridspec(3, 9, width_ratios=[1, 1, 1, 1, 0.3, 1, 1, 1, 1], hspace=0.35, wspace=0.08)
for n, ch in enumerate(GRID):
    c = names.index(ch)
    r, c0 = n % 3, 0 if n < 3 else 5
    cells = [(c, None)] + [(names.index(s), float(D[c, names.index(s)])) for s in top3[ch]]
    for j, (cc, dist) in enumerate(cells):
        ax = fig.add_subplot(gs[r, c0 + j])
        ax.imshow(rep_image(cc))
        ax.set_xticks([]), ax.set_yticks([])
        for s in ax.spines.values():
            s.set_visible(True), s.set_linewidth(4 if dist is None else 1), s.set_color("#FF4F9A" if dist is None else "#EBD3E4")
        ax.set_title(names[cc] if dist is None else f"{j}위 {names[cc]}\n거리 {dist:.2f}", fontsize=14,
                     color="#FF4F9A" if dist is None else "#3A2340", fontweight="bold" if dist is None else "normal")
fig.savefig(FIG / "04_비슷한핑_Top3.png", dpi=300, facecolor="white", bbox_inches="tight")
plt.close(fig)

split.assign(pred=[names[i] for i in pred], conf=conf.round(4)).to_csv(OUT / "per_image.csv", index=False, encoding="utf-8-sig")
(OUT / "summary.json").write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
print(f"\n저장 → {OUT}")
