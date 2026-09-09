# 티니핑 캐릭터 인식 & 굿즈 추천 서비스

사진 한 장으로 티니핑 캐릭터를 분류하고, 해당 캐릭터의 굿즈를 추천하는 AI Vision 서비스

## 서비스 흐름

📷 사진 업로드 → 🤖 캐릭터 분류 → 💗 결과 + Grad-CAM → 🛍️ 굿즈 추천

## 기술 스택

- **ML/DL**: PyTorch, torchvision, Grad-CAM
- **Data**: Albumentations, icrawler, Pillow
- **Web**: Streamlit (MVP) → FastAPI (고도화)
- **Deploy**: Docker, Streamlit Cloud

## 프로젝트 구조

```
├── data/
│   ├── raw/          # 수집된 원본 이미지 (캐릭터별 폴더)
│   └── processed/    # 전처리된 이미지 (train/val/test)
├── models/           # 학습된 모델 파일
├── notebooks/        # 실험용 Jupyter Notebook
├── src/              # 소스 코드
│   └── collect_images.py  # 이미지 수집 스크립트
├── results/          # 평가 결과, Grad-CAM 시각화
└── requirements.txt
```

## 대상 캐릭터 (시즌 1)

하츄핑 · 바로핑 · 해핑 · 아자핑 · 차차핑 · 무럭핑 · 방글핑 · 키키핑

## 설치 & 실행

```bash
pip install -r requirements.txt
python src/collect_images.py  # 이미지 수집
```

## 비고

이 프로젝트는 비상업적 학습/포트폴리오 목적으로 제작되었습니다.
티니핑 캐릭터의 저작권은 SAMG 엔터테인먼트에 있습니다.
