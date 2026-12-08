$ErrorActionPreference = "Stop"
$cf = Get-Command cloudflared -ErrorAction SilentlyContinue
$bin = if ($cf) { $cf.Source } else { Join-Path $env:LOCALAPPDATA "cloudflared\cloudflared.exe" }
if (-not (Test-Path $bin)) { throw "cloudflared not found at $bin" }
Write-Host "Starting Cloudflare Quick Tunnel to http://127.0.0.1:8000 ..." -ForegroundColor Cyan
Write-Host "WARNING: Ensure admin password is strong (8+ chars) before sharing/using externally." -ForegroundColor Yellow
& $bin tunnel --url http://127.0.0.1:8000
