$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot

Write-Host "==> Backend: ruff check" -ForegroundColor Cyan
Set-Location (Join-Path $root "backend")
uv run ruff check .

Write-Host "==> Backend: pytest" -ForegroundColor Cyan
uv run pytest

Write-Host "==> Frontend: lint / typecheck / build" -ForegroundColor Cyan
Set-Location (Join-Path $root "frontend")
npm.cmd run lint
npm.cmd run typecheck
npm.cmd run build

Write-Host "==> All checks passed!" -ForegroundColor Green
