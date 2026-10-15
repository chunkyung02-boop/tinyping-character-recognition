# 티니핑고 WAS — 앱 화면을 내보내고 추론 서버와 이어 주는 중간 서버 (모델 없음, 가벼움)
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
RUN pip install fastapi==0.141.1 "uvicorn[standard]==0.54.0" requests==2.34.2 pillow==11.3.0

WORKDIR /app/web
COPY web/was.py web/supa.py web/logs.py web/images.py web/retrain_data.py web/review.py web/shop.py web/userstore.py web/characters.py web/character_map.py web/migrate_usage.py web/front_sv.html web/home-bg.webp web/icon-camera.png web/icon-scan.png ./
COPY dashboard/assets/thumbs /app/thumbs

ENV INFER_URL=http://inference:8010 \
    THUMB_DIR=/app/thumbs \
    OUTBOX=/app/data/outbox.jsonl
EXPOSE 8765
CMD ["python", "-m", "uvicorn", "was:app", "--host", "0.0.0.0", "--port", "8765"]
