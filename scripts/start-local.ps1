param([switch]$SetupOnly)
$ErrorActionPreference = 'Stop'
$repo = Split-Path $PSScriptRoot -Parent
$backend = Join-Path $repo 'backend'
$frontend = Join-Path $repo 'frontend'
$python = Join-Path $backend '.venv\Scripts\python.exe'

function Assert-Exit([string]$Step) {
    if ($LASTEXITCODE -ne 0) { throw "$Step failed (exit $LASTEXITCODE)." }
}

try {
    if (-not (Test-Path -LiteralPath $python)) {
        if (Get-Command uv -ErrorAction SilentlyContinue) {
            & uv venv --python 3.12 (Join-Path $backend '.venv')
        } else {
            & py -3.12 -m venv (Join-Path $backend '.venv')
        }
        Assert-Exit 'Create Python 3.12 environment'
    }
    & $python -c 'import sys; sys.exit(0 if sys.version_info[:2] == (3, 12) else 1)'
    if ($LASTEXITCODE -ne 0) {
        throw 'backend/.venv must use Python 3.12. Rename the old environment and rerun.'
    }
    if (Get-Command uv -ErrorAction SilentlyContinue) {
        & uv pip sync --python $python (Join-Path $backend 'requirements.txt')
        Assert-Exit 'Install locked dependencies'
        & uv pip check --python $python
    } else {
        & $python -m ensurepip --upgrade
        Assert-Exit 'Bootstrap pip'
        & $python -m pip install -r (Join-Path $backend 'requirements.txt')
        Assert-Exit 'Install locked dependencies'
        & $python -m pip check
    }
    Assert-Exit 'Check dependencies'

    $envPath = Join-Path $backend '.env'
    if (-not (Test-Path -LiteralPath $envPath)) {
        $template = [IO.File]::ReadAllText((Join-Path $backend '.env.example'))
        $secret = & $python -c 'import secrets; print(secrets.token_urlsafe(48))'
        Assert-Exit 'Generate local JWT secret'
        $template = $template.Replace('JWT_SECRET=', "JWT_SECRET=$secret")
        [IO.File]::WriteAllText($envPath, $template, [Text.UTF8Encoding]::new($false))
        Write-Host 'Created backend/.env. Add LLM_API_KEY there before using AI features.'
    }
    Push-Location $frontend
    try {
        & npm.cmd ci
        Assert-Exit 'Install frontend dependencies'
    } finally { Pop-Location }
    if ($SetupOnly) { Write-Host 'Local environment is ready.'; exit 0 }

    foreach ($port in @(8002, 3000)) {
        if (Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue) {
            throw "Port $port is in use. Stop the intended service before restarting."
        }
    }
    Push-Location $backend
    try {
        & $python -m alembic upgrade head
        if ($LASTEXITCODE -ne 0) {
            throw 'Database migration failed. For an unversioned existing database, follow backend/alembic/README.md.'
        }
    } finally { Pop-Location }
    $backendProcess = Start-Process -FilePath $python -ArgumentList @('-m', 'uvicorn', 'main:app', '--host', '127.0.0.1', '--port', '8002') -WorkingDirectory $backend -WindowStyle Hidden -PassThru -RedirectStandardOutput (Join-Path $backend 'local-server.log') -RedirectStandardError (Join-Path $backend 'local-server-error.log')
    $frontendProcess = Start-Process -FilePath $env:ComSpec -ArgumentList '/d /c npm.cmd run dev' -WorkingDirectory $frontend -WindowStyle Hidden -PassThru -RedirectStandardOutput (Join-Path $frontend 'local-server.log') -RedirectStandardError (Join-Path $frontend 'local-server-error.log')
    Write-Host "Started local services: backend PID $($backendProcess.Id), frontend PID $($frontendProcess.Id)."
    Write-Host 'Open http://127.0.0.1:3000. Startup output is in backend/frontend local-server*.log.'
} catch {
    Write-Error $_ -ErrorAction Continue
    exit 1
}
