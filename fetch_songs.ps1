# fetch_songs.ps1 — сбор текстов песен с singme.ru (русский фильтр)
# Тест: .\fetch_songs.ps1 -Test    Полный забег: .\fetch_songs.ps1
param(
  [switch]$Test,
  [int]$StartPage = 1,
  [int]$MaxPages = 0,          # 0 = весь каталог
  [int]$DelayMs = 700,
  [string]$OutDir = "$PSScriptRoot\_raw_songs"
)
Add-Type -AssemblyName System.Web
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
$UA = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120.0 Safari/537.36'
$CatUrl = 'https://singme.ru/songs/all/filter/language-is-%D1%80%D1%83%D1%81%D1%81%D0%BA%D0%B8%D0%B9/'
if (-not (Test-Path $OutDir)) { New-Item -ItemType Directory -Path $OutDir | Out-Null }
$FailDir = Join-Path $OutDir '_failed'
if (-not (Test-Path $FailDir)) { New-Item -ItemType Directory -Path $FailDir | Out-Null }

function Get-Page([string]$url) {
  foreach ($tryNum in 1..3) {
    try { return (Invoke-WebRequest -Uri $url -UseBasicParsing -UserAgent $UA -TimeoutSec 30).Content }
    catch {
      $ex = $_.Exception.Message
      if ($_.Exception.Response) { $ex = "$ex (статус $([int]$_.Exception.Response.StatusCode))" }
      Write-Host "попытка $tryNum не удалась: $ex"
      if ($tryNum -eq 3) { return $null }
      Start-Sleep -Seconds (10 * $tryNum)
    }
  }
}
function Get-Slugs([string]$html) {
  [regex]::Matches($html, '/songs/all/([a-z0-9-]+)/') |
    ForEach-Object { $_.Groups[1].Value } |
    Where-Object { $_ -notin @('filter', 'all') } |
    Sort-Object -Unique
}

"этап 1: сбор ссылок с каталога"
$slugs = New-Object System.Collections.Generic.HashSet[string]
$empty = 0; $p = $StartPage
if ($Test -and $MaxPages -eq 0) { $MaxPages = 2 }
while ($true) {
  if ($MaxPages -gt 0 -and $p -ge $StartPage + $MaxPages) { break }
  $cand = "$($CatUrl)?PAGEN_1=$p"
  $h = Get-Page $cand
  $new = 0
  if ($h) { foreach ($s in (Get-Slugs $h)) { if ($slugs.Add($s)) { $new++ } } }
  if (-not $h) { "нет ответа на стр. $p — стоп"; break }
  if ($new -eq 0) { $empty++; if ($empty -ge 2) { "стр. $p пустая x2 — каталог кончился"; break } }
  else { $empty = 0 }
  "каталог: стр. $p, уникальных песен: $($slugs.Count)"
  $p++
  Start-Sleep -Milliseconds 1500
}
($slugs | Sort-Object) | Set-Content -Path (Join-Path $OutDir 'songs_urls.txt') -Encoding UTF8
"сохранено ссылок: $($slugs.Count) -> songs_urls.txt"
if ($Test) { $slugs = @($slugs | Select-Object -First 5) }

"этап 2: закачка текстов"
$done = 0; $fail = 0; $skip = 0; $n = 0
foreach ($slug in @($slugs | Sort-Object)) {
  $n++
  if ($Test -and $n -gt 5) { break }
  $html = Get-Page "https://singme.ru/songs/all/$slug/"
  if (-not $html) { $fail++; "нет ответа: $slug"; continue }
  $seg = $html
  $k = $seg.IndexOf('Тексты других песен')
  if ($k -gt 0) { $seg = $seg.Substring(0, $k) }
  $m = [regex]::Match($seg, '(?i)текст песни\)')
  if (-not $m.Success) {
    $fail++; [IO.File]::WriteAllText((Join-Path $FailDir "$slug.html"), $html, [Text.UTF8Encoding]::new($false))
    "нет маркера текста: $slug"; continue
  }
  $seg = $seg.Substring($m.Index + $m.Length)
  $f = [regex]::Match($seg, '(?i)\(c\)|обратная ссылка на эту страницу|детальная страница текста')
  if ($f.Success) { $seg = $seg.Substring(0, $f.Index) }
  $seg = $seg -replace '<br\s*/?>', "`n"
  $seg = $seg -replace '</(p|div|h[1-6]|li|section|article)>', "`n"
  $seg = [regex]::Replace($seg, '<[^>]+>', '')
  $seg = [System.Web.HttpUtility]::HtmlDecode($seg)
  $seg = $seg -replace '♪', ' ' -replace '\((?:х|x)\d+\)', ' '
  $seg = $seg -replace '\[(?:Куплет|Припев|Chorus|Verse|Bridge)[^\]]*\]', ' '
  $lines = $seg -split "`n" | ForEach-Object { ($_ -replace '\s+', ' ').Trim() } | Where-Object { $_ }
  $text = ($lines -join "`r`n")
  if (($text -split '\s+').Count -lt 15) {
    $fail++; [IO.File]::WriteAllText((Join-Path $FailDir "$slug.html"), $html, [Text.UTF8Encoding]::new($false))
    "подозрительно короткий текст: $slug"; continue
  }
  $ti = [regex]::Match($html, '<title>([^<]+)</title>').Groups[1].Value
  $ti = $ti -replace '\s*-\s*текст песни\s*-\s*SingMe\s*$', '' -replace '\s*-\s*SingMe\s*$', ''
  $ti = $ti -replace '[\\/:*?"<>|]', '' -replace '\s+', ' '
  $ti = $ti.Trim()
  if (-not $ti) { $ti = $slug }
  $out = Join-Path $OutDir ($ti + '.txt')
  if (Test-Path $out) { Write-Host ("уже есть: " + (Split-Path $out -Leaf)); $skip++; continue }
  [IO.File]::WriteAllText($out, $text, [Text.UTF8Encoding]::new($false))
  $done++
  if ($done % 10 -eq 0) { "готово: $done (сбоев: $fail)" }
  Start-Sleep -Milliseconds $DelayMs
}
"итог: скачано $done, пропущено (уже были) $skip, сбоев $fail (сырые страницы сломанных — в $FailDir)"
