$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
$clubStateFile = Join-Path $PSScriptRoot '.local\share\session.json'
if (-not (Test-Path -LiteralPath $clubStateFile)) { Write-Host 'No sharing session has been created.'; return }
$clubShareState = Get-Content -LiteralPath $clubStateFile -Raw -Encoding UTF8 | ConvertFrom-Json
if (-not $clubShareState.running) { Write-Host 'Sharing is already stopped.'; return }
$clubProcesses = @($clubShareState.tunnel_pid, $clubShareState.pid)
foreach ($clubProcessId in $clubProcesses) {
    if (-not $clubProcessId) { continue }
    $clubProcess = Get-CimInstance Win32_Process -Filter "ProcessId=$clubProcessId" -ErrorAction SilentlyContinue
    if ($clubProcess -and $clubProcess.CommandLine -like "*$PSScriptRoot*" -and ($clubProcess.CommandLine -like '*cloudflared.exe*tunnel*' -or $clubProcess.CommandLine -like '*tools/share_site.py*')) {
        Stop-Process -Id $clubProcessId -Force -ErrorAction SilentlyContinue
    }
}
$clubShareState.running = $false
$clubShareJson = $clubShareState | ConvertTo-Json
[System.IO.File]::WriteAllText($clubStateFile, $clubShareJson, [System.Text.UTF8Encoding]::new($false))
Write-Host 'Temporary sharing stopped. The original local website is still available.'
