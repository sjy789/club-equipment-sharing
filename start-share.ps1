$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
$clubPython = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $clubPython)) { throw 'Run start.ps1 first to prepare the local website.' }
& $clubPython -u tools/share_site.py
if ($LASTEXITCODE -ne 0) { Write-Host 'Sharing failed. See .local/share/tunnel.log for the actual connection error.' }
