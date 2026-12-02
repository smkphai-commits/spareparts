$ErrorActionPreference = 'Stop'
$root = (Resolve-Path $PSScriptRoot).Path.TrimEnd('\')
$python = (Resolve-Path (Join-Path $root '.venv\Scripts\python.exe') -ErrorAction SilentlyContinue).Path
$workers = Get-CimInstance Win32_Process | Where-Object {
    $_.CommandLine -and
    $_.CommandLine -like '*approval_processor.py*' -and
    $_.CommandLine -like '*--loop*' -and
    $_.CommandLine -like ("*" + $root + "*") -and
    ((-not $python) -or ($_.ExecutablePath -eq $python))
}
if ($workers) {
    foreach ($worker in $workers) {
        Stop-Process -Id $worker.ProcessId -Force -ErrorAction SilentlyContinue
        Write-Output ("Stopped approval processor PID " + $worker.ProcessId)
    }
} else {
    Write-Output 'No approval processor for this application folder was found.'
}
