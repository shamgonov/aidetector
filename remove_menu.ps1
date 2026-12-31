# Убирает пункты "в базу: ..." из контекстного меню .txt файлов
$root = "HKCU:\Software\Classes\SystemFileAssociations\.txt\shell"

# 1) явные ключи
foreach ($key in @("ToBaseAI", "ToBaseHuman", "ToBaseReview", "ToBaseSkip")) {
    $p = Join-Path $root $key
    if (Test-Path $p) { Remove-Item -Path $p -Recurse -Force }
}

# 2) зачистка любых других пунктов, чья команда ссылается на send_to_base.py
if (Test-Path $root) {
    Get-ChildItem $root | ForEach-Object {
        $cmdKey = Join-Path $_.PSPath "command"
        $cmd = (Get-ItemProperty -Path $cmdKey -ErrorAction SilentlyContinue)."(default)"
        if ($cmd -and $cmd -like "*send_to_base.py*") {
            Remove-Item -Path $_.PSPath -Recurse -Force
            Write-Host ("Убран пункт: " + $_.PSChildName)
        }
    }
}

Write-Host "Готово: пункты убраны из контекстного меню."
