@echo off
chcp 65001 >nul
cd /d "%~dp0"
where python >nul 2>nul
if errorlevel 1 (
    echo [ERROR] Python not found in PATH. Please install Python 3.10+ first.
    pause
    exit /b 1
)
echo Starting MeetingTask GUI client...
python src\gui.py %*
if errorlevel 1 (
    echo.
    echo [ERROR] Client exited abnormally. Check config.yaml, DEEPSEEK_API_KEY and network.
    pause
)
