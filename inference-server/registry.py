"""모델 묶음 관리 — 판별 모델(DL) + 비슷한 핑 파일(ML lda64)을 한 묶음으로 들고, 서비스를 멈추지 않고 바꿔 끼움

- 재학습 버전 폴더: MODEL_ROOT(/models, 읽기 전용) 안의 v001 · v002 …  (trainer 가 만들고 current.json 으로 가리킴)
    /models/current.json          {"version": "v002", ...}
    /models/v002/model/           판별 모델 (config.json · model.safetensors · preprocessor_config.json)
    /models/v002/lda64.joblib     비슷한 핑 · 두 번째 의견
    /models/v002/smoke/           시험 판별용 사진 + expected.json {파일: 예상 답}
- 폴더가 없거나 깨졌으면 이미지 안 모델(MODEL_DIR · ML_MODEL)로 켜짐 = 안전망 (fallback)
- 요청은 시작할 때 current() 로 묶음 하나를 잡고 끝까지 씀 → 교체하는 순간에도 오류 없음
"""
import gc
import json
import os
import threading
from dataclasses import dataclass
from pathlib import Path

import torch

from model import MODEL_DIR, SiglipModel
from recommender import ML_MODEL, Recommender

MODEL_ROOT = Path(os.getenv("MODEL_ROOT", "/models"))


@dataclass
class Bundle:
    version: str          # v002 · 안전망이면 "built-in"
    dl: SiglipModel
    ml: Recommender
    fallback: bool = False

    def info(self) -> dict:
        return {"version": self.version, "fallback": self.fallback}


_current: Bundle | None = None
_lock = threading.Lock()


def current() -> Bundle:
    return _current


def serving_target(root: Path = MODEL_ROOT) -> tuple[str, Path, Path] | None:
    """current.json → (버전, 판별 모델 폴더, lda64 파일). 없으면 None"""
    try:
        version = json.loads((root / "current.json").read_text(encoding="utf-8"))["version"]
    except (OSError, ValueError, KeyError):
        return None
    return version, root / version / "model", root / version / "lda64.joblib"


def load_bundle(version: str, model_dir: Path, ml_path: Path, fallback: bool = False) -> Bundle:
    dl = SiglipModel().load(model_dir, "" if fallback else version)
    ml = Recommender().load(ml_path)
    if ml.loaded and list(ml.names) != [dl.id2label[i] for i in range(len(dl.id2label))]:
        raise ValueError("판별 모델과 lda64 의 캐릭터 목록이 달라요")
    return Bundle(version, dl, ml, fallback)


def smoke_check(bundle: Bundle, folder: Path, predict) -> str | None:
    """시험 사진을 새 묶음으로 판별 → 예상 답과 모두 같아야 통과. 실패 이유 또는 None"""
    try:
        expected = json.loads((folder / "expected.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "시험 사진(smoke/expected.json)이 없어요"
    if not expected:
        return "시험 사진이 비어 있어요"
    for name, want in expected.items():
        try:
            got = predict((folder / name).read_bytes(), None, 1, bundle)["name"]
        except Exception as e:  # 파일이 깨졌거나 모델 계산 실패
            return f"시험 판별 오류 ({name}): {type(e).__name__}"
        if got != want:
            return f"시험 판별이 달라요 ({name}: 예상 {want} · 결과 {got})"
    return None


def _free(old: Bundle | None) -> None:
    del old
    gc.collect()
    if torch.cuda.is_available():
        torch.cuda.empty_cache()


def startup() -> Bundle:
    """서버가 켜질 때: current.json 의 버전 → 안 되면 이미지 안 모델"""
    global _current
    target = serving_target()
    if target:
        try:
            _current = load_bundle(*target)
            return _current
        except Exception as e:
            print(f"[registry] {target[0]} 읽기 실패 → 이미지 안 모델 사용: {type(e).__name__}: {e}")
    _current = load_bundle("built-in", MODEL_DIR, ML_MODEL, fallback=True)
    return _current


def reload(version: str, predict, dry_run: bool = False) -> dict:
    """새 버전 읽기 → 시험 판별 → 통과하면 순간 교체 (실패하면 기존 그대로)
    dry_run = 시험만 하고 교체는 안 함 (관리자가 올린 모델 확인용)"""
    global _current
    if not version or "/" in version or "\\" in version or version.startswith("."):
        return {"ok": False, "reason": "버전 이름이 이상해요"}
    folder = MODEL_ROOT / version
    with _lock:                                    # 교체는 한 번에 하나씩
        try:
            new = load_bundle(version, folder / "model", folder / "lda64.joblib")
        except Exception as e:
            return {"ok": False, "reason": f"모델 읽기 실패: {type(e).__name__}: {str(e)[:150]}"}
        reason = smoke_check(new, folder / "smoke", predict)
        if reason:
            _free(new)
            return {"ok": False, "reason": reason}
        if dry_run:
            info = {"ok": True, "version": version, "dry_run": True, "num_classes": len(new.dl.id2label),
                    "ml": new.ml.loaded, "load_seconds": new.dl.load_seconds}
            _free(new)
            return info
        old, _current = _current, new              # 이 한 줄이 교체 — 진행 중인 요청은 옛 묶음으로 끝남
        _free(old)
        return {"ok": True, "version": version, "load_seconds": new.dl.load_seconds}
