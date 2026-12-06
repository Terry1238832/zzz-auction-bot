@echo off
net session >nul 2>&1
if %errorlevel% neq 0 (
    powershell -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
    exit /b
)
cd /d "%~dp0"
set "PYEXE=%LOCALAPPDATA%\Programs\Python\Python311\python.exe"
if not exist "%PYEXE%" set "PYEXE=python"
echo Starting ZZZ 3.4 Auction Tycoon Bot (Admin + Auto-Restart Supervisor)...
"%PYEXE%" "%~dp0supervisor.py"
if %errorlevel% neq 0 pause
