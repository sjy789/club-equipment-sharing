$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
$pythonPath = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $pythonPath)) {
    python -m venv .venv
    if ($LASTEXITCODE -ne 0) { throw 'Unable to create Python environment.' }
}
New-Item -ItemType Directory -Force -Path '.local' | Out-Null
$clubRequirementsHash = (Get-FileHash -LiteralPath 'requirements.txt' -Algorithm SHA256).Hash
$clubInstalledHash = if (Test-Path -LiteralPath '.local\requirements.sha256') { (Get-Content -LiteralPath '.local\requirements.sha256' -Raw).Trim() } else { '' }
if ($clubInstalledHash -ne $clubRequirementsHash) {
    & $pythonPath -m pip install -r requirements.txt
    if ($LASTEXITCODE -ne 0) { throw 'Unable to install dependencies.' }
    Set-Content -LiteralPath '.local\requirements.sha256' -Value $clubRequirementsHash -Encoding ASCII
}
& $pythonPath tools/init_env.py
if (-not (Select-String -LiteralPath '.env' -Pattern '^DATABASE_URL=postgres' -Quiet)) {
    & $pythonPath tools/prepare_postgres.py
    if ($LASTEXITCODE -ne 0) { throw 'Unable to prepare PostgreSQL.' }
    & $pythonPath tools/start_postgres.py
    if ($LASTEXITCODE -ne 0) { throw 'Unable to start PostgreSQL.' }
} elseif (Test-Path -LiteralPath '.local\pgdata\PG_VERSION') {
    & $pythonPath tools/start_postgres.py
    if ($LASTEXITCODE -ne 0) { throw 'Unable to start project PostgreSQL.' }
}
& $pythonPath manage.py migrate
if ($LASTEXITCODE -ne 0) { throw 'Database migration failed.' }
& $pythonPath manage.py seed_club
if ($LASTEXITCODE -ne 0) { throw 'Demo account initialization failed.' }
& $pythonPath manage.py collectstatic --noinput
Write-Host 'CLUBSHARE: http://127.0.0.1:8000'
& $pythonPath tools/run_local.py

