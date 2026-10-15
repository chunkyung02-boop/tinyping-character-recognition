"""모델 버전 폴더 — 설치 · 교체 기록 · 되돌리기 · 오래된 버전 보관(이동)"""
import json

from registry import Registry


def fake_output(tmp_path, name="out"):
    d = tmp_path / name
    (d / "model").mkdir(parents=True)
    (d / "model" / "config.json").write_text("{}", encoding="utf-8")
    (d / "lda64.joblib").write_bytes(b"x")
    (d / "smoke").mkdir()
    return d


def test_install_numbers_versions_in_order(tmp_path):
    reg = Registry(tmp_path / "serving")
    assert reg.current() is None and reg.next_version() == "v001"
    assert reg.install(fake_output(tmp_path, "a")) == "v001"
    assert reg.install(fake_output(tmp_path, "b")) == "v002"
    assert (tmp_path / "serving" / "v002" / "model" / "config.json").exists()
    assert reg.versions() == ["v001", "v002"]


def test_activate_writes_current_json_and_history(tmp_path):
    reg = Registry(tmp_path)
    for n in ("a", "b"):
        reg.install(fake_output(tmp_path, n))
    reg.activate("v001")
    reg.activate("v002")
    data = json.loads((tmp_path / "current.json").read_text(encoding="utf-8"))
    assert data["version"] == "v002" and data["history"] == ["v001", "v002"]
    assert reg.current() == "v002" and reg.previous() == "v001"


def test_rollback_goes_back_one_step_each_time(tmp_path):
    reg = Registry(tmp_path)
    for n in ("a", "b", "c"):
        reg.install(fake_output(tmp_path, n))
    for v in ("v001", "v002", "v003"):
        reg.activate(v)
    assert reg.rollback() == "v002" and reg.current() == "v002"
    assert reg.rollback() == "v001" and reg.previous() is None
    assert reg.rollback() is None and reg.current() == "v001"


def test_archive_moves_old_versions_but_never_current_or_previous(tmp_path):
    reg = Registry(tmp_path, keep=2)
    for n in range(5):
        reg.install(fake_output(tmp_path, f"o{n}"))
    reg.activate("v001")
    reg.activate("v002")                 # 지금 v002, 이전 v001 → 둘 다 남아야 함
    moved = reg.archive_old()
    assert set(moved) == {"v003"}        # 최신 2개(v004·v005) + 지금·이전은 남음
    assert (tmp_path / "_보관" / "v003" / "lda64.joblib").exists()
    assert reg.versions() == ["v001", "v002", "v004", "v005"]
    assert reg.next_version() == "v006"  # 보관한 번호도 다시 쓰지 않음
