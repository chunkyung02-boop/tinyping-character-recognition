"""재학습 한 회차 — 가짜 WAS · 캐글 · 판별 서버로 흐름 시험 (진짜 캐글은 리허설에서)"""
import json
import threading

from pipeline import Pipeline, State
from registry import Registry
from settings import Settings

CLASSES = ["뽀송핑", "고마핑"]


class FakeWas:
    def __init__(self, new=40, fail=False):
        self.new, self.fail, self.logs = new, fail, []

    def training_data(self, since, daily_cap, test_ratio, sign=True, link_hours=6):
        if self.fail:
            raise RuntimeError("WAS 재료 요청 실패 (503)")
        items = [{"req_id": f"r{i}", "created_at": f"2026-09-28T0{i % 10}:00:00+00:00", "label": "뽀송핑",
                  "split": "train", "url": "https://x"} for i in range(self.new)]
        return {"items": items, "classes": CLASSES, "dropped": {"unknown_name": 1}, "new_names": {"피카츄": 1},
                "counts": {"new": self.new, "train": self.new, "test": 0, "kept": self.new}}

    def log_run(self, row):
        self.logs.append(dict(row))
        return True

    def statuses(self):
        return [r["status"] for r in self.logs]


class FakeKaggle:
    username = "me"

    def __init__(self, ready=True, final="complete", result=None, block=None, has_dataset=True):
        self.ready, self.final, self.result, self.block = ready, final, result, block
        self.has_dataset = has_dataset
        self.pushed, self.uploads = [], []

    def push(self, folder):
        self.pushed.append(folder)
        assert (folder / "retrain.ipynb").exists()

    def status(self):
        if self.block:
            self.block.wait(5)
        return self.final

    def output(self, dest):
        dest.mkdir(parents=True, exist_ok=True)
        (dest / "model").mkdir(exist_ok=True)
        (dest / "model" / "config.json").write_text("{}", encoding="utf-8")
        (dest / "lda64.joblib").write_bytes(b"x")
        (dest / "smoke").mkdir(exist_ok=True)
        if self.result is not None:
            (dest / "result.json").write_text(json.dumps(self.result), encoding="utf-8")
        return dest

    def dataset_upload(self, folder, slug, title, message, create=False):
        assert create is False                           # trainer 는 데이터셋을 새로 만들지 않음
        if not self.has_dataset:
            raise RuntimeError(f"캐글 데이터셋 {slug} 이(가) 아직 없어요")
        self.uploads.append((slug, message))


class FakeInfer:
    def __init__(self, ok=True):
        self.ok, self.calls = ok, []

    def reload(self, version, dry_run=False):
        self.calls.append(version + (":dry" if dry_run else ""))
        return {"ok": True, "version": version} if self.ok else {"ok": False, "reason": "시험 판별이 달라요"}


def scores(**kw):
    base = {"orig_macro_f1": 97.6, "orig_real_acc": 93.7, "user_acc": None, "direct_precision": 99.9}
    return {**base, **kw}


def good_result(cand=None):
    return {"classes": CLASSES, "graded_against": "v001", "n": {"user_test": 0}, "train_seconds": 900, "gpu": "T4",
            "current": scores(), "candidate": scores(**(cand or {}))}


def make(tmp_path, was=None, kaggle=None, infer=None, cfg=None):
    reg = Registry(tmp_path / "serving")
    seed = tmp_path / "seed"
    (seed / "model").mkdir(parents=True)
    (seed / "model" / "config.json").write_text("{}", encoding="utf-8")
    (seed / "lda64.joblib").write_bytes(b"x")
    (seed / "smoke").mkdir()
    (seed / "smoke" / "expected.json").write_text('{"s1.jpg": "뽀송핑"}', encoding="utf-8")
    reg.activate(reg.install(seed))
    p = Pipeline(cfg or Settings(), was or FakeWas(), kaggle or FakeKaggle(result=good_result()), reg,
                 infer or FakeInfer(), State(tmp_path / "state.json"), tmp_path / "work", sleep=lambda s: None)
    return p, reg


