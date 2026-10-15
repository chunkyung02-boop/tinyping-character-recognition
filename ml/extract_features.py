"""Step 1-c — ML용 특징 벡터 재추출 (분류기와 같은 방식)

실행:  python ml/extract_features.py

왜 다시 뽑나?
 - 기존 embeddings.npy 는 pooler(MAP head) 출력인데, 분류기는 패치 토큰 평균을 씀
   → 분류기가 실제로 보는 특징과 같은 값을 써야 kNN 성능이 제대로 나옴
 - 새 캐릭터 일반화 검증(Step 4)은 파인튜닝 모델이 이미 67종을 다 봤기 때문에 불공정
   → 67종을 한 번도 안 본 원본 SigLIP2 특징도 함께 저장

결과:  ml/data/emb_ft.npy   (파인튜닝 모델, 패치 평균 768차원, L2 정규화)
       ml/data/emb_base.npy (원본 SigLIP2, 이미지 임베딩 768차원, L2 정규화)
순서는 meta.csv 와 동일. 기존 파일은 건드리지 않음.
"""
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import torch
from torch.utils.data import DataLoader
from transformers import AutoImageProcessor, AutoModel, AutoModelForImageClassification

sys.path.insert(0, str(Path(__file__).resolve().parent))
from extract_embeddings import BASE_MODEL, BATCH_SIZE, MODEL_DIR, OUT_DIR, ImageSet, device, extract

sys.stdout.reconfigure(encoding="utf-8")


def l2(x: np.ndarray) -> np.ndarray:
    return x / (np.linalg.norm(x, axis=1, keepdims=True) + 1e-12)


def main():
    meta = pd.read_csv(OUT_DIR / "meta.csv")
    print(f"장치: {device} / 이미지 {len(meta):,}장")

    proc = AutoImageProcessor.from_pretrained(MODEL_DIR)
    loader = DataLoader(ImageSet(meta["path"], proc), batch_size=BATCH_SIZE, num_workers=0)

    ft = AutoModelForImageClassification.from_pretrained(MODEL_DIR).to(device).eval()
    emb_ft = extract(ft, loader, lambda m, x: m.vision_model(pixel_values=x).last_hidden_state.mean(1),
                     768, "파인튜닝 특징")
    np.save(OUT_DIR / "emb_ft.npy", l2(emb_ft))
    del ft
    torch.cuda.empty_cache()

    base = AutoModel.from_pretrained(BASE_MODEL).to(device).eval()
    as_tensor = lambda o: o if torch.is_tensor(o) else o.pooler_output
    emb_base = extract(base, loader, lambda m, x: as_tensor(m.get_image_features(pixel_values=x)),
                       768, "원본 특징")
    np.save(OUT_DIR / "emb_base.npy", l2(emb_base))
    print(f"저장 완료 → {OUT_DIR / 'emb_ft.npy'}, {OUT_DIR / 'emb_base.npy'}")


if __name__ == "__main__":
    main()
