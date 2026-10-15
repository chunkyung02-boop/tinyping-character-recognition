@echo off
chcp 65001 >nul
cd /d "%~dp0"
docker compose down
echo 도커 서버를 껐어요. (사용 기록은 남아 있어요)
pause
