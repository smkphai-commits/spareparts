$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$python = Join-Path $root '.venv\Scripts\python.exe'
$script = Join-Path $root 'approval_processor.py'
$logDir = Join-Path $root 'logs'
if (-not (Test-Path $python)) { throw "Python environment missing: $python" }
if (-not (Test-Path $logDir)) { New-Item -ItemType Directory -Path $logDir | Out-Null }
$stdout = Join-Path $logDir 'inventory_scheduler.log'
$stderr = Join-Path $logDir 'inventory_scheduler_error.log'
# Use a quoted script path so installations under directories containing spaces work.
$workerArgs = '"' + $script + '" --loop'
Start-Process -FilePath $python -ArgumentList $workerArgs -WorkingDirectory $root -WindowStyle Hidden -RedirectStandardOutput $stdout -RedirectStandardError $stderr | Out-Null
Write-Output 'Inventory notification scheduler start requested. Its singleton lock prevents duplicate workers.'
