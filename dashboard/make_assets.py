"""도커용 대시보드 준비물 — 캐릭터 얼굴 썸네일 68장 + 시즌 표

왜 필요한가: 대시보드는 원래 사진 폴더(드라이브)에서 썸네일을 즉석으로 만드는데,
            도커 안에서는 드라이브가 안 보여서 미리 만들어 둠
실행:  python dashboard/make_assets.py   (PC에서 1번, 사진 폴더가 보이는 상태)
결과:  dashboard/assets/thumbs/<캐릭터>.webp · dashboard/assets/seasons.json
"""
import io
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
from PIL import Image, ImageOps

sys.stdout.reconfigure(encoding="utf-8")
HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
OUT = HERE / "assets"
(OUT / "thumbs").mkdir(parents=True, exist_ok=True)

sys.path.insert(0, str(HERE))
import server  # noqa: E402  (1차 기록으로 만든 기존 썸네일 규칙 그대로 사용)

per = pd.read_csv(ROOT / "ml" / "v2" / "per_image.csv", encoding="utf-8-sig")   # 재학습(68종) 사진 목록
names = per.drop_duplicates("label").sort_values("label")["char"].tolist()
meta, season = server.catalog()


def fallback(name: str) -> bytes:
    """1차 기록에 없는 캐릭터(훌라핑): 애니 사진 앞 8장 중 흰 배경이 가장 적은 1장"""
    rows = per[(per["char"] == name) & (per["domain"] == "애니")].head(8)
    crops = []
    for p in rows["path"]:
        img = Image.open(p)
        if img.mode in ("P", "LA", "RGBA"):
            img = img.convert("RGBA")
            bg = Image.new("RGB", img.size, (255, 255, 255))
            bg.paste(img, mask=img.split()[-1])
            img = bg
        crops.append(ImageOps.fit(img.convert("RGB"), (160, 160), Image.LANCZOS, centering=(0.5, 0.35)))
    img = min(crops, key=lambda c: float((np.asarray(c.convert("L")) > 235).mean()))
    buf = io.BytesIO()
    img.save(buf, "WEBP", quality=86)
    return buf.getvalue()


for n in names:
    try:
        data = server.thumbnail(n)
    except KeyError:
        data = fallback(n)
    (OUT / "thumbs" / f"{n}.webp").write_bytes(data)

seasons = {n: season.get(n) or ("5기" if n == "훌라핑" else "미상") for n in names}
(OUT / "seasons.json").write_text(json.dumps(seasons, ensure_ascii=False, indent=1), encoding="utf-8")
print(f"썸네일 {len(names)}장 · 시즌 표 → {OUT}")
