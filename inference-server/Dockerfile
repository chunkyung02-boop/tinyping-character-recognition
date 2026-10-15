# 추론 서버 (DL 판별 + ML 비슷한 핑 추천) — 68종 모델을 이미지 안에 포함 (재학습 버전이 없을 때 쓰는 안전망)
# 맡은 일: 판별만 + 재학습 서버 신호로 모델 묶음 교체. DB 접속·기록·사용자 데이터 없음 (WAS가 맡음)
# 빌드: 프로젝트 폴더에서  docker compose build   (docker-compose.yml 참고)
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1

# torch: GPU(CUDA 12.6)용. GPU가 없으면 자동으로 CPU로 계산 (느려짐)
RUN pip install torch==2.14.0 --index-url https://download.pytorch.org/whl/cu126
# 이미지 전처리기(AutoImageProcessor)가 torchvision 을 요구함
RUN pip install torchvision==0.29.0 --index-url https://download.pytorch.org/whl/cu126

# 나머지 라이브러리 — PC에서 동작 확인한 버전 그대로
RUN pip install fastapi==0.141.1 "uvicorn[standard]==0.54.0" python-multipart==0.0.32 python-dotenv==1.2.3 \
        transformers==5.16.1 pillow==12.3.0 numpy==2.5.3 scikit-learn==1.9.0 joblib==1.5.3

WORKDIR /app
COPY models/teeniping_siglip2_68 /app/models/teeniping_siglip2_68
COPY ml/v2/lda64.joblib /app/ml/v2/lda64.joblib
COPY inference-server/*.py /app/inference-server/

WORKDIR /app/inference-server
ENV MODEL_DIR=/app/models/teeniping_siglip2_68 \
    ML_MODEL=/app/ml/v2/lda64.joblib \
    MODEL_ROOT=/models
# /models = 재학습 버전 폴더 (docker-compose 가 ./models/serving 을 읽기 전용으로 연결). 비었으면 위 이미지 안 모델로 켜짐

EXPOSE 8010
HEALTHCHECK --interval=15s --timeout=5s --start-period=60s --retries=5 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8010/health', timeout=4)"
CMD ["python", "-m", "uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8010"]
