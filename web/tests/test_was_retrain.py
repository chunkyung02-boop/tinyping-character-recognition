"""WAS 재학습 창구 — 토큰 없는 요청은 막히는지"""
import os

os.environ.setdefault("TRAINER_TOKEN", "t-test")
os.environ.setdefault("OPS_TOKEN", "o-test")
os.environ.setdefault("TRAINER_URL", "http://127.0.0.1:9")   # 없는 주소 → trainer 꺼짐 상태

from fastapi.testclient import TestClient  # noqa: E402

import was  # noqa: E402

client = TestClient(was.app)


def test_training_data_needs_trainer_token():
    assert client.get("/api/ops/training-data").status_code == 403
    assert client.get("/api/ops/training-data", headers={"X-Trainer-Token": "wrong"}).status_code == 403
    assert client.get("/api/ops/training-data", headers={"X-Ops-Token": "o-test"}).status_code == 403


def test_run_log_needs_trainer_token_and_run_id():
    assert client.post("/api/ops/retrain-runs", json={"run_id": "x"}).status_code == 403
    r = client.post("/api/ops/retrain-runs", json={}, headers={"X-Trainer-Token": "t-test"})
    assert r.status_code == 400


def test_dashboard_view_needs_ops_token_and_survives_trainer_down():
    assert client.get("/api/ops/retrain", headers={"X-Trainer-Token": "t-test"}).status_code == 403
    r = client.get("/api/ops/retrain", headers={"X-Ops-Token": "o-test"})
    assert r.status_code == 200
    assert r.json()["trainer"]["up"] is False


def test_buttons_need_ops_token_and_known_action():
    assert client.post("/api/ops/retrain/run").status_code == 403
    assert client.post("/api/ops/retrain/delete", headers={"X-Ops-Token": "o-test"}).status_code == 404
    assert client.post("/api/ops/retrain/run", headers={"X-Ops-Token": "o-test"}).status_code == 502


def test_review_and_model_upload_need_ops_token():
    assert client.get("/api/ops/review").status_code == 403
    assert client.post("/api/ops/review", json={"req_id": "x"}).status_code == 403
    assert client.post("/api/ops/model/upload", content=b"zip").status_code == 403
    assert client.post("/api/ops/model/activate", json={"version": "v002"}).status_code == 403
    h = {"X-Ops-Token": "o-test"}
    assert client.post("/api/ops/review", json={"req_id": "not-a-uuid"}, headers=h).status_code == 400
    assert client.post("/api/ops/model/upload", content=b"zip", headers=h).status_code == 502   # trainer 꺼짐
