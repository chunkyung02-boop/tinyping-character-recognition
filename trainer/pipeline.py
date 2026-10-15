"""재학습 한 회차 — 확인 → 캐글 실행 → 결과 받기 → 교체 기준 → 교체 → 기록

상태 흐름: checking → skipped
                     → preparing → training → grading → deployed · rejected · failed
되돌리기:  rolled_back (trigger=rollback)
어떤 단계에서 실패해도 지금 서비스 모델은 그대로 (교체는 판별 서버가 시험 판별에 통과한 뒤에만)
"""
import json
import shutil
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import gate
import notebook
from kaggle_client import stage_current
from settings import Settings

KST = timezone(timedelta(hours=9))
KEEP_FILES = ("model", "lda64.joblib", "smoke", "result.json")


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class State:
    """trainer 가 기억할 것 (도커 볼륨 trainer-state): 마지막 확인 날짜 · 마지막 학습 기준 시각 · 연속 실패 · 마지막 회차"""

    def __init__(self, path: Path):
        self.path = Path(path)
        self._lock = threading.Lock()                          # 뒤에서 도는 작업과 동시에 써도 꼬이지 않게
        try:
            self.data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.data = {}

    def get(self, key, default=None):
        return self.data.get(key, default)

    def set(self, **kw) -> None:
        with self._lock:
            self.data.update(kw)
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(self.path)


