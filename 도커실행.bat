@echo off
chcp 65001 >nul
cd /d "%~dp0"
docker info >nul 2>&1 || (echo [!] 도커 데스크톱을 먼저 켜 주세요. & pause & exit /b)
echo 앱 화면 + 추론 서버 + 대시보드를 도커로 켭니다 (처음엔 10~20분)...
docker compose up -d --build
echo.
echo 앱 화면:   http://localhost:8765
echo 추론 서버: http://localhost:8010/docs
echo 대시보드:  http://localhost:8501
timeout /t 5 >nul
start "" http://localhost:8765
start "" http://localhost:8501
pause