def test_schedule_skips_when_too_few_new_photos(tmp_path):
    was = FakeWas(new=29)
    p, reg = make(tmp_path, was=was)
    r = p.run("schedule")
    assert r["status"] == "skipped" and "29/30" in r["reason"]
    assert was.statuses()[-1] == "skipped" and reg.current() == "v001"


def test_manual_runs_with_few_photos_but_not_zero(tmp_path):
    p, _ = make(tmp_path, was=FakeWas(new=0))
    assert p.run("manual")["status"] == "skipped"
    p, _ = make(tmp_path / "b", was=FakeWas(new=3))
    assert p.run("manual")["status"] == "deployed"


def test_full_run_deploys_new_version_and_records_steps(tmp_path):
    was, kg, inf = FakeWas(), FakeKaggle(result=good_result()), FakeInfer()
    p, reg = make(tmp_path, was=was, kaggle=kg, infer=inf)
    r = p.run("schedule")
    assert r["status"] == "deployed" and r["model_version"] == "v002"
    assert reg.current() == "v002" and inf.calls == ["v002"]
    assert list(dict.fromkeys(was.statuses())) == ["checking", "preparing", "training", "grading", "deployed"]
    assert was.logs[-1]["gate"]["keep_old"]["ok"] is True and was.logs[-1]["metrics"]["candidate"]
    assert kg.uploads == [("tiniping-current-model", "v002")]
    assert (reg.root / "v002" / "result.json").exists()
    assert p.state.get("last_cutoff") == "2026-09-28T09:00:00+00:00"
    assert "_cfg" not in was.logs[-1]


def test_rehearsal_never_deploys_and_keeps_cutoff(tmp_path):
    p, reg = make(tmp_path)                                  # 결과는 기준 통과
    r = p.run("rehearsal", force=True, overrides={"EPOCHS": 1})
    assert r["status"] == "rejected" and "리허설" in r["reason"]
    assert reg.current() == "v001" and reg.versions() == ["v001"]
    assert p.state.get("last_cutoff") is None
    params = json.loads((tmp_path / "work" / r["run_id"] / "kernel" / "retrain.ipynb").read_text(encoding="utf-8"))
    assert '"EPOCHS": 1' in "".join(params["cells"][1]["source"])


def test_rejected_run_keeps_current_model(tmp_path):
    kg = FakeKaggle(result=good_result(cand={"orig_macro_f1": 90.0}))
    p, reg = make(tmp_path, kaggle=kg)
    r = p.run("manual")
    assert r["status"] == "rejected" and "예전 실력" in r["reason"]
    assert reg.current() == "v001" and reg.versions() == ["v001"]


def test_kaggle_error_or_missing_result_fails_safely(tmp_path):
    p, reg = make(tmp_path, kaggle=FakeKaggle(final="error"))
    r = p.run("manual")
    assert r["status"] == "failed" and "error" in r["reason"] and reg.current() == "v001"
    assert p.state.get("fail_streak") == 1
    p, reg = make(tmp_path / "b", kaggle=FakeKaggle(result=None))
    assert p.run("manual")["status"] == "failed"


def test_reload_failure_keeps_current_model(tmp_path):
    p, reg = make(tmp_path, infer=FakeInfer(ok=False))
    r = p.run("manual")
    assert r["status"] == "failed" and "교체 실패" in r["reason"]
    assert reg.current() == "v001"


def test_no_kaggle_keys_or_was_down_fail_without_crash(tmp_path):
    p, _ = make(tmp_path, kaggle=FakeKaggle(ready=False))
    assert "캐글 연결 전" in p.run("manual")["reason"]
    p, _ = make(tmp_path / "b", was=FakeWas(fail=True))
    r = p.run("manual")
    assert r["status"] == "failed" and "WAS" in r["reason"]


def test_second_run_while_running_is_refused(tmp_path):
    gate_open = threading.Event()
    p, _ = make(tmp_path, kaggle=FakeKaggle(result=good_result(), block=gate_open))
    t = threading.Thread(target=p.run, args=("manual",))
    t.start()
    for _ in range(100):
        if p.running and p.running["stage"] == "training":
            break
        threading.Event().wait(0.02)
    assert p.run("manual")["code"] == 409 and p.rollback()["code"] == 409
    gate_open.set()
    t.join(5)
    assert p.running is None


