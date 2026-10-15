"""재학습 기준 숫자 — docker-compose.yml 의 trainer 환경 변수로 바꿈 (대시보드는 보기만)"""
import os
from dataclasses import asdict, dataclass, fields


@dataclass(frozen=True)
class Settings:
    min_new: int = 30               # 자동 시작: 지난 학습 이후 새 사진 수
    daily_cap: int = 20             # 한 사람이 하루에 올린 사진 중 쓰는 장수
    user_per_class: int = 35        # 캐릭터당 사용자 학습 사진 최대
    test_ratio: float = 0.2         # 사용자 사진 중 영구 시험용 비율
    f1_tolerance: float = 0.5       # 원본 시험지 macro-F1 허용 하락 (%p)
    min_user_test: int = 20         # 이보다 적으면 사용자 시험 대신 원본 실사 정확도로 비교
    direct_min: float = 99.5        # '확실한 답만' 정확도 최소 (%)
    link_hours: int = 6             # 임시 링크 유효 시간
    kaggle_timeout_min: int = 180   # 캐글 학습 제한 시간
    keep_versions: int = 5          # models/serving 에 남길 버전 수 (나머지는 _보관)
    schedule_hour: int = 3          # 매일 확인 시각 (한국 시간)
    epochs: int = 30                # 최대 학습 반복 (Early Stopping)

    @classmethod
    def from_env(cls) -> "Settings":
        vals = {}
        for f in fields(cls):
            raw = os.getenv(f"RETRAIN_{f.name.upper()}")
            if raw not in (None, ""):
                vals[f.name] = type(f.default)(raw)
        return cls(**vals)

    def as_dict(self) -> dict:
        return asdict(self)
