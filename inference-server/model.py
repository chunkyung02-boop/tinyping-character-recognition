"""SigLIP2 모델 로딩 담당

- 서버가 켜질 때 1번만 불러와서 메모리에 올려둠 (요청마다 불러오면 수십 초씩 걸림)
- GPU 있으면 GPU, 없으면 CPU
- 모델 파일은 읽기만 함 (수정 X)
- 어느 폴더를 읽을지는 registry.py 가 정함 (재학습 버전 폴더 → 없으면 이미지 안 모델)
"""
import os
import time
from pathlib import Path

import torch
from transformers import AutoImageProcessor, AutoModelForImageClassification
from transformers.utils import logging as hf_logging

hf_logging.set_verbosity_error()

HERE = Path(__file__).resolve().parent
MODEL_DIR = (HERE / os.getenv("MODEL_DIR", "../models/teeniping_siglip2")).resolve()


class SiglipModel:
    """모델 + 전처리 도구 + 캐릭터 이름표를 한 묶음으로 보관"""

    def __init__(self):
        self.device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
        self.model = None
        self.processor = None
        self.id2label: dict[int, str] = {}
        self.load_seconds = 0.0
        self.version = ""
        self.model_dir = MODEL_DIR

    @property
    def loaded(self) -> bool:
        return self.model is not None

    def load(self, model_dir: Path = MODEL_DIR, tag: str = ""):
        """tag = 재학습 버전 이름 (v002 …) — 대시보드에 보이는 모델 이름 앞에 붙음"""
        t0 = time.time()
        self.model_dir = Path(model_dir)
        self.processor = AutoImageProcessor.from_pretrained(self.model_dir)
        self.model = AutoModelForImageClassification.from_pretrained(self.model_dir).to(self.device).eval()
        self.id2label = {int(k): v for k, v in self.model.config.id2label.items()}
        self.load_seconds = round(time.time() - t0, 1)
        saved = time.strftime("%Y-%m-%d", time.localtime((self.model_dir / "config.json").stat().st_mtime))
        self.version = f"{tag + ' ' if tag else ''}siglip2-{len(self.id2label)}cls@{saved}"
        print(f"[model] 로딩 완료: {self.version} / {self.device} / {self.load_seconds}초")
        return self

    def info(self) -> dict:
        return {
            "loaded": self.loaded,
            "device": str(self.device),
            "num_classes": len(self.id2label),
            "load_seconds": self.load_seconds,
            "version": self.version,
            "model_dir": self.model_dir.name,
        }
