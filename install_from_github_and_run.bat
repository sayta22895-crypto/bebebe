@echo off
setlocal EnableExtensions EnableDelayedExpansion

title Assistant Installer (No Admin)

REM ============================
REM Configure this before sharing
REM ============================
set "REPO_ZIP_URL=https://github.com/OWNER/REPO/archive/refs/heads/main.zip"
set "PROJECT_DIR_NAME=assistant_app"

echo ===============================================
echo   Assistant installer ^(Windows, no admin^)
echo ===============================================
echo.

where powershell >nul 2>nul
if errorlevel 1 (
  echo PowerShell is required but not found.
  pause
  exit /b 1
)

set "BASE_DIR=%cd%"
set "TARGET_DIR=%BASE_DIR%\%PROJECT_DIR_NAME%"
set "ZIP_PATH=%BASE_DIR%\project_download.zip"
set "TMP_UNZIP=%BASE_DIR%\_tmp_unzip_%RANDOM%%RANDOM%"

if exist "%TARGET_DIR%\main.py" (
  echo Existing project detected: "%TARGET_DIR%"
  choice /M "Reinstall project in this folder"
  if errorlevel 2 goto :SKIP_DOWNLOAD
)

echo [1/7] Downloading project archive...
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "try { Invoke-WebRequest -UseBasicParsing -Uri '%REPO_ZIP_URL%' -OutFile '%ZIP_PATH%' } catch { exit 1 }"
if errorlevel 1 (
  echo Failed to download archive.
  echo Check REPO_ZIP_URL inside this .bat file.
  pause
  exit /b 1
)

echo [2/7] Extracting archive...
if exist "%TMP_UNZIP%" rmdir /s /q "%TMP_UNZIP%"
mkdir "%TMP_UNZIP%" >nul 2>nul
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "try { Expand-Archive -Path '%ZIP_PATH%' -DestinationPath '%TMP_UNZIP%' -Force } catch { exit 1 }"
if errorlevel 1 (
  echo Failed to extract archive.
  pause
  exit /b 1
)

echo [3/7] Preparing project folder...
if exist "%TARGET_DIR%" rmdir /s /q "%TARGET_DIR%"
for /d %%D in ("%TMP_UNZIP%\*") do (
  xcopy "%%~fD" "%TARGET_DIR%\" /E /I /Y >nul
  goto :COPIED
)
echo Could not find extracted project folder.
pause
exit /b 1
:COPIED
if exist "%ZIP_PATH%" del /q "%ZIP_PATH%" >nul 2>nul
if exist "%TMP_UNZIP%" rmdir /s /q "%TMP_UNZIP%" >nul 2>nul

:SKIP_DOWNLOAD
if not exist "%TARGET_DIR%\main.py" (
  echo Project files not found in "%TARGET_DIR%".
  pause
  exit /b 1
)

echo [4/7] Checking Python...
set "PY_CMD="
where py >nul 2>nul && set "PY_CMD=py -3"
if not defined PY_CMD (
  where python >nul 2>nul && set "PY_CMD=python"
)
if not defined PY_CMD (
  echo Python 3.10+ not found.
  echo Install from: https://www.python.org/downloads/windows/
  pause
  exit /b 1
)

echo [5/7] Creating local virtual environment...
if not exist "%TARGET_DIR%\.venv\Scripts\python.exe" (
  %PY_CMD% -m venv "%TARGET_DIR%\.venv"
  if errorlevel 1 (
    echo Failed to create .venv
    pause
    exit /b 1
  )
)

echo [6/7] Installing dependencies...
"%TARGET_DIR%\.venv\Scripts\python.exe" -m pip install --upgrade pip
if errorlevel 1 (
  echo pip upgrade failed.
  pause
  exit /b 1
)
"%TARGET_DIR%\.venv\Scripts\python.exe" -m pip install -r "%TARGET_DIR%\requirements.txt"
if errorlevel 1 (
  echo Dependency installation failed.
  pause
  exit /b 1
)

echo [7/7] Configuring .env...
set "ENV_FILE=%TARGET_DIR%\.env"
if exist "%ENV_FILE%" (
  choice /M ".env exists. Overwrite with new API keys"
  if errorlevel 2 goto :RUN_APP
)

set "GEMINI_API_KEY="
set "GITHUB_TOKEN="
set "GITHUB_MODEL=openai/gpt-4.1"

echo.
echo Gemini API key setup:
echo Go to Google AI Studio, create API key, paste it here:
echo https://aistudio.google.com/app/api-keys
set /p GEMINI_API_KEY=Enter GEMINI_API_KEY: 

echo.
echo GitHub token setup:
echo GitHub -> Settings -> Developer settings -> Personal access tokens -> Tokens ^(classic^)
set /p GITHUB_TOKEN=Enter GITHUB_TOKEN: 
set /p GITHUB_MODEL=Enter GITHUB_MODEL [default: openai/gpt-4.1]: 
if "%GITHUB_MODEL%"=="" set "GITHUB_MODEL=openai/gpt-4.1"

(
  echo AI_PROVIDER=gemini
  echo USE_LOCAL_OCR=0
  echo USE_TTS=0
  echo GEMINI_API_KEY=%GEMINI_API_KEY%
  echo GEMINI_MODEL=gemini-flash-latest
  echo GITHUB_TOKEN=%GITHUB_TOKEN%
  echo GITHUB_MODEL=%GITHUB_MODEL%
  echo GITHUB_TEMPERATURE=1
  echo GITHUB_TOP_P=1
  echo GITHUB_MAX_TOKENS=4096
  echo GITHUB_TIMEOUT_S=70
  echo GITHUB_RETRIES=2
  echo WOLFRAM_APP_ID=
  echo WOLFRAM_TIMEOUT_S=12
  echo ASSISTANT_PEEK_OVERLAY=auto
) > "%ENV_FILE%"

:RUN_APP
echo.
echo Starting app...
cd /d "%TARGET_DIR%"
".venv\Scripts\python.exe" "main.py"

endlocal
