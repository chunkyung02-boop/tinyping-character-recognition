"""실전 테스트 — 실제 장난감 사진을 서버의 /predict 로 보내 채점 (+ 휴대폰 촬영 조건 흉내)

실행:  python inference-server/real_test.py [회차폴더명] [--n 800]
       (python ml/retrain_eval.py 를 먼저 1회 → ml/v2/per_image.csv · lda64.joblib 사용)

- 사진: 재학습 모델이 학습에 쓰지 않은 test 사진 중 '실사(장난감)' 사진
- 경로: 앱과 똑같이 파일을 /predict 로 올림 (FastAPI 앱을 그대로 띄워서 호출 · 포트는 안 엶)
- 기록: data/realtest.db 에 따로 저장 → 대시보드(usage.db) 숫자에 섞이지 않음
- 촬영 조건: 원본 · 빛 반사 · 흔들림 · 어두움 · 비스듬히 (사진에 효과를 입혀 흉내 낸 것)
결과:  ml/v2/real_test.json · real_test.csv · docs/service_design/img/realtest_conditions.png
"""
from __future__ import annotations

import io
import json
import os
import random
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd
from PIL import Image, ImageDraw, ImageEnhance, ImageFilter

sys.stdout.reconfigure(encoding="utf-8")
HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
args = [a for a in sys.argv[1:] if not a.startswith("--")]
N = int(sys.argv[sys.argv.index("--n") + 1]) if "--n" in sys.argv else 800
RUNS = ROOT / "runs"
RUN = RUNS / args[0] if args and (RUNS / args[0]).exists() else sorted(p for p in RUNS.iterdir() if (p / "split.csv").exists())[-1]
V2 = ROOT / "ml" / "v2"

# 서버 모듈을 불러오기 전에 모델·기록 위치를 이번 테스트용으로 지정 (.env 는 건드리지 않음)
os.environ["MODEL_DIR"] = str(RUN / "model")
os.environ["ML_MODEL"] = str(V2 / "lda64.joblib")
os.environ["LOG_DB"] = str(HERE / "data" / "realtest.db")
sys.path.insert(0, str(HERE))
from fastapi.testclient import TestClient  # noqa: E402
import main  # noqa: E402


# ───────────── 휴대폰 촬영 조건 흉내 ─────────────
def glare(img: Image.Image, rng: random.Random) -> Image.Image:
    """화면·비닐 포장에 비친 빛: 밝은 타원 번짐"""
    w, h = img.size
    layer = Image.new("L", img.size, 0)
    d = ImageDraw.Draw(layer)
    cx, cy = rng.uniform(.25, .75) * w, rng.uniform(.2, .6) * h
    rx, ry = rng.uniform(.18, .3) * w, rng.uniform(.1, .18) * h
    d.ellipse([cx - rx, cy - ry, cx + rx, cy + ry], fill=235)
    layer = layer.filter(ImageFilter.GaussianBlur(max(w, h) * .05))
    return Image.composite(Image.new("RGB", img.size, (255, 255, 255)), img, layer)


def shake(img: Image.Image, rng: random.Random) -> Image.Image:
    """손떨림·초점 흐림"""
    return img.filter(ImageFilter.GaussianBlur(max(img.size) * .012))


def dark(img: Image.Image, rng: random.Random) -> Image.Image:
    """어두운 방: 밝기 45% + 노이즈"""
    a = np.asarray(ImageEnhance.Brightness(img).enhance(.45), dtype=np.float32)
    a += np.random.default_rng(rng.randint(0, 9999)).normal(0, 7, a.shape)
    return Image.fromarray(a.clip(0, 255).astype(np.uint8))


def tilt(img: Image.Image, rng: random.Random) -> Image.Image:
    """비스듬히 찍음: 20° 회전 + 가장자리 잘림"""
    ang = rng.choice([-1, 1]) * 20
    r = img.rotate(ang, resample=Image.BICUBIC, expand=False, fillcolor=(235, 232, 226))
    w, h = r.size
    return r.crop((int(w * .06), int(h * .06), int(w * .94), int(h * .94)))


CONDS = {"원본": None, "빛 반사": glare, "흔들림": shake, "어두움": dark, "비스듬히": tilt}


