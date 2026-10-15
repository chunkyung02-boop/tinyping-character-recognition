@echo off
chcp 65001 >nul
cd /d "%~dp0"
python -c "import fastapi" 2>nul || python -m pip install fastapi "uvicorn[standard]" python-multipart python-dotenv
start "" http://localhost:8010/health
python -m uvicorn main:app --host 127.0.0.1 --port 8010 --reload
pause
