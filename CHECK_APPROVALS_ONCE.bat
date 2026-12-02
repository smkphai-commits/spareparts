@echo off
setlocal
cd /d "%~dp0"
title SMK-PH Approval Mailbox Check
if not exist ".venv\Scripts\python.exe" (
  echo ERROR: Project environment is missing. Run INSTALL_WINDOWS.bat first.
  pause
  exit /b 1
)
".venv\Scripts\python.exe" approval_processor.py --once
if errorlevel 1 pause
endlocal
