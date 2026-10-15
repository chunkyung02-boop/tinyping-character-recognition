# 재학습 서버 (trainer) — 지휘만 함: 새벽 확인 · 캐글 실행 · 결과 받기 · 교체 기준 · 판별 서버에 교체 신호 (GPU 안 씀)
# 빌드: 프로젝트 폴더에서  docker compose build   (docker-compose.yml 참고)
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
RUN pip install fastapi==0.141.1 "uvicorn[standard]==0.54.0" requests==2.34.2 kaggle==2.2.4

WORKDIR /app/trainer
COPY trainer/*.py ./
COPY trainer/kaggle/retrain.py ./kaggle/retrain.py

ENV STATE_DIR=/app/state \
    MODEL_ROOT=/models \
    WAS_URL=http://web:8765 \
    INFER_URL=http://inference:8010 \
    KAGGLE_CONFIG_DIR=/app/state/kaggle
EXPOSE 8020
CMD ["python", "-m", "uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8020"]
