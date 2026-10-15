"""테스트 트래픽 — test 사진을 실제 서버에 보내서 진짜 기록을 쌓음 (대시보드 확인용)

실행:  python test_traffic.py              (서버가 켜져 있어야 함, 기본 300장)
      python test_traffic.py --n 1000 --delay 0.2

- 사진: ml/data/meta.csv 의 test 사진 (모델이 학습에 안 쓴 사진) 중 무작위
- 사용자: test_user_01 ~ test_user_NN 을 무작위로 배정 → 대시보드의 유저 수
- 피드백: needs_review(애매함) 인 경우에만, 앱이 후보를 보여주고 사용자가 정답을 고른 상황을 가정해 정답을 보냄
- 모든 기록은 source = "test_replay" 로 저장 → 대시보드에서 실제 사용자 기록과 구분됨
"""
import argparse
import random
import sys
import time
from pathlib import Path

import pandas as pd
import requests

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parents[1]
SOURCE = "test_replay"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8010")
    ap.add_argument("--n", type=int, default=300, help="보낼 사진 수")
    ap.add_argument("--users", type=int, default=12, help="가상 사용자 수")
    ap.add_argument("--delay", type=float, default=0.0, help="요청 사이 쉬는 시간(초)")
    ap.add_argument("--seed", type=int, default=42)
    a = ap.parse_args()

    meta = pd.read_csv(ROOT / "ml" / "data" / "meta.csv")
    test = meta[meta["split"] == "test"].sample(n=a.n, random_state=a.seed, replace=a.n > (meta["split"] == "test").sum())
    rng = random.Random(a.seed)
    users = [f"test_user_{i:02d}" for i in range(1, a.users + 1)]

    ok = review = wrong = fb = 0
    t0 = time.time()
    for i, r in enumerate(test.itertuples(), 1):
        path = Path(r.path)
        with open(path, "rb") as f:
            res = requests.post(f"{a.url}/predict", files={"file": (path.name, f)},
                                data={"user_id": rng.choice(users), "source": SOURCE}, timeout=30)
        if res.status_code != 200:
            print(f"\n  실패 {res.status_code}: {path.name} {res.text[:80]}")
            continue
        out = res.json()
        ok += 1
        correct = out["name"] == r.char
        wrong += not correct
        if out["needs_review"]:
            review += 1
            requests.post(f"{a.url}/feedback", json={"log_id": out["log_id"], "is_correct": correct,
                                                    "correct_name": None if correct else r.char, "source": SOURCE}, timeout=10)
            fb += 1
        if i % 50 == 0 or i == a.n:
            print(f"\r  {i}/{a.n}장 전송 ({time.time() - t0:.0f}초)", end="", flush=True)
        if a.delay:
            time.sleep(a.delay)

    print(f"\n완료: 성공 {ok}장 · 오답 {wrong}장 · 검토필요 {review}장 · 피드백 {fb}건 → 대시보드에서 확인")


if __name__ == "__main__":
    main()