def load_rgb(p: str) -> Image.Image:
    img = Image.open(p)
    if img.mode in ("P", "LA", "RGBA"):
        img = img.convert("RGBA")
        bg = Image.new("RGB", img.size, (255, 255, 255))
        bg.paste(img, mask=img.split()[-1])
        return bg
    return img.convert("RGB")


def to_jpeg(img: Image.Image) -> bytes:
    b = io.BytesIO()
    img.save(b, "JPEG", quality=88)   # 휴대폰 앱이 보내는 것처럼 JPEG로
    return b.getvalue()


def main_():
    per = pd.read_csv(V2 / "per_image.csv", encoding="utf-8-sig")
    real = per[(per["split"] == "test") & (per["domain"] == "실사")]
    pick = real.sample(n=min(N, len(real)), random_state=42).reset_index(drop=True)
    print(f"회차 {RUN.name} · 실사 시험 사진 {len(real):,}장 중 {len(pick):,}장 × 조건 {len(CONDS)}개")

    rows = []
    with TestClient(main.app) as c:
        c.post("/predict", files={"file": ("w.jpg", to_jpeg(load_rgb(pick["path"][0])))}, data={"source": "real_test"})  # 예열
        t0 = time.time()
        for i, r in pick.iterrows():
            base = load_rgb(r["path"])
            for cond, fn in CONDS.items():
                img = base if fn is None else fn(base, random.Random(f"{i}-{cond}"))
                s = time.perf_counter()
                res = c.post("/predict", files={"file": (f"{i}.jpg", to_jpeg(img), "image/jpeg")},
                             data={"user_id": "real_test", "source": "real_test"})
                rt = (time.perf_counter() - s) * 1000
                out = res.json()
                rows.append({"i": i, "char": r["char"], "cond": cond, "pred": out["name"], "conf": out["confidence"],
                             "review": out["needs_review"], "server_ms": out["elapsed_ms"], "roundtrip_ms": round(rt, 1),
                             "top3": [t["name"] for t in out["top_k"][:3]]})
            if (i + 1) % 50 == 0:
                print(f"\r  {i + 1}/{len(pick)}장 ({time.time() - t0:.0f}초)", end="", flush=True)
    print()
    df = pd.DataFrame(rows)
    df["ok"] = df["pred"] == df["char"]
    df["in_top3"] = [c in t for c, t in zip(df["char"], df["top3"])]
    df.drop(columns="top3").to_csv(V2 / "real_test.csv", index=False, encoding="utf-8-sig")

    pct = lambda s: round(float(s.mean()) * 100, 1) if len(s) else None
    summary = {"회차": RUN.name, "사진수": len(pick), "조건별": {}}
    for cond in CONDS:
        d = df[df["cond"] == cond]
        direct = ~d["review"]
        summary["조건별"][cond] = {
            "정답률": pct(d["ok"]), "후보3안에_정답": pct(d["in_top3"]),
            "바로답_비율": pct(direct), "바로답_정확도": pct(d.loc[direct, "ok"]),
            "오답수": int((~d["ok"]).sum()), "오답중_후보제시로_잡힘": pct(d.loc[~d["ok"], "review"]),
            "틀린채_바로답": int((~d["ok"] & direct).sum()),
            "서버_ms_중앙값": round(float(d["server_ms"].median()), 1), "왕복_ms_중앙값": round(float(d["roundtrip_ms"].median()), 1)}
    (V2 / "real_test.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))

    # 발표용: 한 장에 조건 5개
    ex = load_rgb(pick["path"][3])
    tiles = [ex if fn is None else fn(ex, random.Random(f"3-{cond}")) for cond, fn in CONDS.items()]
    S = 420
    sheet = Image.new("RGB", (S * len(tiles) + 24 * (len(tiles) - 1), S), (255, 255, 255))
    for k, t in enumerate(tiles):
        s = S / max(t.size)
        t = t.resize((round(t.width * s), round(t.height * s)), Image.LANCZOS)
        cell = Image.new("RGB", (S, S), (255, 255, 255))
        cell.paste(t, ((S - t.width) // 2, (S - t.height) // 2))
        sheet.paste(cell, (k * (S + 24), 0))
    out = ROOT / "docs" / "service_design" / "img" / "realtest_conditions.png"
    sheet.save(out)
    print("예시 그림 →", out, "·", pick["char"][3])


if __name__ == "__main__":
    main_()
