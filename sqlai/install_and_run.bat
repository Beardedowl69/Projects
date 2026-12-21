@echo off
setlocal
title SQLAI - install and run
cd /d "%~dp0"

echo ============================================
echo   SQLAI - installation and launch
echo ============================================

where python >nul 2>nul
if errorlevel 1 (
    echo [ERROR] Python not found. Install Python 3.10+ from python.org
    echo         and enable "Add python.exe to PATH", then run this file again.
    pause
    exit /b 1
)

echo [1/4] Creating virtual environment...
if not exist ".venv" (
    python -m venv .venv
    if errorlevel 1 (
        echo [ERROR] Failed to create venv.
        pause
        exit /b 1
    )
)

call ".venv\Scripts\activate.bat"

echo [2/4] Installing dependencies...
python -m pip install --upgrade pip >nul
pip install -r requirements.txt
if errorlevel 1 (
    echo [ERROR] Failed to install dependencies. Check internet connection.
    pause
    exit /b 1
)

echo [3/4] Checking Ollama...
set "OLLAMA_EXE="
where ollama >nul 2>nul && set "OLLAMA_EXE=ollama.exe"
if not defined OLLAMA_EXE (
    if exist "%LOCALAPPDATA%\Programs\Ollama\ollama.exe" set "OLLAMA_EXE=%LOCALAPPDATA%\Programs\Ollama\ollama.exe"
)
if defined OLLAMA_EXE (
    tasklist /FI "IMAGENAME eq ollama app.exe" 2>nul | find /I "ollama" >nul
    if errorlevel 1 (
        tasklist /FI "IMAGENAME eq ollama.exe" 2>nul | find /I "ollama" >nul
        if errorlevel 1 (
            echo        Ollama is not running - starting it in background...
            start "Ollama" /min "%OLLAMA_EXE%" serve
            timeout /t 4 /nobreak >nul
        ) else (
            echo        Ollama is already running.
        )
    ) else (
        echo        Ollama is already running.
    )
) else (
    echo [WARN] Ollama not found. Install it from https://ollama.com
    echo        and run: ollama pull qwen3:8b
    echo        The app will still start, but chat requires Ollama.
)

echo [4/4] Starting server on http://127.0.0.1:5178 ...
start "" cmd /c "timeout /t 4 /nobreak >nul & start http://127.0.0.1:5178"
python app.py
pause
