param([string]$EnvFile="deploy/.env.prod", [string]$Project="law-firm")
$ErrorActionPreference = "Stop"
Set-Location (Split-Path $PSScriptRoot -Parent)
$env:LAW_ENV_FILE = (Resolve-Path -LiteralPath $EnvFile).Path
$compose = @("compose", "--env-file", $env:LAW_ENV_FILE, "-f", "deploy/compose.prod.yaml", "-p", $Project)
docker @compose up --pull never --no-build -d --wait db
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
docker @compose run --pull never --rm --no-deps app python manage.py migrate --noinput
exit $LASTEXITCODE
