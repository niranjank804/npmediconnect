# Start the NP MediConnect AI service.
#   .\run.ps1            -> http://127.0.0.1:8040
#   .\run.ps1 -Reload    -> auto-reload for development
param([switch]$Reload, [int]$Port = 0)

$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

if (-not (Test-Path .\.venv)) {
    Write-Host "Creating virtual environment..." -ForegroundColor Cyan
    python -m venv .venv
    .\.venv\Scripts\python.exe -m pip install --upgrade pip
    .\.venv\Scripts\python.exe -m pip install -r requirements.txt
}

if (-not (Test-Path .\.env)) {
    Copy-Item .env.example .env
    Write-Host "Created .env from the template — add your ANTHROPIC_API_KEY." -ForegroundColor Yellow
}

if ($Port -eq 0) {
    $line = Select-String -Path .\.env -Pattern '^NPMC_PORT=' -ErrorAction SilentlyContinue
    $Port = if ($line) { [int](($line.Line -split '=', 2)[1].Trim()) } else { 8040 }
}

Write-Host "Preview:  http://127.0.0.1:$Port/"      -ForegroundColor Green
Write-Host "Console:  http://127.0.0.1:$Port/admin" -ForegroundColor Green

$args = @("-m", "uvicorn", "app.api:app", "--host", "127.0.0.1", "--port", "$Port")
if ($Reload) { $args += "--reload" }
& .\.venv\Scripts\python.exe @args
