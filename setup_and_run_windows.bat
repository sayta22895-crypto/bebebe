@echo off
setlocal enabledelayedexpansion
cd /d "%~dp0"

echo [1/5] Checking Python...
set "PY_CMD="
where py >nul 2>nul && set "PY_CMD=py -3"
if not defined PY_CMD (
    where python >nul 2>nul && set "PY_CMD=python"
)
if not defined PY_CMD (
    echo Python 3 not found.
    echo Install Python 3.10+ from https://www.python.org/downloads/windows/
    pause
    exit /b 1
)

echo [2/5] Creating local virtual environment...
if not exist ".venv\Scripts\python.exe" (
    %PY_CMD% -m venv ".venv"
    if errorlevel 1 (
        echo Failed to create virtual environment.
        pause
        exit /b 1
    )
)

echo [3/5] Installing dependencies...
".venv\Scripts\python.exe" -m pip install --upgrade pip
if errorlevel 1 (
    echo Failed to upgrade pip.
    pause
    exit /b 1
)
".venv\Scripts\python.exe" -m pip install -r "requirements.txt"
if errorlevel 1 (
    echo Failed to install dependencies.
    pause
    exit /b 1
)

echo [4/5] Preparing .env...
if not exist ".env" (
    if exist ".env.example" (
        copy /Y ".env.example" ".env" >nul
        echo Created .env from .env.example
    ) else (
        echo .env not found and .env.example missing. Create .env manually.
    )
)

echo [5/5] Starting app...
".venv\Scripts\python.exe" "main.py"

endlocal
