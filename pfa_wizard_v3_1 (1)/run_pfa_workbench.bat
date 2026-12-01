@echo off
setlocal
cd /d "%~dp0"

echo ==================================================
echo   PFA Closed-Loop Workbench v3.1 Launcher
echo ==================================================

python --version >nul 2>&1
if errorlevel 1 (
    echo [ERROR] Python is not installed or not in PATH.
    pause
    exit /b 1
)

python -c "import PySide6" >nul 2>&1
if errorlevel 1 (
    echo [INFO] Installing PySide6...
    pip install PySide6
    if errorlevel 1 (
        echo [ERROR] Failed to install PySide6.
        pause
        exit /b 1
    )
)

if not exist "reports" mkdir "reports"

python pfa_wizard_v3.py --db pfa_loop_v3.db --kb pfa_kb_expanded.json --out-dir reports
if errorlevel 1 (
    echo.
    echo [ERROR] Execution failed. Check the message above.
    pause
)
