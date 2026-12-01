@echo off
rem mo-ex-cite - quick start (venv and build already exist)
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    echo Run start.bat first.
    exit /b 1
)
if not exist "frontend\dist\index.html" (
    echo Frontend not built. Run start.bat first.
    exit /b 1
)
start "" http://127.0.0.1:8000
cd backend
..\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
