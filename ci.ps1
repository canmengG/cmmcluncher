# Local parity with .github/workflows/ci.yml.
# GitHub Actions still has to be verified after the repository is pushed.
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

Write-Host "== Python ==" -ForegroundColor Cyan
py --version

Write-Host "== Unit tests ==" -ForegroundColor Cyan
py -m unittest discover -v
if ($LASTEXITCODE -ne 0) {
    exit $LASTEXITCODE
}

Write-Host "== Byte-compile ==" -ForegroundColor Cyan
py -m compileall -q mc_launcher tests
if ($LASTEXITCODE -ne 0) {
    exit $LASTEXITCODE
}

Write-Host "== Ruff lint ==" -ForegroundColor Cyan
py -m ruff --version *> $null
if ($LASTEXITCODE -ne 0) {
    Write-Host "ruff is not installed. Run: py -m pip install -r requirements-dev.txt" -ForegroundColor Red
    exit 1
}
py -m ruff check mc_launcher tests
if ($LASTEXITCODE -ne 0) {
    exit $LASTEXITCODE
}

& (Join-Path $PSScriptRoot "scripts\preflight.ps1")
exit $LASTEXITCODE
