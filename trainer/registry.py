"""모델 버전 폴더 관리 (models/serving) — 판별 서버는 읽기만, 쓰기는 trainer 만

  models/serving/current.json   {"version": "v002", "history": ["v001", "v002"], "activated_at": …}
  models/serving/v002/          model/ · lda64.joblib · smoke/ · result.json
  models/serving/_보관/v001/    오래된 버전 (삭제하지 않고 옮김)
history = 서비스에 올린 순서. 되돌리기 = 마지막 것을 빼고 그 앞 버전으로
"""
import json
import os
import re
import shutil
import time
from datetime import datetime, timezone
from pathlib import Path

VER = re.compile(r"^v(\d{3,})$")
ARCHIVE = "_보관"


class Registry:
    def __init__(self, root: Path, keep: int = 5):
        self.root = Path(root)
        self.keep = keep

    # ── 읽기 ──
    def _state(self) -> dict:
        try:
            return json.loads((self.root / "current.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def current(self) -> str | None:
        return self._state().get("version")

    def history(self) -> list[str]:
        return list(self._state().get("history") or [])

    def previous(self) -> str | None:
        h = self.history()
        return h[-2] if len(h) >= 2 else None

    def versions(self) -> list[str]:
        if not self.root.exists():
            return []
        return sorted((p.name for p in self.root.iterdir() if p.is_dir() and VER.match(p.name)),
                      key=lambda v: int(v[1:]))

    def meta(self, version: str) -> dict:
        """버전 설명 (version.json): 어디서 왔는지 · 언제 · 확인 결과"""
        try:
            return json.loads((self.root / version / "version.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {"source": "seed"} if version == "v001" else {}

    def set_meta(self, version: str, **kw) -> None:
        data = {**self.meta(version), **kw}
        (self.root / version / "version.json").write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    def versions_info(self) -> list[dict]:
        cur, hist = self.current(), self.history()
        return [{"version": v, "active": v == cur, "deployed": v in hist, **self.meta(v)} for v in self.versions()]

    def next_version(self) -> str:
        names = self.versions()
        if (self.root / ARCHIVE).exists():
            names += [p.name for p in (self.root / ARCHIVE).iterdir() if VER.match(p.name)]
        return f"v{max((int(v[1:]) for v in names), default=0) + 1:03d}"

    # ── 쓰기 ──
    def install(self, src: Path) -> str:
        """캐글 결과 폴더 → 새 버전 폴더 (다 복사한 뒤 이름을 바꿔서, 반쯤 복사된 폴더가 보이지 않게)"""
        version = self.next_version()
        tmp = self.root / f".{version}.tmp"
        shutil.rmtree(tmp, ignore_errors=True)
        shutil.copytree(src, tmp)
        for attempt in range(20):                 # 윈도우는 백신 · 색인이 방금 복사한 파일을 잠깐 잡고 있을 수 있음
            try:
                tmp.rename(self.root / version)
                break
            except PermissionError:
                if attempt == 19:
                    raise
                time.sleep(0.5)
        return version

    def _write(self, history: list[str]) -> None:
        data = {"version": history[-1], "history": history,
                "activated_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
        tmp = self.root / "current.json.tmp"
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self.root / "current.json")        # 한 번에 바뀜 (읽는 쪽이 반쯤 쓴 파일을 보지 않음)

    def activate(self, version: str) -> None:
        if not (self.root / version).is_dir():
            raise FileNotFoundError(version)
        h = [v for v in self.history() if v != version] + [version]
        self._write(h)

    def rollback(self) -> str | None:
        """이전 버전으로. 되돌릴 게 없으면 None (지금 그대로)"""
        h = self.history()
        if len(h) < 2:
            return None
        self._write(h[:-1])
        return h[-2]

    def archive_old(self) -> list[str]:
        """최신 keep 개 + 지금 · 이전 버전은 남기고 나머지는 _보관 으로 이동"""
        keep = set(self.versions()[-self.keep:]) | {self.current(), self.previous()}
        moved = []
        for v in self.versions():
            if v not in keep:
                (self.root / ARCHIVE).mkdir(exist_ok=True)
                shutil.move(str(self.root / v), str(self.root / ARCHIVE / v))
                moved.append(v)
        return moved
