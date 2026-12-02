@echo off
setlocal EnableExtensions
cd /d "%~dp0"
title SMK-PH Spare Parts Inventory - Automatic Setup

echo.
echo ================================================================
echo  SMK-PH SPARE PARTS INVENTORY - AUTOMATIC WINDOWS SETUP
echo ================================================================
echo This setup installs Python packages, configures .env, and creates
echo the MySQL/MariaDB database and tables without dropping existing data.
echo.

if not exist "requirements.txt" (
  echo ERROR: requirements.txt was not found. Extract the complete ZIP first.
  pause
  exit /b 1
)

where py >nul 2>&1
if not errorlevel 1 (
  set "PYTHON_LAUNCHER=py -3"
) else (
  where python >nul 2>&1
  if errorlevel 1 (
    echo ERROR: Python was not found. Install Python 3.10 or newer, enable Add Python to PATH, then run this installer again.
    echo Download: https://www.python.org/downloads/windows/
    pause
    exit /b 1
  )
  set "PYTHON_LAUNCHER=python"
)

%PYTHON_LAUNCHER% -c "import sys; print('Detected Python', sys.version.split()[0]); raise SystemExit(0 if sys.version_info >= (3,10) else 1)"
if errorlevel 1 (
  echo ERROR: Python 3.10 or newer is required.
  pause
  exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
  echo.
  echo [1/5] Creating project virtual environment...
  %PYTHON_LAUNCHER% -m venv .venv
  if errorlevel 1 goto :fail
) else (
  echo [1/5] Existing project virtual environment found.
)

echo.
echo [2/5] Upgrading pip...
".venv\Scripts\python.exe" -m pip install --upgrade pip
if errorlevel 1 goto :fail

echo.
echo [3/5] Installing requirements.txt...
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 goto :fail

if not exist ".env" (
  echo.
  echo Creating local .env from .env.example...
  copy /Y ".env.example" ".env" >nul
  if errorlevel 1 goto :fail
) else (
  echo Existing .env found. It will not be overwritten.
)

echo.
echo [4/5] Configure the application...
echo The .env file contains database and email settings.
echo Set DB_HOST, DB_PORT, DB_NAME, DB_USER and DB_PASSWORD first.
echo For Gmail, use a Google App Password in SMTP_PASSWORD. Approval emails and IMAP polling are disabled.
echo Do not send .env or passwords to anyone.
echo.
notepad.exe "%~dp0.env"
echo.
echo After saving and closing Notepad, press any key to test DB setup and create missing tables.
pause >nul

echo.
echo [5/5] Creating database/tables and initial administrator...
".venv\Scripts\python.exe" first_run_setup.py
if errorlevel 1 goto :fail

echo.
echo ================================================================
echo Setup completed successfully.
echo - Start app: RUN_WINDOWS.bat
echo - Check approval replies once: CHECK_APPROVALS_ONCE.bat
echo - Default app port: 8510
echo ================================================================
echo.
choice /C YN /N /M "Start Streamlit now? [Y/N] "
if errorlevel 2 goto :done
call RUN_WINDOWS.bat

goto :done

:fail
echo.
echo SETUP FAILED. Review the error above.
echo Common causes: incorrect DB connection details, MariaDB not running,
echo or the DB account lacks CREATE DATABASE / CREATE TABLE permission.
echo Correct .env and run INSTALL_WINDOWS.bat again. Existing .env is preserved.
pause
exit /b 1

:done
endlocal
