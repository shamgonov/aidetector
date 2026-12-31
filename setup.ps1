# setup.ps1 — создание архитектуры aidetector одним запуском
# Запуск: powershell -ExecutionPolicy Bypass -File setup.ps1
$ErrorActionPreference = "Stop"
$root = $PSScriptRoot
if (-not $root) { $root = (Get-Location).Path }

Write-Host "=== aidetector: архитектура ===" -ForegroundColor Cyan

# 1. Папки
$dirs = "data", "data\raw", "data\suspect", "data\human", "data\ai",
        "models", "prompts", "prompts\genres"
foreach ($d in $dirs) {
    New-Item -ItemType Directory -Force -Path (Join-Path $root $d) | Out-Null
}
Write-Host "[1/4] структура папок готова"

# 2. Виртуальное окружение
$venv = Join-Path $root ".venv"
$python = Join-Path $venv "Scripts\python.exe"
if (-not (Test-Path $python)) {
    python -m venv $venv
}
Write-Host "[2/4] venv: $venv"

# 3. Зависимости
& $python -m pip install --quiet -r (Join-Path $root "requirements.txt")
Write-Host "[3/4] зависимости установлены"

# 4. Smoke-тест импорта
Push-Location $root
try {
    & $python -c "import markers, features; print('[4/4] импорт модулей: OK')"
} finally {
    Pop-Location
}

Write-Host ""
Write-Host "Готово. Дальше по STATUS.md: этап 1 — собрать human, этап 2 — собрать ai." -ForegroundColor Green
