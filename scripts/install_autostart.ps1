# Starts the watcher and the review page when you log on to Windows (Task Scheduler, your account,
# no admin needed). Run once:   powershell -ExecutionPolicy Bypass -File scripts\install_autostart.ps1
# Remove:                       powershell -ExecutionPolicy Bypass -File scripts\install_autostart.ps1 -Remove
param([switch]$Remove)

$script = Join-Path $PSScriptRoot 'autostart.ps1'
$user = "$env:USERDOMAIN\$env:USERNAME"
foreach ($what in 'watch', 'review') {
    $name = "gta6clips $what"
    if ($Remove) {
        Stop-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue
        Unregister-ScheduledTask -TaskName $name -Confirm:$false -ErrorAction SilentlyContinue
        Write-Output "Removed $name"
        continue
    }
    # conhost --headless: no window at all. With Windows Terminal as the default terminal, a
    # -WindowStyle Hidden PowerShell still shows a terminal window, and closing it stops the supervisor.
    $action = New-ScheduledTaskAction -Execute "$env:WINDIR\System32\conhost.exe" `
        -Argument "--headless powershell.exe -NoProfile -ExecutionPolicy Bypass -File `"$script`" -What $what"
    $trigger = New-ScheduledTaskTrigger -AtLogOn -User $user
    $trigger.Delay = 'PT1M'          # let Clips Kitty and Tailscale come up first
    $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
        -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew -StartWhenAvailable
    $principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
    Register-ScheduledTask -TaskName $name -Action $action -Trigger $trigger -Settings $settings `
        -Principal $principal -Description "Keeps python -m gta6clips $what running (scripts\autostart.ps1)" -Force | Out-Null
    Write-Output "Registered $name (starts 1 minute after you log on)"
}
if ($Remove) {
    # Ending a task doesn't end the Python it started.
    Get-CimInstance Win32_Process -Filter "Name = 'python.exe'" |
        Where-Object { $_.CommandLine -match 'gta6clips (watch|review)' } |
        ForEach-Object { Stop-Process -Id $_.ProcessId -Force }
}
