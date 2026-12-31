<#
.SYNOPSIS
  SLOPOBLUD -> GitHub: публикация и обновление репозитория без личных данных.
.DESCRIPTION
  Два режима:
    - нет папки .git  -> первичная публикация (игноры, шаблон настроек, init, коммит);
    - есть папка .git -> обновление: добавить изменения, коммит, пуш по флагу.
  Перед КАЖДЫМ коммитом проверяет индекс на утечку личных данных
  (data/texts, data/reports, csv, settings.json и т.п.) и убирает найденное.
  Коммит и пуш делаются только по явному запуску с флагами.
.EXAMPLE
  .\publish_github.ps1                                  # подготовка/обновление без push
  .\publish_github.ps1 -Push -Message "фикс рецензий"   # коммит + push
  .\publish_github.ps1 -DryRun                          # только показать, ничего не менять
#>
param(
    [string]$RepoUrl = "https://github.com/shamgonov/aidetector.git",
    [string]$Message = "",
    [string]$Author  = "",
    [switch]$Push,
    [switch]$DryRun
)

$ErrorActionPreference = "Stop"
try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch {}
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $Root

function Info($m) { Write-Host "[i] $m" -ForegroundColor Cyan }
function Ok($m)   { Write-Host "[+] $m" -ForegroundColor Green }
function Warn($m) { Write-Host "[!] $m" -ForegroundColor Yellow }
function Die($m)  { Write-Host "[X] $m" -ForegroundColor Red; exit 1 }

Info "SLOPOBLUD -> GitHub, папка проекта: $Root"

if (-not (Get-Command git -ErrorAction SilentlyContinue)) {
    Die "git не найден. Установите Git for Windows: https://git-scm.com/download/win"
}

# ============================================================
#  ЧТО НИКОГДА НЕ ДОЛЖНО ПОПАСТЬ В РЕПОЗИТОРИЙ
# ============================================================
$Private = @(
    "data/texts/*",
    "data/labeled/*",
    "data/reports/*",
    "data/markers/settings.json",
    "data/markers/custom_verdicts.json",
    "data/markers/labels.csv",
    "data/markers/library.json",
    "datasets/*",
    "*.csv",
    "*.parquet",
    "*.jsonl",
    "*.db",
    "*.sqlite"
)

function Get-Leaks {
    param([string[]]$Files)
    $bad = @()
    foreach ($f in $Files) {
        if ([string]::IsNullOrWhiteSpace($f)) { continue }
        foreach ($p in $Private) {
            if ($f -like $p) { $bad += $f; break }
        }
    }
    return @($bad | Select-Object -Unique)
}

function Test-StagedLeaks {
    $staged = @(git diff --cached --name-only) + @(git ls-files)
    $bad = Get-Leaks -Files $staged
    if ($bad.Count -eq 0) { return $true }

    Warn "В индексе найдены личные данные - убираю из репозитория (файлы на диске остаются):"
    foreach ($f in $bad) {
        Write-Host "      - $f" -ForegroundColor Yellow
        git rm --cached --quiet -- $f 2>$null | Out-Null
    }
    $staged2 = @(git diff --cached --name-only) + @(git ls-files)
    $bad2 = Get-Leaks -Files $staged2
    if ($bad2.Count -gt 0) {
        Die "После чистки утечка осталась: $($bad2 -join ', '). Допишите шаблоны в .gitignore и перезапустите скрипт."
    }
    Ok "Личные данные убраны из индекса. Проверьте .gitignore - шаблон не покрыл их."
    return $true
}

