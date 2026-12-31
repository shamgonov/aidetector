# Добавляет пункты "в базу: ..." в контекстное меню .txt файлов (текущий пользователь)
$ErrorActionPreference = "Stop"

$dir = Split-Path -Parent $MyInvocation.MyCommand.Path
$pyw = Join-Path $dir ".venv\Scripts\pythonw.exe"
if (-not (Test-Path $pyw)) {
    $py = (Get-Command pythonw -ErrorAction SilentlyContinue).Source
    if (-not $py) { $py = (Get-Command python).Source }
    $pyw = $py
}
$helper = Join-Path $dir "send_to_base.py"

$root = "HKCU:\Software\Classes\SystemFileAssociations\.txt\shell"

$items = @(
    @{ Key = "ToBaseAI";     Label = "в базу: ИИ";        Arg = "ai" },
    @{ Key = "ToBaseHuman";  Label = "в базу: человек";   Arg = "human" },
    @{ Key = "ToBaseReview"; Label = "в базу: на разбор"; Arg = "review" },
    @{ Key = "ToBaseSkip";   Label = "в базу: пропуск";   Arg = "skip" }
)

foreach ($it in $items) {
    $shellKey = Join-Path $root $it.Key
    New-Item -Path $shellKey -Force | Out-Null
    Set-ItemProperty -Path $shellKey -Name "(Default)" -Value $it.Label
    New-Item -Path (Join-Path $shellKey "command") -Force | Out-Null
    $cmd = '"{0}" "{1}" {2} "%1"' -f $pyw, $helper, $it.Arg
    Set-ItemProperty -Path (Join-Path $shellKey "command") -Name "(Default)" -Value $cmd
}

Write-Host "Готово: пункты добавлены в контекстное меню .txt файлов."
