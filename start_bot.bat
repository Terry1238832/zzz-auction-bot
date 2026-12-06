@echo off
cd /d "%~dp0"
set "PYEXE=%LOCALAPPDATA%\Programs\Python\Python311\python.exe"
if not exist "%PYEXE%" set "PYEXE=python"
echo Starting ZZZ 3.4 Auction Tycoon Bot...
"%PYEXE%" "%~dp0main.py"
if %errorlevel% neq 0 pause
