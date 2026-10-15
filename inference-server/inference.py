"""이미지 1장 추론 담당

업로드 이미지 → 전처리(Letterbox 224, 학습과 동일) → SigLIP2 → 캐릭터 ID + 확신도   (DL)
                                                         └→ 특징 768 → LDA→NCA → 비슷한 핑 Top3 + kNN 의견 (ML)
"""
import io
import os
import time

import numpy as np
import torch
from PIL import Image, UnidentifiedImageError


IMG_SIZE = 224
TOP_K = 3
CONF_THRESHOLD = float(os.getenv("CONF_THRESHOLD", "0.6"))  # 이보다 낮으면 "잘 모르겠어요"


class BadImage(ValueError):
    """이미지가 아닌 파일이 올라왔을 때"""


def load_rgb(data: bytes) -> Image.Image:
    """투명 배경(PNG 등)은 흰색으로 채워서 RGB로"""
    try:
        img = Image.open(io.BytesIO(data))
        img.load()
    except (UnidentifiedImageError, OSError) as e:
        raise BadImage("이미지 파일을 읽을 수 없어요") from e
    if img.mode in ("P", "LA", "RGBA"):
        img = img.convert("RGBA")
        bg = Image.new("RGB", img.size, (255, 255, 255))
        bg.paste(img, mask=img.split()[-1])
        return bg
    return img.convert("RGB")


def letterbox(img: Image.Image, size: int = IMG_SIZE) -> Image.Image:
    """비율 유지 + 흰 여백으로 정사각형 (학습 때와 똑같은 전처리)"""
    w, h = img.size
    s = size / max(w, h)
    img = img.resize((max(1, round(w * s)), max(1, round(h * s))), Image.BICUBIC)
    canvas = Image.new("RGB", (size, size), (255, 255, 255))
    canvas.paste(img, ((size - img.width) // 2, (size - img.height) // 2))
    return canvas


def to_tensor(img: Image.Image, processor) -> torch.Tensor:
    mean = torch.tensor(processor.image_mean).view(3, 1, 1)
    std = torch.tensor(processor.image_std).view(3, 1, 1)
    x = torch.from_numpy(np.asarray(img, dtype=np.float32) / 255).permute(2, 0, 1)
    return ((x - mean) / std).unsqueeze(0)


@torch.no_grad()
def predict(data: bytes, image_info: dict | None, top_k: int, bundle) -> dict:
    """image_info 에 dict 를 넘기면 이미지 크기(w, h, kb)를 채워줌 (기록용) · top_k = 후보 개수 (앱의 "틀려요" 화면은 더 많이 씀)
    bundle = 이 요청이 끝까지 쓸 모델 묶음 (registry.current() — 도중에 교체돼도 이 요청은 같은 묶음)"""
    siglip, recommender = bundle.dl, bundle.ml
    t0 = time.perf_counter()
    img = load_rgb(data)
    if image_info is not None:
        image_info.update(w=img.width, h=img.height, kb=round(len(data) / 1024, 1))
    x = to_tensor(letterbox(img), siglip.processor).to(siglip.device)
    # 분류 모델과 같은 계산을 풀어서 씀: 특징(패치 평균 768) → 분류기. 특징은 ML이 그대로 재사용
    feat = siglip.model.vision_model(pixel_values=x).last_hidden_state.mean(1)
    probs = siglip.model.classifier(feat).float().softmax(-1)[0]
    top = probs.topk(max(1, min(top_k, len(siglip.id2label))))
    candidates = [
        {"id": int(i), "name": siglip.id2label[int(i)], "confidence": round(float(p), 4)}
        for p, i in zip(top.values, top.indices)
    ]
    best = candidates[0]
    t1 = time.perf_counter()

    ml = recommender.run(feat.float().cpu().numpy()[0], best["id"]) if recommender.loaded else {}
    t2 = time.perf_counter()

    is_confident = best["confidence"] >= CONF_THRESHOLD
    agree = ml["ml_check"]["agree"] if ml else True
    return {
        "id": best["id"],
        "name": best["name"],
        "confidence": best["confidence"],
        "is_confident": is_confident,
        "needs_review": not (is_confident and agree),  # 확신도 낮음 또는 DL·ML 의견 다름 → 사용자에게 후보 보여주기
        "top_k": candidates,
        **ml,                                          # ml_check, similar_top3
        "timing_ms": {"dl": round((t1 - t0) * 1000, 1), "ml": round((t2 - t1) * 1000, 2)},
        "elapsed_ms": round((t2 - t0) * 1000, 1),
    }
