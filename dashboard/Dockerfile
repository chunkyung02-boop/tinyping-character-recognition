# 운영 대시보드 — 지표 화면만 (데이터는 WAS /api/ops/… 를 통해서만 받음, DB 직접 접속 없음)
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
RUN pip install fastapi==0.141.1 "uvicorn[standard]==0.54.0" plotly==7.1.0 pandas==3.0.5 numpy==2.5.3 \
        pillow==12.3.0 requests==2.34.2

WORKDIR /app/dashboard
COPY dashboard/server.py ./
COPY dashboard/static ./static
COPY dashboard/assets ./assets

ENV WAS_URL=http://web:8765
EXPOSE 8501
CMD ["python", "-m", "uvicorn", "server:app", "--host", "0.0.0.0", "--port", "8501"]
