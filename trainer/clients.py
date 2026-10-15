"""다른 서버와 대화 — WAS(재료 · 기록) · 판별 서버(교체 신호). 각자 토큰 헤더로만"""
import os

import requests


class WasClient:
    def __init__(self, url: str | None = None, token: str | None = None):
        self.url = (url or os.getenv("WAS_URL", "http://web:8765")).rstrip("/")
        self.headers = {"X-Trainer-Token": token if token is not None else os.getenv("TRAINER_TOKEN", "")}

    def training_data(self, since: str | None, daily_cap: int, test_ratio: float, sign: bool = True,
                      link_hours: int = 6) -> dict:
        r = requests.get(f"{self.url}/api/ops/training-data", headers=self.headers, timeout=120,
                         params={"since": since or None, "daily_cap": daily_cap, "test_ratio": test_ratio,
                                 "sign": str(sign).lower(), "link_hours": link_hours})
        if r.status_code != 200:
            raise RuntimeError(f"WAS 재료 요청 실패 ({r.status_code}): {r.text[:200]}")
        return r.json()

    def log_run(self, row: dict) -> bool:
        try:
            return requests.post(f"{self.url}/api/ops/retrain-runs", json=row, headers=self.headers, timeout=15).ok
        except requests.RequestException:
            return False


class InferClient:
    def __init__(self, url: str | None = None, token: str | None = None):
        self.url = (url or os.getenv("INFER_URL", "http://inference:8010")).rstrip("/")
        self.headers = {"X-Reload-Token": token if token is not None else os.getenv("RELOAD_TOKEN", "")}

    def reload(self, version: str, dry_run: bool = False) -> dict:
        """dry_run = 판별 서버가 읽고 시험 판별만 (교체 안 함)"""
        try:
            r = requests.post(f"{self.url}/admin/reload", json={"version": version, "dry_run": dry_run},
                              headers=self.headers, timeout=600)
            return r.json() if r.headers.get("content-type", "").startswith("application/json") else \
                {"ok": False, "reason": f"판별 서버 응답 {r.status_code}"}
        except requests.RequestException as e:
            return {"ok": False, "reason": f"판별 서버 연결 실패: {type(e).__name__}"}

    def serving(self) -> dict:
        try:
            return requests.get(f"{self.url}/health", timeout=3).json().get("serving", {})
        except (requests.RequestException, ValueError):
            return {}
