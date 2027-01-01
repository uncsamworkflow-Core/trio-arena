@echo off
cd /d "%~dp0"
if not exist .venv ( py -m venv .venv && .venv\Scripts\python -m pip install -r requirements.txt )
if errorlevel 1 ( echo Python 3.11 or newer is needed: https://www.python.org/downloads/ & pause & exit /b 1 )
.venv\Scripts\python -m arena %*
pause
