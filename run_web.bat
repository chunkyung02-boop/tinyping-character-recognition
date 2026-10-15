@echo off
chcp 65001 >nul
set PYTHONUTF8=1
cd /d "%~dp0"
echo 티니핑 스캐너를 켜는 중입니다... (모델 로딩 10~30초)
python web/app.py
pause