def test_rollback_goes_to_previous_and_records(tmp_path):
    was, inf = FakeWas(), FakeInfer()
    p, reg = make(tmp_path, was=was, infer=inf)
    assert p.rollback()["code"] == 400                   # 이전 버전 없음
    p.run("manual")
    r = p.rollback()
    assert r == {"ok": True, "version": "v001", "from": "v002"}
    assert reg.current() == "v001" and was.statuses()[-1] == "rolled_back"


def test_deploy_without_kaggle_dataset_keeps_new_model_and_notes_it(tmp_path):
    kg = FakeKaggle(result=good_result(), has_dataset=False)
    p, reg = make(tmp_path, kaggle=kg)
    r = p.run("manual")
    assert r["status"] == "deployed" and reg.current() == "v002"
    assert "갱신 실패" in r["reason"] and kg.uploads == []
    assert p.state.get("publish")["ok"] is False


def model_zip(tmp_path, lda=True, labels=("뽀송핑", "고마핑")):
    import zipfile
    z = tmp_path / "up.zip"
    with zipfile.ZipFile(z, "w") as f:
        f.writestr("my_model/config.json", json.dumps({"id2label": {str(i): n for i, n in enumerate(labels)}}))
        f.writestr("my_model/model.safetensors", b"w")
        f.writestr("my_model/preprocessor_config.json", "{}")
        if lda:
            f.writestr("lda64.joblib", b"x")
    return z


def test_upload_registers_checks_but_does_not_activate(tmp_path):
    was, inf = FakeWas(), FakeInfer()
    p, reg = make(tmp_path, was=was, infer=inf)
    r = p.register_upload(model_zip(tmp_path), "내모델.zip")
    assert r["ok"] and r["version"] == "v002" and r["warnings"] == []
    assert reg.current() == "v001" and inf.calls == ["v002:dry"]
    assert (reg.root / "v002" / "smoke" / "expected.json").exists()
    meta = reg.meta("v002")
    assert meta["source"] == "upload" and meta["filename"] == "내모델.zip" and meta["check"]["ok"]
    assert was.statuses()[-1] == "uploaded"


def test_upload_without_lda_warns_and_bad_files_are_refused(tmp_path):
    p, reg = make(tmp_path)
    r = p.register_upload(model_zip(tmp_path, lda=False, labels=("뽀송핑",)), "a.zip")
    assert r["ok"] and any("lda64" in w for w in r["warnings"])
    bad = tmp_path / "bad.zip"
    bad.write_bytes(b"not zip")
    assert p.register_upload(bad, "bad.zip")["code"] == 400


def test_upload_failing_check_is_kept_but_not_active(tmp_path):
    p, reg = make(tmp_path, infer=FakeInfer(ok=False))
    r = p.register_upload(model_zip(tmp_path), "a.zip")
    assert r["code"] == 422 and reg.current() == "v001" and "v002" in reg.versions()


def test_activate_swaps_and_validates_version(tmp_path):
    was, inf = FakeWas(), FakeInfer()
    p, reg = make(tmp_path, was=was, infer=inf)
    p.register_upload(model_zip(tmp_path), "a.zip")
    assert p.activate("v009")["code"] == 404
    assert p.activate("v001")["code"] == 400
    r = p.activate("v002")
    assert r == {"ok": True, "version": "v002", "from": "v001"} and reg.current() == "v002"
    assert was.statuses()[-1] == "deployed" and p.state.get("fail_streak", 0) == 0
    assert p.rollback()["version"] == "v001"


def test_running_records_when_each_stage_started(tmp_path):
    seen = []

    class SpyWas(FakeWas):
        def log_run(self, row):
            if p.running:
                seen.append(dict(p.running))
            return super().log_run(row)

    was = SpyWas()
    p, _ = make(tmp_path, was=was)
    p.run("manual")
    stages = [s["stage"] for s in seen]
    assert "training" in stages and "grading" in stages
    assert all(s.get("stage_at") for s in seen)
    first = {s["stage"]: s["stage_at"] for s in reversed(seen)}
    assert first["checking"] <= first["training"] <= first["grading"]
