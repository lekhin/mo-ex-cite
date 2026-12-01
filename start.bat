@echo off
rem ============================================================
rem  mo-ex-cite - first-time setup + start
rem  Creates .venv, installs deps, builds frontend, inits DB
rem  (demo data if no READONLY_TOKEN) and opens the app.
rem  Needs: uv (winget install astral-sh.uv), npm (nodejs.org).
rem ============================================================
setlocal
cd /d "%~dp0"
set PY=%~dp0.venv\Scripts\python.exe

if not exist ".venv\Scripts\python.exe" (
    echo [1/5] Creating venv ^(Python 3.13^)...
    uv venv .venv --python 3.13 || goto :err
)

echo [1/5] Installing python deps...
uv pip install -p .venv -r backend\requirements.txt || goto :err

if not exist "frontend\dist\index.html" (
    if not exist "frontend\node_modules" (
        echo [2/5] npm install...
        pushd frontend && call npm install --no-fund --no-audit & popd
        if errorlevel 1 goto :err
    )
    echo [2/5] Building frontend...
    pushd frontend && call npm run build & popd
    if errorlevel 1 goto :err
)

echo [3/5] Init database...
pushd backend
"%PY%" -m app init-db || goto :err

if not exist "..\data\invest.db" (
    echo [4/5] Seeding demo history ^(set READONLY_TOKEN in .env for real mode^)...
    "%PY%" -m app seed-demo || goto :err
) else (
    echo [4/5] Database exists - skipping seed.
)
popd

echo [5/5] Starting on http://127.0.0.1:8000  ^(Ctrl+C to stop^)
start "" http://127.0.0.1:8000
pushd backend
"%PY%" -m uvicorn app.main:app --host 127.0.0.1 --port 8000
popd
goto :eof

:err
echo.
echo ERROR - see messages above. Common causes:
echo   - uv not installed:    winget install astral-sh.uv
echo   - npm not installed:   https://nodejs.org/
exit /b 1
