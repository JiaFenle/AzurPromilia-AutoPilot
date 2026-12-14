@echo off
chcp 65001 >nul
setlocal
net session >nul 2>&1
if %errorlevel% neq 0 (
    powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
    exit /b
)
cd /d "%~dp0"
if exist "%~dp0.venv\Scripts\pythonw.exe" (
    set "PYTHONW=%~dp0.venv\Scripts\pythonw.exe"
) else if exist "%~dp0..\.venv\Scripts\pythonw.exe" (
    set "PYTHONW=%~dp0..\.venv\Scripts\pythonw.exe"
) else (
    set "PYTHONW=pythonw"
)
if exist "%~dp0..\data" (
    start "" "%PYTHONW%" "%~dp0app_desktop.py" --real --data-root "%~dp0..\data"
) else (
    start "" "%PYTHONW%" "%~dp0app_desktop.py" --real
)
