"""Step 8 — 사진 1장 → 캐릭터 판별(DL) + 비슷한 티니핑 Top3(ML)

사용 (코드):  from recommend import recommend;  recommend("사진.jpg")
사용 (확인):  python ml/recommend.py 사진.jpg
속도·검토:    python ml/recommend.py --bench   → test 사진 전체로 처리시간 + DL/ML 의견 비교
             결과: ml/results/recommend_bench.csv · recommend_bench_summary.json

모델 계산 한 번으로 DL과 ML을 같이 처리:
  사진 → SigLIP2 → 패치 평균 특징(768) ─┬→ 분류기 → 캐릭터 + 확신도              (DL)
                                      └→ NCA 64차원 ─┬→ 캐릭터 평균과 거리 → Top3 (ML 추천)
                                                     └→ kNN(k=5) → 두 번째 의견  (ML 검토)
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
import torch
from PIL import Image
from sklearn.neighbors import KNeighborsClassifier

sys.path.insert(0, str(Path(__file__).resolve().parent))
from extract_embeddings import IMG_SIZE, MODEL_DIR, Letterbox, device, load_rgb

sys.stdout.reconfigure(encoding="utf-8")

ROOT = Path(__file__).resolve().parents[1]
CONF_THRESHOLD = 0.6   # 추론 서버와 같은 기준
_S: dict = {}


def _load() -> dict:
    if not _S:
        from transformers import AutoImageProcessor, AutoModelForImageClassification
        proc = AutoImageProcessor.from_pretrained(MODEL_DIR)
        art = joblib.load(ROOT / "ml" / "models" / "nca64.joblib")
        _S.update(
            model=AutoModelForImageClassification.from_pretrained(MODEL_DIR).to(device).eval(),
            mean=torch.tensor(proc.image_mean).view(1, 3, 1, 1).to(device),
            std=torch.tensor(proc.image_std).view(1, 3, 1, 1).to(device),
            tf=Letterbox(IMG_SIZE),
            nca=art["nca"], cent=art["centroids"], names=art["class_names"],
            knn=KNeighborsClassifier(5, metric="cosine").fit(art["gallery_z"], art["gallery_y"]),
        )
    return _S


def _forward(img: Image.Image):
    s = _load()
    x = torch.from_numpy(np.asarray(s["tf"](img), dtype=np.float32) / 255).permute(2, 0, 1)[None].to(device)
    x = (x - s["mean"]) / s["std"]
    with torch.no_grad(), torch.autocast(device_type=device.type, dtype=torch.bfloat16, enabled=device.type == "cuda"):
        feat = s["model"].vision_model(pixel_values=x).last_hidden_state.mean(1)
        prob = s["model"].classifier(feat).float().softmax(-1)
    return feat.float().cpu().numpy()[0], prob.cpu().numpy()[0]


def recommend(image, top_k: int = 3) -> dict:
    """image: 파일 경로 또는 PIL 이미지"""
    t0 = time.perf_counter()
    img = image.convert("RGB") if isinstance(image, Image.Image) else load_rgb(Path(image))
    feat, prob = _forward(img)
    t1 = time.perf_counter()

    s = _S
    c = int(prob.argmax())
    z = s["nca"].transform((feat / np.linalg.norm(feat))[None])
    z /= np.linalg.norm(z)
    dist = 1 - s["cent"] @ z[0]
    second = int(s["knn"].predict(z)[0])
    dist[c] = np.inf                       # 자기 자신은 추천에서 제외
    near = np.argsort(dist)[:top_k]
    t2 = time.perf_counter()

    return {
        "character": s["names"][c],
        "confidence": round(float(prob[c]), 4),
        "confident": bool(prob[c] >= CONF_THRESHOLD),
        "ml_check": s["names"][second],    # ML(kNN)의 두 번째 의견
        "agree": second == c,
        "similar_top3": [{"name": s["names"][j], "distance": round(float(dist[j]), 4)} for j in near],
        "elapsed_ms": {"dl": round((t1 - t0) * 1000, 1), "ml": round((t2 - t1) * 1000, 2),
                       "total": round((t2 - t0) * 1000, 1)},
    }


def bench() -> None:
    meta = pd.read_csv(ROOT / "ml" / "data" / "meta.csv")
    test = meta[meta["split"] == "test"].reset_index(drop=True)
    _load()
    for p in test["path"][:5]:             # 예열 (첫 호출은 느림)
        recommend(p)
    rows = []
    for i, r in test.iterrows():
        out = recommend(r["path"])
        rows.append({"char": r["char"], "domain": r["domain"], "dl_pred": out["character"],
                     "conf": out["confidence"], "ml_check": out["ml_check"], "agree": out["agree"],
                     "dl_ms": out["elapsed_ms"]["dl"], "ml_ms": out["elapsed_ms"]["ml"], "total_ms": out["elapsed_ms"]["total"]})
        if i % 200 == 0:
            print(f"\r  {i:,}/{len(test):,}", end="", flush=True)
    print()
    df = pd.DataFrame(rows)
    df["dl_ok"] = df["dl_pred"] == df["char"]
    df["ml_ok"] = df["ml_check"] == df["char"]
    df.to_csv(ROOT / "ml" / "results" / "recommend_bench.csv", index=False, encoding="utf-8-sig")

    low = df["conf"] < CONF_THRESHOLD
    pct = lambda s: round(float(s.mean()) * 100, 2) if len(s) else None
    summary = {
        "사진수": len(df),
        "처리시간_ms": {k: {"평균": round(df[k].mean(), 2), "p50": round(df[k].median(), 2),
                        "p95": round(df[k].quantile(0.95), 2)} for k in ("dl_ms", "ml_ms", "total_ms")},
        "DL_정확도": pct(df["dl_ok"]), "ML검토_정확도": pct(df["ml_ok"]),
        "애매(확신도<0.6)": {"장수": int(low.sum()), "비율": pct(low),
                         "DL_정확도": pct(df.loc[low, "dl_ok"]), "ML검토_정확도": pct(df.loc[low, "ml_ok"])},
        "확실(확신도≥0.6)": {"장수": int((~low).sum()), "DL_정확도": pct(df.loc[~low, "dl_ok"])},
        "DL·ML_의견일치": {"비율": pct(df["agree"]), "일치시_정확도": pct(df.loc[df["agree"], "dl_ok"]),
                       "불일치_장수": int((~df["agree"]).sum()),
                       "불일치시_DL정답": pct(df.loc[~df["agree"], "dl_ok"]), "불일치시_ML정답": pct(df.loc[~df["agree"], "ml_ok"])},
        "검토대상(애매 또는 불일치)": {"장수": int((low | ~df["agree"]).sum()), "비율": pct(low | ~df["agree"]),
                               "그중_DL정답": pct(df.loc[low | ~df["agree"], "dl_ok"]),
                               "DL오답_중_검토대상에_포함": pct((low | ~df["agree"])[~df["dl_ok"]])},
    }
    (ROOT / "ml" / "results" / "recommend_bench_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--bench":
        bench()
    elif len(sys.argv) > 1:
        print(json.dumps(recommend(sys.argv[1]), ensure_ascii=False, indent=2))
    else:
        print(__doc__)
