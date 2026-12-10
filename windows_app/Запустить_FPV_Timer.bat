@echo off
chcp 65001 >nul
cd /d "%~dp0"
if not exist ".venv" (
  py -3 -m venv .venv
)
call ".venv\Scripts\activate.bat"
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
if errorlevel 1 (
  echo.
  echo Ошибка установки зависимостей.
  pause
  exit /b 1
)
python fpv_timer.py
if errorlevel 1 pause
