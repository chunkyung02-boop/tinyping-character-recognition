"""ML 담당 — 비슷한 티니핑 Top3 + 두 번째 의견(kNN)

- ml/nca_knn.py 가 만든 ml/models/nca64.joblib 을 서버 시작 때 1번 읽음
- 입력: DL 모델이 뽑은 특징 768개 (분류기에 들어가는 값과 동일)
- LDA→NCA 로 64차원 좌표로 바꾼 뒤
    · 캐릭터 평균 좌표와의 거리 → 가장 가까운 3종 (자기 자신 제외)
    · 학습 사진 2,345장 중 가까운 5장 투표(kNN) → ML의 판별 결과
"""
import os
import time
from pathlib import Path

import joblib
import numpy as np
from sklearn.neighbors import KNeighborsClassifier

HERE = Path(__file__).resolve().parent
ML_MODEL = (HERE / os.getenv("ML_MODEL", "../ml/models/nca64.joblib")).resolve()


class Recommender:
    def __init__(self):
        self.nca = None
        self.centroids = None
        self.names: list[str] = []
        self.knn = None
        self.version = ""
        self.error: str | None = None

    @property
    def loaded(self) -> bool:
        return self.nca is not None

    def load(self, path: Path = ML_MODEL):
        path = Path(path)
        if not path.exists():  # ML 모델이 없어도 서버는 켜지게 (DL만 동작)
            self.error = f"ML 모델 파일이 없어요: {path}"
            print(f"[ml] {self.error}")
            return self
        art = joblib.load(path)
        self.nca, self.centroids, self.names = art["nca"], art["centroids"], art["class_names"]
        self.knn = KNeighborsClassifier(5, metric="cosine").fit(art["gallery_z"], art["gallery_y"])
        kind = "lda64" if path.stem.startswith("lda") else "lda-nca64"   # 파일 이름으로 방식 표시 (재학습판은 LDA만)
        self.version = f"{kind}@{time.strftime('%Y-%m-%d', time.localtime(path.stat().st_mtime))}"
        print(f"[ml] 로딩 완료: {self.version} / {len(self.names)}종")
        return self

    def run(self, feat: np.ndarray, pred_id: int, top_k: int = 3) -> dict:
        """feat: 특징 768개 (1차원), pred_id: DL이 고른 캐릭터 번호"""
        z = self.nca.transform((feat / np.linalg.norm(feat))[None])
        z /= np.linalg.norm(z)
        second = int(self.knn.predict(z)[0])
        dist = 1 - self.centroids @ z[0]
        dist[pred_id] = np.inf
        near = np.argsort(dist)[:top_k]
        return {
            "ml_check": {"id": second, "name": self.names[second], "agree": second == pred_id},
            "similar_top3": [{"id": int(j), "name": self.names[j], "distance": round(float(dist[j]), 4)} for j in near],
        }

    def info(self) -> dict:
        return {"loaded": self.loaded, "version": self.version, "error": self.error}
