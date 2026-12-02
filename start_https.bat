@echo off
setlocal EnableExtensions
cd /d "%~dp0"

REM ============================================================
REM SMK Digital Machine Maintenance Checklist - Official HTTPS
REM Automatically trusts the SMK Local CA on this Windows server
REM so Chrome/Edge on the server do not show ERR_CERT_AUTHORITY_INVALID.
REM ============================================================

REM Check Administrator rights. If not elevated, restart this script once as Administrator.
net session >nul 2>&1
if errorlevel 1 (
    echo Requesting Administrator permission for HTTPS certificate trust...
    powershell -NoProfile -ExecutionPolicy Bypass -Command "Start-Process -FilePath '%ComSpec%' -ArgumentList '/c','\"%~f0\"' -Verb RunAs"
    exit /b 0
)

if not exist "venv\Scripts\python.exe" (
    echo ERROR: Python virtual environment was not found at venv\Scripts\python.exe
    pause
    exit /b 1
)

REM Generate/reuse the SMK Local CA and the server certificate with the current LAN IP in SAN.
"%~dp0venv\Scripts\python.exe" "%~dp0generate_https_cert.py"
if errorlevel 1 (
    echo.
    echo Failed to generate the HTTPS certificate.
    pause
    exit /b 1
)

REM Trust the SMK Local CA in the Windows Local Machine Root store.
if exist ".https\SMK-Local-CA.crt" (
    certutil -addstore -f Root ".https\SMK-Local-CA.crt" >nul
    if errorlevel 1 (
        echo.
        echo WARNING: Could not install the SMK Local CA into Windows Trusted Root.
        echo Run install_smk_ca_windows.bat manually as Administrator if needed.
    ) else (
        echo.
        echo SMK Local CA is trusted by Windows.
        echo Chrome/Edge on this PC should not show ERR_CERT_AUTHORITY_INVALID.
    )
)

echo.
echo Starting SMK Android certificate download service on HTTP port 8508...
netstat -ano | findstr ":8508" | findstr "LISTENING" >nul 2>&1
if errorlevel 1 (
    start "SMK Android Certificate Service" /min "%~dp0venv\Scripts\python.exe" "%~dp0android_cert_server.py"
) else (
    echo Port 8508 is already in use; keeping the existing certificate service.
)

echo Starting SMK Digital Machine Maintenance Checklist on HTTPS port 8502...
netstat -ano | findstr ":8502" | findstr "LISTENING" >nul 2>&1
if not errorlevel 1 (
    echo Port 8502 is already in use. Checking whether the SMK HTTPS server is already running...
    powershell -NoProfile -Command "$ProgressPreference='SilentlyContinue'; try { $r=Invoke-WebRequest -UseBasicParsing -SkipCertificateCheck -Uri 'https://127.0.0.1:8502/' -TimeoutSec 3; if ($r.StatusCode -ge 200 -and $r.StatusCode -lt 500) { exit 0 } } catch {} ; exit 1" >nul 2>&1
    if not errorlevel 1 (
        echo Existing SMK HTTPS server detected on port 8502. No second instance will be started.
    ) else (
        echo ERROR: Port 8502 is occupied by another application.
        echo Find the process with: netstat -ano ^| findstr :8502
        echo Then stop that application before starting SMK Digital Checklist.
        pause
        exit /b 2
    )
) else (
    echo Starting SMK Digital Machine Maintenance Checklist on HTTPS port 8502...
    echo.
    echo IMPORTANT: If Chrome/Edge was already open, fully close and reopen it once.
    echo Android setup: connect to the same Wi-Fi and open http://SERVER-IP:8508
    echo Download SMK-Local-CA.crt there, install it as a CA certificate, then open https://SERVER-IP:8502
    echo.
    "%~dp0venv\Scripts\python.exe" "%~dp0start_https_fast.py"
)
pause
