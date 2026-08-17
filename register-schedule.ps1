#!/usr/bin/env pwsh
# 註冊 Windows 工作排程：每週一至五 14:30 執行 track.ps1（產生當日股票/ETF 追蹤報表）。
# 重複執行會以同名工作覆寫（-Force），可安全地反覆呼叫。
# 用法：
#     .\register-schedule.ps1                       # 預設工作名 Stock Tracking Daily、時間 14:30
#     .\register-schedule.ps1 -Time 09:00           # 改執行時間
#     .\register-schedule.ps1 -TaskName MyTask      # 改工作名稱
#     .\register-schedule.ps1 -DaysOfWeek Monday,Wednesday,Friday   # 改執行星期
[CmdletBinding()]
param(
    [string]$TaskName = 'Stock Tracking Daily',
    [string]$Time = '14:30',
    [ValidateSet('Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday')]
    [string[]]$DaysOfWeek = @('Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday')
)

$ErrorActionPreference = 'Stop'

# 以本腳本所在目錄為基準找 track.ps1，並作為工作的工作目錄，確保相對路徑正確。
$wrapper = Join-Path $PSScriptRoot 'track.ps1'
if (-not (Test-Path $wrapper)) {
    Write-Error "track.ps1 not found: $wrapper"
    exit 1
}

# 選 PowerShell 執行檔：優先 pwsh（PowerShell 7），退回 Windows PowerShell。Fail loudly。
$pwshExe = (Get-Command pwsh -ErrorAction SilentlyContinue).Source
if (-not $pwshExe) { $pwshExe = (Get-Command powershell -ErrorAction SilentlyContinue).Source }
if (-not $pwshExe) {
    Write-Error 'No PowerShell executable found (pwsh / powershell).'
    exit 1
}

# 動作：呼叫包裝腳本 track.ps1；-NoProfile 避免載入使用者設定檔拖慢啟動，
# -ExecutionPolicy Bypass 避免排程環境的執行原則阻擋腳本。
$action = New-ScheduledTaskAction -Execute $pwshExe `
    -Argument "-NoProfile -ExecutionPolicy Bypass -File `"$wrapper`"" `
    -WorkingDirectory $PSScriptRoot

# 觸發條件：於指定星期（預設週一至五）的指定時間執行。
$trigger = New-ScheduledTaskTrigger -Weekly `
    -DaysOfWeek $DaysOfWeek `
    -At ([datetime]$Time)

# 以目前使用者、登入時執行（Interactive）：track.py 結束會自動開啟瀏覽器顯示報表，
# 需在已登入的互動工作階段才看得到；故不採「不論是否登入皆執行」。
$principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive -RunLevel Limited

Register-ScheduledTask -TaskName $TaskName `
    -Action $action `
    -Trigger $trigger `
    -Principal $principal `
    -Description "Stock/ETF return tracking: runs track.py at $Time on $($DaysOfWeek -join ',') and generates the report" `
    -Force | Out-Null

Write-Host "Scheduled task registered: $TaskName (runs at $Time on $($DaysOfWeek -join ','))"
Write-Host "Working directory: $PSScriptRoot"
Write-Host "Inspect it in Task Scheduler, or with: Get-ScheduledTask -TaskName $TaskName"
