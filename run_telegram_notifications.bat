@echo off
setlocal
cd /d "%~dp0"
title SMK Telegram Daily Notification Scheduler
echo ============================================================
echo SMK Digital Machine Maintenance Checklist
echo Telegram daily notification scheduler
echo Project folder: %CD%
echo Log file: %CD%\telegram_notifications.log
echo Keep this window open while scheduled notifications are enabled.
echo Startup time: %DATE% %TIME%
echo ============================================================
echo.
if exist "venv\Scripts\python.exe" (
  echo Using project virtual environment Python...
  "venv\Scripts\python.exe" -u telegram_notifications.py --worker
  set "EXITCODE=%ERRORLEVEL%"
) else (
  echo Using system Python. If imports fail, install requirements or create venv.
  python -u telegram_notifications.py --worker
  set "EXITCODE=%ERRORLEVEL%"
)
echo.
echo Telegram notification worker stopped with exit code %EXITCODE%.
echo Review telegram_notifications.log and Admin -^> Telegram Notifications -^> Notification Activity Logs.
pause
exit /b %EXITCODE%
