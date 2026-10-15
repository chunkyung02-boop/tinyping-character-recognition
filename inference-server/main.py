"""추론 서버 입구 — 사진을 받아 판별만 합니다 (DB · 기록 · 사용자 데이터는 WAS가 맡음)

맡은 일:  사진 1장 → DL 판별(캐릭터 + 확신도 + 후보) + ML(두 번째 의견 · 닮은 핑) + 측정값(처리 시간 · 사진 크기 · 모델 버전)
          + 재학습 서버(trainer)가 보낸 "새 모델 읽어" 신호로 모델 묶음 교체 (시험 판별 통과할 때만, 서비스 중단 없음)
안 하는 일: 로그 저장, 사용자 기록, 캐릭터 정보 조회 → 모두 WAS(web/was.py)가 결과를 받아서 처리
실행:  서버실행.bat 더블클릭  (또는  python -m uvicorn main:app --port 8010)
확인:  http://localhost:8010/health   ·   http://localhost:8010/docs (테스트 화면)
"""
import os
from contextlib import asynccontextmanager

from dotenv import load_dotenv

load_dotenv()  # .env 값을 먼저 읽어야 model.py 가 MODEL_DIR 을 알 수 있음

from fastapi import Body, FastAPI, File, Form, Header, HTTPException, UploadFile  # noqa: E402
from fastapi.responses import JSONResponse  # noqa: E402

import inference  # noqa: E402
import registry  # noqa: E402

MAX_BYTES = 15 * 1024 * 1024
RELOAD_TOKEN = os.getenv("RELOAD_TOKEN", "")   # 재학습 서버만 모델 교체를 요청하도록


@asynccontextmanager
async def lifespan(app: FastAPI):
    registry.startup()  # 서버 켜질 때 모델 묶음(DL + ML) 1번 로딩
    yield


app = FastAPI(title="Tiniping Inference Server", version="1.1.0", lifespan=lifespan)


def model_version(b) -> str:
    return " + ".join(v for v in (b.dl.version, b.ml.version) if v)


@app.get("/health")
def health():
    """서버 + 모델 상태 확인"""
    b = registry.current()
    return {"status": "ok", "model": b.dl.info(), "ml": b.ml.info(), "serving": b.info()}


@app.get("/classes")
def classes():
    """모델이 아는 캐릭터 목록 (ID → 이름)"""
    return registry.current().dl.id2label


@app.post("/predict")
def predict(
    file: UploadFile = File(..., description="티니핑 이미지 (jpg/png/webp)"),
    top_k: int = Form(3, ge=1, le=10, description="후보 개수"),
):
    """이미지 1장 → 캐릭터 + 확신도 + 후보 (DL) + 닮은 핑 Top3 · 두 번째 의견 (ML) + 측정값

    needs_review 가 true 면 확실하지 않음 → 앱에서 답 대신 "혹시 이 중에 있나요?" 후보를 보여주세요.
    """
    data = file.file.read()
    if len(data) > MAX_BYTES:
        raise HTTPException(413, "이미지가 너무 커요 (최대 15MB)")
    b = registry.current()                      # 이 요청은 끝까지 이 묶음으로
    image: dict = {}
    try:
        result = inference.predict(data, image, top_k, b)
    except inference.BadImage as e:
        raise HTTPException(400, str(e))
    result["image"], result["model_version"] = image, model_version(b)   # WAS가 로그를 합칠 때 씀
    return result


@app.post("/admin/reload", include_in_schema=False)
def reload(version: str = Body(..., embed=True), dry_run: bool = Body(False, embed=True), x_reload_token: str = Header("")):
    """재학습 서버 전용: /models/<version> 을 읽어 시험 판별 → 통과하면 교체 (dry_run = 시험만)"""
    if not RELOAD_TOKEN or x_reload_token != RELOAD_TOKEN:
        raise HTTPException(403, "재학습 서버 전용")
    r = registry.reload(version, inference.predict, dry_run)
    return JSONResponse(r, 200 if r["ok"] else 422)
