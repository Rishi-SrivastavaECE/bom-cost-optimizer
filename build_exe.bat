@echo off
setlocal
title Build Windows EXE - BOM Cost Optimizer
cd /d "%~dp0"

echo [1/2] Ensuring build dependencies are installed...
pip install -r requirements.txt
pip install pyinstaller playwright

echo [2/2] Building BOMCostOptimizer.exe + zip...
python build_exe.py
if errorlevel 1 (
    echo [ERROR] Build failed.
    pause
    exit /b 1
)

echo.
echo Done! Upload dist\BOM_Cost_Optimizer_Windows.zip to GitHub Releases.
pause
