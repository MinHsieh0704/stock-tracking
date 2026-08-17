#!/usr/bin/env pwsh
# 執行 track.py 的 PowerShell 包裝腳本。
# 會切換到本腳本所在目錄再執行，確保 watchlist.json / report.html 等相對路徑正確解析。
# 任何額外參數都會原樣傳給 track.py，例如：
#     .\track.ps1                         # 等同 python track.py
#     .\track.ps1 watchlist.json out.html # 指定 watchlist 與輸出檔
[CmdletBinding()]
param(
    [Parameter(ValueFromRemainingArguments = $true)]
    [string[]]$ScriptArgs
)

$ErrorActionPreference = 'Stop'

# 以腳本所在目錄為工作目錄，讓 track.py 的相對路徑（watchlist.json / report.html）正確。
Set-Location -Path $PSScriptRoot

# 偵測 Python 並執行。找不到任何直譯器就明確報錯（Fail loudly）。
# 用 `py -3`：py launcher 預設會讀 track.py 的 shebang(#!/usr/bin/env python3) 去找 `python3`，
# 本機通常沒有名為 python3 的命令而失敗（9009），加 -3 可覆寫 shebang 直接用 Python 3。
# 退回 `python`：python.exe 不理會 shebang，直接執行。
if (Get-Command py -ErrorAction SilentlyContinue) {
    & py -3 'track.py' @ScriptArgs
} elseif (Get-Command python -ErrorAction SilentlyContinue) {
    & python 'track.py' @ScriptArgs
} else {
    Write-Error 'Python not found. Install Python 3 and make sure it is on PATH.'
    exit 1
}

exit $LASTEXITCODE
