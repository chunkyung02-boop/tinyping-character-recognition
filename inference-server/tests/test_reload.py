"""모델 묶음 교체 시험 — 가짜 모델로 규칙만 (진짜 모델 교체는 도커 통합 시험에서)"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import registry  # noqa: E402


def test_serving_target_reads_current_json(tmp_path):
    (tmp_path / "current.json").write_text(json.dumps({"version": "v003"}), encoding="utf-8")
    version, model_dir, ml = registry.serving_target(tmp_path)
    assert version == "v003"
    assert model_dir == tmp_path / "v003" / "model"
    assert ml == tmp_path / "v003" / "lda64.joblib"


def test_serving_target_missing_or_broken_is_none(tmp_path):
    assert registry.serving_target(tmp_path) is None
    (tmp_path / "current.json").write_text("{깨짐", encoding="utf-8")
    assert registry.serving_target(tmp_path) is None


def _smoke(tmp_path, expected):
    (tmp_path / "a.jpg").write_bytes(b"x")
    (tmp_path / "expected.json").write_text(json.dumps(expected, ensure_ascii=False), encoding="utf-8")
    return tmp_path


def test_smoke_passes_when_all_answers_match(tmp_path):
    folder = _smoke(tmp_path, {"a.jpg": "뽀송핑"})
    assert registry.smoke_check(object(), folder, lambda *a: {"name": "뽀송핑"}) is None


def test_smoke_fails_on_different_answer_or_error_or_missing(tmp_path):
    folder = _smoke(tmp_path, {"a.jpg": "뽀송핑"})
    assert "달라요" in registry.smoke_check(object(), folder, lambda *a: {"name": "고마핑"})

    def boom(*a):
        raise RuntimeError("깨진 파일")
    assert "오류" in registry.smoke_check(object(), folder, boom)
    assert "없어요" in registry.smoke_check(object(), tmp_path / "nope", lambda *a: {})


def test_reload_rejects_path_tricks():
    for bad in ("", "../etc", "v1/../../x", ".hidden", "a\\b"):
        assert registry.reload(bad, lambda *a: {})["ok"] is False


def test_reload_keeps_old_bundle_when_new_one_fails(tmp_path, monkeypatch):
    monkeypatch.setattr(registry, "MODEL_ROOT", tmp_path)
    old = registry.Bundle("v001", dl=None, ml=None)
    monkeypatch.setattr(registry, "_current", old)
    r = registry.reload("v009", lambda *a: {})          # 폴더 없음 → 읽기 실패
    assert r["ok"] is False and "읽기 실패" in r["reason"]
    assert registry.current() is old
