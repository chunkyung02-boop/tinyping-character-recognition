"""캐글 연결 — 공식 kaggle 명령(CLI)을 그대로 부름

  kernels push    노트북 + 설정을 올리고 바로 실행
  kernels status  마지막 실행 상태 (queued · running · complete · error · cancel)
  kernels output  마지막 실행의 결과 파일 받기
  datasets create/version  비공개 데이터셋 만들기 · 새 버전 (지금 모델을 올려 다음 채점 기준으로)
열쇠: KAGGLE_API_TOKEN (trainer/.env) — 명령 환경 변수로만 넘기고 출력·기록에 남기지 않음
"""
import json
import os
import shutil
import subprocess
from pathlib import Path

from notebook import SLUG


class KaggleError(RuntimeError):
    pass


class Kaggle:
    def __init__(self, username: str | None = None, token: str | None = None):
        self.username = username if username is not None else os.getenv("KAGGLE_USERNAME", "")
        self._token = token if token is not None else os.getenv("KAGGLE_API_TOKEN", "")

    @property
    def ready(self) -> bool:
        return bool(self.username and self._token)

    @property
    def kernel(self) -> str:
        return f"{self.username}/{SLUG}"

    def _run(self, *args: str, timeout: int = 900) -> str:
        env = {**os.environ, "KAGGLE_API_TOKEN": self._token, "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"}
        try:
            r = subprocess.run(["kaggle", *args], env=env, capture_output=True, text=True, encoding="utf-8",
                               errors="replace", timeout=timeout)
        except subprocess.TimeoutExpired:
            raise KaggleError(f"kaggle {args[0]} {args[1]} 시간 초과")
        out = (r.stdout or "") + (r.stderr or "")
        if self._token:
            out = out.replace(self._token, "***")
        if r.returncode != 0:
            raise KaggleError(f"kaggle {' '.join(args[:2])} 실패: {out.strip()[-300:]}")
        return out

    # ── 노트북 ──
    def push(self, folder: Path) -> str:
        return self._run("kernels", "push", "-p", str(folder))

    def status(self) -> str:
        out = self._run("kernels", "status", self.kernel, timeout=120).lower()
        for key in ("complete", "error", "cancel", "running", "queued"):
            if key in out:
                return key
        return "unknown"

    def output(self, dest: Path) -> Path:
        shutil.rmtree(dest, ignore_errors=True)
        dest.mkdir(parents=True)
        self._run("kernels", "output", self.kernel, "-p", str(dest), timeout=1800)
        return dest

    # ── 데이터셋 ──
    def _meta(self, folder: Path, slug: str, title: str) -> None:
        (folder / "dataset-metadata.json").write_text(json.dumps(
            {"title": title, "id": f"{self.username}/{slug}", "licenses": [{"name": "CC0-1.0"}]}, ensure_ascii=False),
            encoding="utf-8")

    def dataset_exists(self, slug: str) -> bool:
        try:
            self._run("datasets", "status", f"{self.username}/{slug}", timeout=120)
            return True
        except KaggleError:
            return False

    def dataset_upload(self, folder: Path, slug: str, title: str, message: str, create: bool = False) -> str:
        """있으면 새 버전. 없을 때 새로 만드는 건 create=True 일 때만 (1회 준비 = 사용자가 허락한 업로드)"""
        self._meta(folder, slug, title)
        if self.dataset_exists(slug):
            return self._run("datasets", "version", "-p", str(folder), "-m", message, "-r", "zip", timeout=3600)
        if not create:
            raise KaggleError(f"캐글 데이터셋 {slug} 이(가) 아직 없어요 (setup_kaggle.py upload 먼저)")
        return self._run("datasets", "create", "-p", str(folder), "-r", "zip", timeout=3600)


def stage_current(version_dir: Path, version: str, dest: Path) -> Path:
    """버전 폴더 → '지금 모델' 데이터셋 모양 (파일을 한 폴더에 평평하게 + version.json)"""
    shutil.rmtree(dest, ignore_errors=True)
    dest.mkdir(parents=True)
    for f in (version_dir / "model").iterdir():
        if f.is_file():
            shutil.copy2(f, dest / f.name)
    shutil.copy2(version_dir / "lda64.joblib", dest / "lda64.joblib")
    (dest / "version.json").write_text(json.dumps({"version": version}), encoding="utf-8")
    return dest
