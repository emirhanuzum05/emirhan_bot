<#
.SYNOPSIS
    QuantSignalBot'u Windows Görev Zamanlayıcı (Task Scheduler) üzerinde
    terminal penceresi açmadan arka planda 7/24 çalışacak şekilde kurar veya kaldırır.

.EXAMPLE
    # Kur ve hemen başlat:
    .\scripts\install_windows_task.ps1

    # Kaldır:
    .\scripts\install_windows_task.ps1 -Uninstall
#>

param(
    [switch]$Uninstall
)

$TaskName = "EmirhanQuantSignalBot"
$ProjectRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$PythonExe = Join-Path $ProjectRoot "venv\Scripts\pythonw.exe"

if (-not (Test-Path $PythonExe)) {
    $PythonExe = Join-Path $ProjectRoot "venv\Scripts\python.exe"
}

if ($Uninstall) {
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction SilentlyContinue
    Write-Host "[OK] '$TaskName' zamanlanmış görevi kaldırıldı." -ForegroundColor Yellow
    exit 0
}

$Action = New-ScheduledTaskAction `
    -Execute $PythonExe `
    -Argument "-m scripts.run_paper_bot --loop" `
    -WorkingDirectory $ProjectRoot

$Trigger = New-ScheduledTaskTrigger -AtLogOn
$Settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -RestartCount 999 `
    -RestartInterval (New-TimeSpan -Minutes 1)

Register-ScheduledTask `
    -TaskName $TaskName `
    -Action $Action `
    -Trigger $Trigger `
    -Settings $Settings `
    -Description "QuantSignalBot 15m Paper Trading ve Telegram Bildirim Servisi" `
    -Force | Out-Null

Start-ScheduledTask -TaskName $TaskName
Write-Host "[OK] '$TaskName' arka plan görevi kuruldu ve başlatıldı!" -ForegroundColor Green
Write-Host "Durumu görmek için Telegram'dan /durum yazabilir veya logs\ klasörünü izleyebilirsiniz."