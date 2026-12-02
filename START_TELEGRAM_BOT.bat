@echo off
setlocal
cd /d "%~dp0"
title SMK-PH Telegram Approval Bot
if not exist ".venv\Scripts\python.exe" (
  echo ERROR: Python environment missing. Run INSTALL_WINDOWS.bat first.
  pause
  exit /b 1
)
if not exist ".env" (
  echo ERROR: .env not found. Copy .env.example to .env and configure the database settings. Telegram profiles are configured in Administration -^> Telegram Setup.
  pause
  exit /b 1
)
.venv\Scripts\python.exe telegram_bot.py
if errorlevel 1 echo Telegram bot stopped with an error. Review the message above.
pause
endlocal
