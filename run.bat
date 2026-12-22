@echo off
rem JMAK - Windows Agent : double-click launcher
chcp 65001 >nul
cd /d "%~dp0" || exit /b 1
set "PY=python"
if exist ".venv\Scripts\python.exe" set "PY=.venv\Scripts\python.exe"
"%PY%" app.py %*
