@echo off
setlocal
title Electronic Component BOM Optimizer - Silicon Pen
cd /d "%~dp0"

where python >nul 2>nul
if errorlevel 1 (
    echo [ERROR] Python is not installed or not in PATH.
    echo Please install Python 3.11+ from https://www.python.org/downloads/
    pause
    exit /b 1
)

if not exist ".venv" (
    echo [1/3] Creating virtual environment...
    python -m venv .venv
    if errorlevel 1 (
        echo [ERROR] Failed to create virtual environment.
        pause
        exit /b 1
    )
)

call ".venv\Scripts\activate.bat"

echo [2/3] Installing/updating Python dependencies...
python -m pip install --upgrade pip >nul
pip install -r requirements.txt
if errorlevel 1 (
    echo [ERROR] Dependency installation failed.
    pause
    exit /b 1
)

python -c "import playwright" >nul 2>nul
if errorlevel 1 (
    echo.
    set /p INSTALL_PW="Install Playwright + Chromium for full Robu.in support? (y/N): "
    if /i "%INSTALL_PW%"=="y" (
        pip install playwright
        playwright install chromium
    )
)

echo [3/3] Starting BOM Cost Optimizer...
streamlit run app.py
pause
