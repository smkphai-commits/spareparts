$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$python = Join-Path $root '.venv\Scripts\python.exe'
$script = Join-Path $root 'telegram_bot.py'
$logDir = Join-Path $root 'logs'
if (-not (Test-Path $python)) { throw "Python environment missing: $python" }
if (-not (Test-Path $logDir)) { New-Item -ItemType Directory -Path $logDir | Out-Null }
$stdout = Join-Path $logDir 'telegram_bot.log'
$stderr = Join-Path $logDir 'telegram_bot_error.log'
Start-Process -FilePath $python -ArgumentList ('"' + $script + '"') -WorkingDirectory $root -WindowStyle Hidden -RedirectStandardOutput $stdout -RedirectStandardError $stderr | Out-Null
Write-Output 'Telegram approval bot start requested. Check logs/telegram_bot.log and logs/telegram_bot_error.log.'
