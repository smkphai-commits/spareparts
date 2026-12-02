@echo off
setlocal
cd /d "%~dp0"
title Stop SMK-PH Approval Email Processor
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0STOP_APPROVAL_PROCESSOR.ps1"
echo.
pause
endlocal
