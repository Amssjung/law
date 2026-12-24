param(
  [ValidateSet("regression", "model", "checklist")]
  [string]$Mode = "regression"
)

$ErrorActionPreference = "Stop"
Set-Location (Split-Path $PSScriptRoot -Parent)

function Clear-LawEnv {
  foreach ($name in @(
    "APP_ENV", "POSTGRES_DB", "POSTGRES_USER", "POSTGRES_PASSWORD", "POSTGRES_HOST", "POSTGRES_PORT",
    "DB_PORT", "DB_HOST", "PRIVATE_MEDIA_ROOT", "DEMO_USER_PASSWORD"
  )) {
    Remove-Item "Env:$name" -ErrorAction SilentlyContinue
  }
  $env:UV_LINK_MODE = "copy"
}

if ($Mode -eq "checklist") {
  Get-Content ".\deploy\acceptance-checklist.md" -Encoding utf8
  exit 0
}

Clear-LawEnv

if ($Mode -eq "model") {
  uv run --locked --env-file .env.test python manage.py evaluate_agent --settings=config.settings_test --backend ollama --suite synthetic_v2 --repeat 3 --strict
  exit $LASTEXITCODE
}

uv sync --locked
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
npm.cmd --prefix desktop ci
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
npm.cmd --prefix desktop test
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
npm.cmd --prefix desktop run build
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
Push-Location desktop
$env:CI = "false"
cargo test --locked --manifest-path src-tauri/Cargo.toml
$cargo = $LASTEXITCODE
Pop-Location
if ($cargo -ne 0) { exit $cargo }
docker compose --env-file .env.test -f compose.test.yaml -p law-test up -d --wait --pull never db
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
uv run --locked --env-file .env.test python manage.py check --settings=config.settings_test
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
uv run --locked --env-file .env.test python manage.py makemigrations --check --dry-run --settings=config.settings_test
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
uv run --locked --env-file .env.test python manage.py migrate --settings=config.settings_test
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
uv run --locked --env-file .env.test python manage.py test tests.unit tests.integration tests.e2e scripts.ai0.test_offline scripts.ai0.test_lab scripts.ai14.test_score scripts.ai14.test_source scripts.ai14.test_reliability scripts.r1.test_benchmark --settings=config.settings_test
exit $LASTEXITCODE
