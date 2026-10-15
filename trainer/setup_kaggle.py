"""재학습 1회 준비 (내 PC에서 실행)

  python trainer/setup_kaggle.py seed      지금 서비스 모델 → models/serving/v001 (+ 시험 사진 5장) · current.json
  python trainer/setup_kaggle.py stage     캐글에 올릴 파일 만들기 → trainer/_staging/ (원본 meta.csv · images.zip · 지금 모델)
  python trainer/setup_kaggle.py upload    캐글 비공개 데이터셋 2개 올리기 (trainer/.env 의 캐글 열쇠 필요)

원본 = runs/20260927_182351/split.csv 의 7,062장 (지금 서비스 모델을 만든 회차 · 나누기 그대로)
"""
import csv
import json
import os
import shutil
import sys
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from kaggle_client import Kaggle, stage_current  # noqa: E402
from registry import Registry  # noqa: E402

ROOT = HERE.parent
RUN = ROOT / "runs" / "20260927_182351"
MODEL = ROOT / "models" / "teeniping_siglip2_68"
LDA = ROOT / "ml" / "v2" / "lda64.joblib"
PER_IMAGE = ROOT / "ml" / "v2" / "per_image.csv"        # 이 회차 모델의 사진별 예측 · 애니/실사
SERVING = ROOT / "models" / "serving"
STAGING = HERE / "_staging"
DATA_ROOT = ROOT / "data" / "raw"                       # meta.csv 경로(merged/…)의 기준


def _rows() -> list[dict]:
    with PER_IMAGE.open(encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def _rel(path: str) -> str:
    return Path(path).relative_to(DATA_ROOT).as_posix()


def seed() -> None:
    reg = Registry(SERVING)
    if reg.current():
        print(f"이미 준비됨: 지금 서비스 버전 {reg.current()}")
        return
    SERVING.mkdir(parents=True, exist_ok=True)
    src = STAGING / "_v001"
    shutil.rmtree(src, ignore_errors=True)
    shutil.copytree(MODEL, src / "model")
    shutil.copy2(LDA, src / "lda64.joblib")
    smoke, expected, used = src / "smoke", {}, set()
    smoke.mkdir()
    for r in sorted(_rows(), key=lambda r: -float(r["conf"])):   # 시험 사진 중 확실히 맞힌 5장 (캐릭터 다르게)
        if r["split"] == "test" and r["pred"] == r["char"] and r["char"] not in used and len(expected) < 5:
            name = f"s{len(expected) + 1}{Path(r['path']).suffix.lower()}"
            shutil.copy2(r["path"], smoke / name)
            expected[name] = r["char"]
            used.add(r["char"])
    (smoke / "expected.json").write_text(json.dumps(expected, ensure_ascii=False, indent=2), encoding="utf-8")
    shutil.copy2(ROOT / "ml" / "v2" / "summary.json", src / "result.json")
    version = reg.install(src)
    reg.activate(version)
    shutil.rmtree(src)
    print(f"준비 완료: {SERVING / version} (시험 사진 {len(expected)}장) · current.json → {version}")


def stage() -> None:
    orig = STAGING / "originals"
    shutil.rmtree(orig, ignore_errors=True)
    orig.mkdir(parents=True)
    rows = _rows()
    with (orig / "meta.csv").open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["rel", "label", "char", "split", "domain"])
        for r in rows:
            w.writerow([_rel(r["path"]), r["label"], r["char"], r["split"], r["domain"]])
    with zipfile.ZipFile(orig / "images.zip", "w", zipfile.ZIP_STORED) as z:   # jpg/png 는 이미 압축됨 → 그대로 담기
        for n, r in enumerate(rows, 1):
            z.write(r["path"], _rel(r["path"]))
            if n % 1000 == 0:
                print(f"  사진 담는 중 {n:,}/{len(rows):,}")
    reg = Registry(SERVING)
    stage_current(SERVING / reg.current(), reg.current(), STAGING / "current")
    mb = (orig / "images.zip").stat().st_size / 1e6
    print(f"준비 완료: {orig} (사진 {len(rows):,}장 · {mb:,.0f}MB) · 지금 모델 {reg.current()} → {STAGING / 'current'}")


def _load_env(path: Path) -> None:
    """trainer/.env 를 환경 변수로 (값은 출력하지 않음)"""
    if not path.exists():
        sys.exit(f"{path} 가 없어요 — KAGGLE_USERNAME · KAGGLE_API_TOKEN 두 줄을 넣어 주세요")
    for line in path.read_text(encoding="utf-8").splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def upload() -> None:
    _load_env(HERE / ".env")
    kg = Kaggle()
    if not kg.ready:
        sys.exit("캐글 열쇠가 비어 있어요 (trainer/.env)")
    for sub, slug, title in (("originals", "tiniping-originals", "tiniping-originals"),
                             ("current", "tiniping-current-model", "tiniping-current-model")):
        print(f"올리는 중: {slug} …")
        print(kg.dataset_upload(STAGING / sub, slug, title, "setup", create=True).strip()[-200:])
    print("완료 — 캐글 사이트 Datasets 에서 두 데이터셋이 비공개로 보이는지 확인하세요")


if __name__ == "__main__":
    {"seed": seed, "stage": stage, "upload": upload}[sys.argv[1] if len(sys.argv) > 1 else "seed"]()
