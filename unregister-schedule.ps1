#!/usr/bin/env pwsh
# 取消（移除）由 register-schedule.ps1 建立的 Windows 工作排程。
# 工作不存在時視為已達目的，正常結束（idempotent）。
# 用法：
#     .\unregister-schedule.ps1                  # 移除預設工作 Stock Tracking Daily
#     .\unregister-schedule.ps1 -TaskName MyTask # 移除指定工作
[CmdletBinding()]
param(
    [string]$TaskName = 'Stock Tracking Daily'
)

$ErrorActionPreference = 'Stop'

$task = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
if (-not $task) {
    Write-Host "No such scheduled task: $TaskName (nothing to unregister)"
    exit 0
}

Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
Write-Host "Scheduled task unregistered: $TaskName"
