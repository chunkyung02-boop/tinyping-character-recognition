@echo off
chcp 65001 >nul
cd /d "%~dp0"
python -c "import fastapi, uvicorn, plotly, pandas, PIL" 2>nul || python -m pip install fastapi "uvicorn[standard]" plotly pandas pillow requests
start "" http://localhost:8501
python -m uvicorn server:app --host 127.0.0.1 --port 8501
pause
