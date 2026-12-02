Set-Location $PSScriptRoot
& "$PSScriptRoot\venv\Scripts\python.exe" "$PSScriptRoot\generate_https_cert.py"
if ($LASTEXITCODE -ne 0) { Read-Host 'Certificate generation failed. Press Enter'; exit 1 }
Write-Host ''
Write-Host 'Starting SMK QR Test System on optimized HTTPS port 8502...' -ForegroundColor Green
Write-Host 'Use the LAN URL printed above on your Android phone.' -ForegroundColor Cyan
& "$PSScriptRoot\venv\Scripts\python.exe" "$PSScriptRoot\start_https_fast.py"
