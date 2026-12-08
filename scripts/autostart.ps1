# Keeps `watch` or `review` running: started at logon by Task Scheduler (scripts\install_autostart.ps1).
# The watcher waits for Clips Kitty (and opens it if it isn't up after a minute); either one is
# started again when it stops, sooner after a long run, later after quick failures.
param([Parameter(Mandatory = $true)][ValidateSet('watch', 'review')][string]$What)

$repo = Split-Path $PSScriptRoot -Parent
Set-Location $repo
$env:PYTHONIOENCODING = 'utf-8'
$py = Join-Path $repo '.venv\Scripts\python.exe'
$logs = Join-Path $repo 'logs'
New-Item -ItemType Directory -Force $logs | Out-Null
$journal = Join-Path $logs 'autostart.log'

function Write-Journal([string]$text) {
    Add-Content -Path $journal -Value "$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') [$What] $text" -Encoding utf8
}

function Test-ClipsKitty {
    try { (Invoke-WebRequest 'http://127.0.0.1:8765/health' -UseBasicParsing -TimeoutSec 5).StatusCode -eq 200 }
    catch { $false }
}

function Open-ClipsKitty {
    $app = Get-StartApps | Where-Object { $_.Name -eq 'Clips Kitty' } | Select-Object -First 1
    if ($app) {
        Write-Journal "Clips Kitty isn't answering; opening it"
        Start-Process "shell:AppsFolder\$($app.AppID)"
    }
}

$arguments = if ($What -eq 'review') { '-m gta6clips review --no-browser' } else { '-m gta6clips watch' }
$delay = 30
Write-Journal 'supervisor started'
while ($true) {
    # One already running (its supervisor was stopped, or it was started by hand): look after that
    # one instead of starting a second.
    $running = Get-CimInstance Win32_Process -Filter "Name = 'python.exe'" |
        Where-Object { $_.CommandLine -match "gta6clips $What" } | Select-Object -First 1
    if ($running) {
        Write-Journal "already running (pid $($running.ProcessId)); waiting for it to stop"
        Wait-Process -Id $running.ProcessId -ErrorAction SilentlyContinue
        Write-Journal 'it stopped; starting again in 30 s'
        Start-Sleep -Seconds 30
        continue
    }
    if ($What -eq 'watch') {
        $waited = 0
        while (-not (Test-ClipsKitty)) {
            if ($waited -eq 60) { Open-ClipsKitty }
            Start-Sleep -Seconds 15
            $waited += 15
        }
    }
    $started = Get-Date
    Write-Journal 'starting'
    $proc = Start-Process -FilePath $py -ArgumentList $arguments -WorkingDirectory $repo -WindowStyle Hidden `
        -RedirectStandardOutput (Join-Path $logs "$What.out.log") -RedirectStandardError (Join-Path $logs "$What.err.log") `
        -PassThru
    $proc.WaitForExit()
    $code = $proc.ExitCode
    $ran = (Get-Date) - $started
    if ($ran.TotalMinutes -ge 10) { $delay = 30 } else { $delay = [Math]::Min($delay * 2, 600) }
    if ($code -eq 2 -or $code -eq 3) { $delay = 600 }   # a setup or permission problem: see logs\orchestrator.log
    Write-Journal ("stopped with exit code {0} after {1:N0} min; starting again in {2} s" -f $code, $ran.TotalMinutes, $delay)
    Start-Sleep -Seconds $delay
}
