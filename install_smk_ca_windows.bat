@echo off
setlocal
cd /d "%~dp0"
if not exist ".https\SMK-Local-CA.crt" (
  echo Certificate authority not found. Run start_https.bat first.
  pause
  exit /b 1
)
net session >nul 2>&1
if errorlevel 1 (
  echo Requesting Administrator permission to trust the SMK local CA...
  powershell -NoProfile -ExecutionPolicy Bypass -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
  exit /b 0
)
certutil -addstore -f Root ".https\SMK-Local-CA.crt"
if errorlevel 1 (
  echo Failed to install the SMK local CA.
  pause
  exit /b 1
)
echo.
echo SMK Local CA is now trusted by Windows.
echo Fully close and reopen Chrome/Edge before testing HTTPS.
pause
