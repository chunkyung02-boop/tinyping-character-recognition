"""캐글 리허설 — 작은 설정으로 한 바퀴 (교체하지 않음 · 지난 학습 기준 시각도 그대로)

실행: docker compose exec trainer python rehearsal.py [반복 수=1] [캐릭터당 원본 시험 사진=10]
기록: 대시보드 '재학습 기록'에 '리허설'로 남음
"""
import sys

from main import pipe

epochs = int(sys.argv[1]) if len(sys.argv) > 1 else 1
per_class = int(sys.argv[2]) if len(sys.argv) > 2 else 10
r = pipe.run("rehearsal", force=True, overrides={"EPOCHS": epochs, "MAX_ORIG_TEST_PER_CLASS": per_class})
print(r.get("status"), "|", r.get("reason"), "|", r.get("train_seconds"), "초 |", r.get("gpu"))