class Pipeline:
    def __init__(self, cfg: Settings, was, kaggle, registry, infer, state: State, work: Path,
                 sleep=time.sleep, poll_seconds: int = 60):
        self.cfg, self.was, self.kaggle, self.reg, self.infer, self.state = cfg, was, kaggle, registry, infer, state
        self.work = Path(work)
        self.sleep, self.poll = sleep, poll_seconds
        self._lock = threading.Lock()
        self._pub_lock = threading.Lock()                     # 캐글 '지금 모델' 갱신은 한 번에 하나씩
        self.running: dict | None = None

    # ── 기록 ──
    def _save(self, rec: dict, **kw) -> None:
        rec.update(kw)
        if self.running is not None and self.running["stage"] != rec["status"]:
            self.running.update(stage=rec["status"], stage_at=now_iso())   # 대시보드 진행 막대의 '몇 분째'
        self.was.log_run({k: v for k, v in rec.items() if not k.startswith("_")})

    def _finish(self, rec: dict, status: str, **kw) -> dict:
        self._save(rec, status=status, finished_at=now_iso(), **kw)
        last = {k: rec.get(k) for k in ("run_id", "trigger", "status", "reason", "model_version", "finished_at")}
        if rec["trigger"] in ("schedule", "manual"):          # 연속 실패는 재학습 회차만 셈
            self.state.set(last_run=last, fail_streak=self.state.get("fail_streak", 0) + 1 if status == "failed" else 0)
        else:
            self.state.set(last_run=last)
        return rec

    # ── 한 회차 ──
    def run(self, trigger: str, force: bool = False, overrides: dict | None = None) -> dict:
        """force = 장수 조건 무시 · overrides = 캐글 학습 설정 덮어쓰기 (리허설용: {"EPOCHS": 1, …})"""
        if not self._lock.acquire(blocking=False):
            return {"ok": False, "code": 409, "reason": "이미 학습 중이에요"}
        run_id = datetime.now(KST).strftime("%Y%m%d_%H%M%S")
        rec = {"run_id": run_id, "trigger": trigger, "status": "checking", "started_at": now_iso(), "_cfg": overrides}
        self.running = {"run_id": run_id, "stage": "checking", "started_at": rec["started_at"],
                        "stage_at": rec["started_at"], "trigger": trigger}
        try:
            return self._run(rec, force)
        except Exception as e:  # 예상 못 한 오류 → 기록하고 지금 모델 유지
            return self._finish(rec, "failed", reason=f"{type(e).__name__}: {str(e)[:300]}")
        finally:
            self.running = None
            self._lock.release()

    def _run(self, rec: dict, force: bool) -> dict:
        cfg = self.cfg
        serving = self.reg.current()
        if not serving:
            return self._finish(rec, "failed", reason="서비스 모델 버전이 없어요 (setup_kaggle.py seed)")
        data = self.was.training_data(self.state.get("last_cutoff"), cfg.daily_cap, cfg.test_ratio,
                                      link_hours=cfg.link_hours)
        c = data["counts"]
        self._save(rec, n_new=c["new"], n_user_train=c["train"], n_user_test=c["test"], dropped=data["dropped"],
                   new_names=data["new_names"], prev_version=serving)
        self.state.set(pending={"new": c["new"], "at": now_iso()})
        if rec["trigger"] == "schedule" and c["new"] < cfg.min_new and not force:
            return self._finish(rec, "skipped", reason=f"새 사진 {c['new']}/{cfg.min_new}장")
        if rec["trigger"] in ("manual", "rehearsal") and c["new"] < 1 and not force:
            return self._finish(rec, "skipped", reason="지난 학습 이후 새 사진이 없어요")
        if not self.kaggle.ready:
            return self._finish(rec, "failed", reason="캐글 연결 전 (trainer/.env 의 KAGGLE_USERNAME · KAGGLE_API_TOKEN)")

        # 캐글에 올리고 실행
        self._save(rec, status="preparing")
        cutoff = max((i["created_at"] for i in data["items"]), default=None) or now_iso()
        params = {"run_id": rec["run_id"], "items": data["items"], "classes": data["classes"],
                  "serving_version": serving,
                  "cfg": {"EPOCHS": cfg.epochs, "USER_PER_CLASS": cfg.user_per_class, **(rec.get("_cfg") or {})}}
        kdir = notebook.write_kernel_dir(self.work / rec["run_id"] / "kernel", params, self.kaggle.username)
        self.kaggle.push(kdir)
        self._save(rec, status="training")

        deadline = time.monotonic() + cfg.kaggle_timeout_min * 60
        status = "queued"
        while status in ("queued", "running", "unknown"):
            if time.monotonic() > deadline:
                return self._finish(rec, "failed", reason=f"캐글 학습이 {cfg.kaggle_timeout_min}분을 넘었어요")
            self.sleep(self.poll)
            status = self.kaggle.status()
        if status != "complete":
            return self._finish(rec, "failed", reason=f"캐글 실행 {status} — 캐글 노트북 기록을 확인하세요")

        # 결과 받기 → 교체 기준
        self._save(rec, status="grading")
        out = self.kaggle.output(self.work / rec["run_id"] / "output")
        rehearsal = rec["trigger"] == "rehearsal"
        if not rehearsal:
            self.state.set(last_cutoff=cutoff)                # 이 사진들로는 학습을 마침 (보류돼도 같은 재료로 다시 안 돌림)
        try:
            result = json.loads((out / "result.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return self._finish(rec, "failed", reason="캐글 결과(result.json)가 없어요")
        g = gate.evaluate(result, serving, data["classes"], cfg)
        self._save(rec, metrics={"current": result["current"], "candidate": result["candidate"], "n": result.get("n")},
                   gate=g["rules"], train_seconds=result.get("train_seconds"), gpu=result.get("gpu"))
        if not g["pass"]:
            return self._finish(rec, "rejected", reason=("리허설 · " if rehearsal else "") + g["reason"])
        if rehearsal:                                         # 리허설은 흐름 확인용 — 절대 교체하지 않음
            return self._finish(rec, "rejected", reason="리허설 · 기준은 통과했지만 교체하지 않음")
        return self._deploy(rec, out, serving)

    def _deploy(self, rec: dict, out: Path, serving: str) -> dict:
        pack = self.work / rec["run_id"] / "pack"
        shutil.rmtree(pack, ignore_errors=True)
        pack.mkdir(parents=True)
        for name in KEEP_FILES:
            src = out / name
            if not src.exists():
                return self._finish(rec, "failed", reason=f"캐글 결과에 {name} 이(가) 없어요")
            (shutil.copytree if src.is_dir() else shutil.copy2)(src, pack / name)
        (pack / "version.json").write_text(json.dumps({"source": "retrain", "run_id": rec["run_id"], "created_at": now_iso()},
                                                      ensure_ascii=False), encoding="utf-8")
        version = self.reg.install(pack)
        r = self.infer.reload(version)
        if not r.get("ok"):
            return self._finish(rec, "failed", model_version=version, reason=f"교체 실패 (지금 모델 유지): {r.get('reason')}")
        self.reg.activate(version)
        note = self._publish_current(version)
        self.reg.archive_old()
        return self._finish(rec, "deployed", model_version=version, reason=note)

    def _publish_current(self, version: str) -> str | None:
        """다음 회차가 이 모델과 비교하도록 캐글 '지금 모델' 데이터셋 새 버전 (실패해도 교체는 유지)
        데이터셋이 없으면 새로 만들지 않음 — 처음 만드는 건 1회 준비(사용자 허락)에서만"""
        with self._pub_lock:
            if self.reg.current() != version:                 # 기다리는 사이 다른 버전으로 바뀜 → 그 버전 갱신이 따로 옴
                return None
            try:
                staged = stage_current(self.reg.root / version, version, self.work / "_current")
                self.kaggle.dataset_upload(staged, "tiniping-current-model", "tiniping-current-model", version)
                self.state.set(publish={"version": version, "ok": True, "at": now_iso()})
                return None
            except Exception as e:
                note = f"캐글 '지금 모델' 갱신 실패 — 다음 회차는 보류될 수 있어요: {str(e)[:150]}"
                self.state.set(publish={"version": version, "ok": False, "error": note, "at": now_iso()})
                return note

    # ── 관리자가 올린 모델 ── (기본은 자동 재학습, 이건 사람이 직접 만든 모델을 넣을 때)
    def register_upload(self, zip_path: Path, filename: str) -> dict:
        """zip → 새 버전 등록 → 판별 서버가 시험 판별만 (교체는 activate 에서 사람이 결정)"""
        if not self._lock.acquire(blocking=False):
            return {"ok": False, "code": 409, "reason": "학습 중에는 올릴 수 없어요"}
        rec = {"run_id": datetime.now(KST).strftime("%Y%m%d_%H%M%S") + "_up", "trigger": "upload",
               "status": "checking", "started_at": now_iso(), "prev_version": self.reg.current()}
        try:
            pack, warnings = self._unpack(Path(zip_path), self.work / rec["run_id"])
            version = self.reg.install(pack)
            check = self.infer.reload(version, dry_run=True)
            self.reg.set_meta(version, source="upload", filename=filename, created_at=now_iso(),
                              check={"ok": bool(check.get("ok")), "reason": check.get("reason")}, warnings=warnings)
            shutil.rmtree(self.work / rec["run_id"], ignore_errors=True)
            if not check.get("ok"):
                self._finish(rec, "failed", model_version=version, reason=f"올린 모델 시험 실패: {check.get('reason')}")
                return {"ok": False, "code": 422, "version": version, "reason": rec["reason"], "warnings": warnings}
            self._finish(rec, "uploaded", model_version=version,
                         reason="시험 판별 통과 — [교체]를 누르면 서비스에 적용" + (" · " + " · ".join(warnings) if warnings else ""))
            return {"ok": True, "version": version, "warnings": warnings, "check": check}
        except (ValueError, OSError) as e:
            self._finish(rec, "failed", reason=f"올린 파일 문제: {e}")
            return {"ok": False, "code": 400, "reason": str(e)}
        finally:
            self._lock.release()

    def _unpack(self, zip_path: Path, dest: Path) -> tuple[Path, list[str]]:
        import zipfile
        if not zipfile.is_zipfile(zip_path):
            raise ValueError("zip 파일이 아니에요")
        raw = dest / "raw"
        shutil.rmtree(dest, ignore_errors=True)
        raw.mkdir(parents=True)
        with zipfile.ZipFile(zip_path) as z:
            z.extractall(raw)                                  # '..' · 절대 경로는 zipfile 이 알아서 막음
        cfgs = [p for p in raw.rglob("config.json")
                if (p.parent / "model.safetensors").exists() or (p.parent / "pytorch_model.bin").exists()]
        if not cfgs:
            raise ValueError("config.json 과 model.safetensors 가 같은 폴더에 있어야 해요")
        src, warnings = cfgs[0].parent, []
        try:
            labels = json.loads((src / "config.json").read_text(encoding="utf-8"))["id2label"]
            names = [labels[str(i)] for i in range(len(labels))]
        except (ValueError, KeyError):
            raise ValueError("config.json 에 캐릭터 이름표(id2label)가 없어요")
        pack = dest / "pack"
        (pack / "model").mkdir(parents=True)
        for f in src.iterdir():
            if f.is_file():
                shutil.copy2(f, pack / "model" / f.name)
        cur = self.reg.root / (self.reg.current() or "")
        if not (pack / "model" / "preprocessor_config.json").exists():
            shutil.copy2(cur / "model" / "preprocessor_config.json", pack / "model" / "preprocessor_config.json")
            warnings.append("전처리 설정이 없어 지금 모델 것을 씀")
        lda = next(iter(raw.rglob("lda64.joblib")), None) or next(iter(raw.rglob("*.joblib")), None)
        if lda:
            shutil.copy2(lda, pack / "lda64.joblib")
        else:
            warnings.append("lda64.joblib 없음 — 비슷한 핑 추천 · 두 번째 의견 없이 동작")
        try:
            cur_labels = json.loads((cur / "model" / "config.json").read_text(encoding="utf-8"))["id2label"]
            if [cur_labels[str(i)] for i in range(len(cur_labels))] != names:
                warnings.append(f"캐릭터 목록이 지금 모델과 달라요 ({len(names)}종)")
        except (OSError, ValueError, KeyError):
            pass
        shutil.copytree(cur / "smoke", pack / "smoke")        # 확실히 맞혀야 하는 시험 사진 5장 (정답 = 실제 캐릭터)
        return pack, warnings

    def activate(self, version: str) -> dict:
        """관리자가 [교체]를 누름: 판별 서버 교체(시험 판별 포함) → 지금 버전으로 기록"""
        if not self._lock.acquire(blocking=False):
            return {"ok": False, "code": 409, "reason": "학습 중에는 교체할 수 없어요"}
        try:
            cur = self.reg.current()
            if version not in self.reg.versions():
                return {"ok": False, "code": 404, "reason": f"{version} 이(가) 없어요"}
            if version == cur:
                return {"ok": False, "code": 400, "reason": "이미 서비스 중인 버전이에요"}
            rec = {"run_id": datetime.now(KST).strftime("%Y%m%d_%H%M%S") + "_act", "trigger": "manual_swap",
                   "status": "checking", "started_at": now_iso(), "prev_version": cur}
            r = self.infer.reload(version)
            if not r.get("ok"):
                self._finish(rec, "failed", model_version=version, reason=f"교체 실패 (지금 모델 유지): {r.get('reason')}")
                return {"ok": False, "code": 502, "reason": rec["reason"]}
            self.reg.activate(version)
            self._finish(rec, "deployed", model_version=version, reason="관리자가 교체")
            if self.kaggle.ready:
                threading.Thread(target=self._publish_current, args=(version,), daemon=True).start()
            return {"ok": True, "version": version, "from": cur}
        finally:
            self._lock.release()

    # ── 되돌리기 ──
    def rollback(self) -> dict:
        if not self._lock.acquire(blocking=False):
            return {"ok": False, "code": 409, "reason": "학습 중에는 되돌릴 수 없어요"}
        try:
            cur, prev = self.reg.current(), self.reg.previous()
            if not prev:
                return {"ok": False, "code": 400, "reason": "되돌릴 이전 모델이 없어요"}
            rec = {"run_id": datetime.now(KST).strftime("%Y%m%d_%H%M%S") + "_rb", "trigger": "rollback",
                   "status": "checking", "started_at": now_iso(), "prev_version": cur}
            r = self.infer.reload(prev)
            if not r.get("ok"):
                self._finish(rec, "failed", model_version=prev, reason=f"되돌리기 실패 (지금 모델 유지): {r.get('reason')}")
                return {"ok": False, "code": 502, "reason": rec["reason"]}
            self.reg.rollback()
            self._finish(rec, "rolled_back", model_version=prev)
            if self.kaggle.ready:                              # 캐글 갱신(수백 MB)은 뒤에서 — 버튼은 바로 대답
                threading.Thread(target=self._publish_current, args=(prev,), daemon=True).start()
            return {"ok": True, "version": prev, "from": cur}
        finally:
            self._lock.release()
