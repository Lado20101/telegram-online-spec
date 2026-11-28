@echo off
chcp 65001 >nul
cd /d "%~dp0"

if exist ".venv\Scripts\python.exe" goto :run

set "PY_CMD="
if exist "%LOCALAPPDATA%\Programs\Python\Python312\python.exe" set "PY_CMD=%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
if "%PY_CMD%"=="" if exist "C:\Program Files\Python312\python.exe" set "PY_CMD=C:\Program Files\Python312\python.exe"
if "%PY_CMD%"=="" (
    python -c "import sys" >nul 2>&1
    if not errorlevel 1 set "PY_CMD=python"
)

if "%PY_CMD%"=="" (
    echo Error: Python 3.12 not found. Please install Python from python.org.
    pause
    exit /b 1
)

echo Creating Python virtual environment...
"%PY_CMD%" -m venv .venv
if errorlevel 1 (
    echo Failed to create virtual environment.
    pause
    exit /b 1
)

echo Installing dependencies...
".venv\Scripts\pip.exe" install -r requirements.txt
if errorlevel 1 (
    echo Failed to install dependencies.
    pause
    exit /b 1
)

:run
echo Starting TG Online Tracker at http://127.0.0.1:8080 ...
".venv\Scripts\python.exe" run.py
pause