# ============================================================
#  СЛУЖЕБНЫЕ ФАЙЛЫ (создаются, только если их ещё нет)
# ============================================================
function New-Gitignore {
    if (Test-Path ".gitignore") { Info ".gitignore уже есть - не трогаю"; return }
    @'
# --- данные пользователя: НЕ выкладывать ---
data/texts/
data/labeled/
data/reports/
data/markers/settings.json
data/markers/custom_verdicts.json
data/markers/labels.csv
data/markers/library.json
data/markers/*.json

# датасеты и скачанное - вообще мимо репозитория
datasets/
*.csv
*.parquet
*.jsonl

# --- python-служебное ---
.venv/
__pycache__/
*.pyc
.pytest_cache/
dist/
build/
*.spec

# --- windows ---
Thumbs.db
desktop.ini
'@ | Set-Content ".gitignore" -Encoding UTF8
    Ok ".gitignore создан"
}

function New-Requirements {
    if (Test-Path "requirements.txt") { Info "requirements.txt уже есть - не трогаю"; return }
    @'
pandas
pystray
Pillow
'@ | Set-Content "requirements.txt" -Encoding ASCII
    Ok "requirements.txt создан"
}

function New-GitKeep {
    foreach ($d in @("data", "data/texts", "data/labeled", "data/reports", "data/markers")) {
        if (-not (Test-Path $d)) { New-Item -ItemType Directory -Path $d -Force | Out-Null }
        $k = Join-Path $d ".gitkeep"
        if (-not (Test-Path $k)) { New-Item -ItemType File -Path $k -Force | Out-Null }
    }
    Ok "Пустые папки data\ закреплены .gitkeep"
}

function New-SettingsExample {
    $real = "data/markers/settings.json"
    $example = "settings.example.json"
    if (Test-Path $example) { Info "settings.example.json уже есть - не трогаю"; return }
    if (-not (Test-Path $real)) { Warn "Настоящего settings.json нет - шаблон не создан"; return }
    try {
        $json = Get-Content $real -Raw -Encoding UTF8 | ConvertFrom-Json
        foreach ($k in @("dataset_dir", "comment_history", "recent_comments",
                         "reviewer", "reviewer_name", "reviewer_comment_history")) {
            if ($json.PSObject.Properties[$k]) { $json.PSObject.Properties.Remove($k) }
        }
        ($json | ConvertTo-Json -Depth 10) | Set-Content $example -Encoding UTF8
        Ok "settings.example.json создан (личные поля вычищены) - ПРОВЕРЬТЕ ЕГО ГЛАЗАМИ"
    } catch {
        Warn "Не удалось создать settings.example.json: $($_.Exception.Message)"
    }
}

function New-Readme {
    if (Test-Path "README.md") { Info "README.md уже есть - не трогаю"; return }
    @'
# SLOPOBLUD - станок разметки для детектора ИИ-песен

Tkinter-приложение для ручной разметки текстов песен: категории маркеров,
вердикты (ИИ / человек / на разбор), генерация фактологичных рецензий
(txt / HTML / для соцсетей), база разобранных текстов, импорт датасетов
с дедупликацией.

## Запуск
1. Python 3.10+
2. pip install -r requirements.txt
3. Скопировать settings.example.json -> data\markers\settings.json
4. python marker_tool.py

## Структура
- marker_tool.py - основное приложение
- convert_dataset_to_txt.py - конвертер csv/jsonl/parquet -> txt
- dedup_lyrics.py - дедупликация текстов
- audit_marker_tool.py - AST-аудит; test_marker_tool_logic.py - тесты

---
Рецензия создана в "SLOPOBLUD" · crafted by ПараТел
'@ | Set-Content "README.md" -Encoding UTF8
    Ok "README.md создан"
}

function New-License {
    param([string]$Who)
    if (-not $Who) { return }
    if (Test-Path "LICENSE") { Info "LICENSE уже есть - не трогаю"; return }
    $year = (Get-Date).Year
    $lic = "MIT License`n`nCopyright (c) $year $Who`n`nPermission is hereby granted, free of charge, to any person obtaining a copy`nof this software and associated documentation files (the Software), to deal`nin the Software without restriction, including without limitation the rights`nto use, copy, modify, merge, publish, distribute, sublicense, and/or sell`ncopies of the Software, and to permit persons to whom the Software is`nfurnished to do so, subject to the following conditions:`n`nThe above copyright notice and this permission notice shall be included in all`ncopies or substantial portions of the Software.`n`nTHE SOFTWARE IS PROVIDED AS IS, WITHOUT WARRANTY OF ANY KIND, EXPRESS OR`nIMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,`nFITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE`nAUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER`nLIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,`nOUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE`nSOFTWARE.`n"
    Set-Content "LICENSE" -Value $lic -Encoding ASCII
    Ok "LICENSE (MIT, $Who) создан"
}

function Invoke-Push {
    Info "Отправляю на $RepoUrl ..."
    git push -u origin HEAD 2>&1 | ForEach-Object { Write-Host "    $_" }
    if ($LASTEXITCODE -ne 0) {
        Die "push не прошёл. Проверьте: 1) репозиторий создан на GitHub; 2) вы залогинены (git config user.name / credential manager)."
    }
    Ok "Отправлено: $RepoUrl"
}

function Show-WhatGoes {
    $files = @(git ls-files) | Where-Object { $_ -ne "" }
    Ok "В репозиторий уйдёт файлов: $($files.Count)"
    $files | ForEach-Object { Write-Host "      $_" -ForegroundColor DarkGray }
}

# ============================================================
#  DRY RUN - только показать, ничего не менять
# ============================================================
if ($DryRun) {
    Info "Режим DryRun: ничего не меняем, только смотрим."
    if (Test-Path ".git") {
        $changed = @(git status --porcelain) | Where-Object { $_ -ne "" }
        if ($changed.Count -eq 0) { Ok "Изменений нет - коммитить нечего." }
        else {
            Info "Изменения, которые попали бы в коммит:"
            $changed | ForEach-Object { Write-Host "      $_" -ForegroundColor DarkGray }
            $names = $changed | ForEach-Object { ($_ -replace '^\s*\S+\s+', '') }
            $bad = Get-Leaks -Files $names
            if ($bad.Count -gt 0) { Warn "Среди изменений есть личные данные: $($bad -join ', ')" }
            else { Ok "Утечек данных среди изменений не найдено." }
        }
    } else {
        Warn "Репозиторий ещё не инициализирован (.git нет)."
    }
    exit 0
}

# ============================================================
#  СЛУЖЕБНЫЕ ФАЙЛЫ - в обоих режимах
# ============================================================
New-Gitignore
New-Requirements
New-GitKeep
New-SettingsExample
New-Readme
New-License -Who $Author

$existing = Test-Path ".git"

if (-not $existing) {
    # ================= ПЕРВИЧНАЯ ПУБЛИКАЦИЯ =================
    Info "Репозитория нет - первичная публикация."
    git init 2>&1 | Out-Null
    if ($LASTEXITCODE -ne 0) { Die "git init не удался." }
    git branch -M main 2>$null
    Ok "Репозиторий инициализирован (ветка main)."
} else {
    # ================= РЕЖИМ ОБНОВЛЕНИЯ =================
    Info "Репозиторий уже существует - режим обновления."
    $remotes = @(git remote)
    if ($remotes -notcontains "origin") {
        git remote add origin $RepoUrl
        Ok "Добавлен remote origin: $RepoUrl"
    } else {
        Info "remote origin уже настроен."
    }
}

git add -A
Test-StagedLeaks | Out-Null

$changes = @(git status --porcelain) | Where-Object { $_ -ne "" }

if ($changes.Count -eq 0) {
    Ok "Изменений нет."
    if ($Push) { Invoke-Push }
    else { Info "Для отправки запустите с -Push. Адрес: $RepoUrl" }
    exit 0
}

Show-WhatGoes

# --- коммит ---
if (-not $Message) {
    if (-not $existing) {
        $Message = "SLOPOBLUD: детектор ИИ-песен, станок разметки"
    } else {
        $Message = "Обновление $(Get-Date -Format 'yyyy-MM-dd HH:mm')"
    }
    Warn "Сообщение коммита не задано, использую: [$Message]"
}
git commit -m $Message 2>&1 | Out-Null
if ($LASTEXITCODE -ne 0) { Die "Коммит не удался." }
Ok "Коммит создан: $Message"

if (-not $existing) {
    $remotes = @(git remote)
    if ($remotes -notcontains "origin") {
        git remote add origin $RepoUrl
        Ok "Добавлен remote origin: $RepoUrl"
    }
}

if ($Push) {
    Invoke-Push
} else {
    Info "Готово. Для отправки на GitHub:"
    Write-Host "      .\publish_github.ps1 -Push" -ForegroundColor White
}

Info "Напоминание: откройте settings.example.json глазами - там не должно остаться личного."
