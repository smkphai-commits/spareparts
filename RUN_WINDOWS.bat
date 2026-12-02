@echo off
setlocal
cd /d "%~dp0"
title SMK-PH Spare Parts Inventory - V50 Profile-Only Mail
if not exist ".venv\Scripts\python.exe" (
  echo ERROR: Project environment is missing. Run INSTALL_WINDOWS.bat first.
  pause
  exit /b 1
)
if not exist "logs" mkdir "logs"
echo Stopping any older notification worker from this application folder so the updated code is loaded...
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0STOP_APPROVAL_PROCESSOR.ps1" >nul 2>&1
timeout /t 2 /nobreak >nul
echo Starting weekly-summary scheduler and pending stock-threshold alert retries in the background...
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0START_APPROVAL_PROCESSOR.ps1"
if errorlevel 1 (
  echo WARNING: The notification scheduler did not start. Check PowerShell/permissions and the logs folder.
  pause
)
echo Scheduler output is logged to:
echo   %~dp0logs\inventory_scheduler.log
echo   %~dp0logs\inventory_scheduler_error.log
echo Starting Streamlit inventory application...
"%~dp0.venv\Scripts\python.exe" -m streamlit run "%~dp0app.py" --server.port 8510
endlocal
