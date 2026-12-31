# aidetector - collect human texts (public domain), separate folders:
#   data\human\poetry  = classic poems
#   data\human\songs   = folk songs / old romances
# NOTE: this file is pure ASCII on purpose (PowerShell 5.1 encoding safe).

$ErrorActionPreference = 'Continue'
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$dirPoetry = Join-Path $root 'data\human\poetry'
$dirSongs  = Join-Path $root 'data\human\songs'
New-Item -ItemType Directory -Force -Path $dirPoetry | Out-Null
New-Item -ItemType Directory -Force -Path $dirSongs  | Out-Null

# previously collected root-level files were poetry -> move them into poetry
$humRoot = Join-Path $root 'data\human'
$moved = 0
foreach ($f in @(Get-ChildItem -Path $humRoot -Filter '*.txt' -File -ErrorAction SilentlyContinue)) {
    if ($f.DirectoryName -eq $humRoot) {
        Move-Item -LiteralPath $f.FullName -Destination (Join-Path $dirPoetry $f.Name) -Force
        $moved++
    }
}
Write-Host ("[pre] moved {0} old root-level file(s) into poetry" -f $moved)

$wc = New-Object System.Net.WebClient
$wc.Headers.Add('User-Agent', 'Mozilla/5.0 (aidetector-collector)')
$wc.Headers.Add('Accept-Charset', 'utf-8')

function Get-Text([string]$url, [string]$encName) {
    try {
        $b = $wc.DownloadData($url)
        $enc = if ($encName) { [Text.Encoding]::GetEncoding($encName) } else { [Text.Encoding]::UTF8 }
        return $enc.GetString($b)
    } catch {
        Write-Host ("  [skip] {0}" -f $url)
        return $null
    }
}

$CYR  = '[\u0410-\u044F\u0401\u0451]'
$CYRU = '[\u0410-\u042F\u0401]'
$TRIMCH = [char[]]@(' ', [char]34, [char]39, [char]0xAB, [char]0xBB, [char]42, [char]45, [char]0x2014)

function Test-ChordLine([string]$s) {
    $t = $s.Trim()
    if ($t.Length -lt 2 -or $t.Length -gt 60) { return $false }
    if ($t -match $CYR) { return $false }
    $tok = @($t -split '\s+') | Where-Object { $_ -ne '' }
    if ($tok.Count -eq 0) { return $false }
    $good = 0
    foreach ($x in $tok) {
        $clean = $x -replace '[^A-Ha-hxX#bmsu0-9/()+\-]', ''
        if ($clean.Length -ge ($x.Length * 0.6)) { $good++ }
    }
    return ($good -eq $tok.Count)
}

function Test-TitleLine([string]$s) {
    # poetry title: short, cyrillic, almost all caps, no trailing punctuation
    $w = $s.Trim($TRIMCH)
    if ($w.Length -lt 2 -or $w.Length -gt 60) { return $false }
    if ($w -match '[\u002E\u002C\u003B\u003A\u0021\u003F\u2026]$') { return $false }
    if ($w -notmatch $CYR) { return $false }
    if ($w -match '[a-zA-Z0-9]') { return $false }
    $letters = [regex]::Matches($w, $CYR)
    if ($letters.Count -lt 2) { return $false }
    $upper = [regex]::Matches($w, $CYRU).Count
    return ($upper -ge ($letters.Count - 1))
}

function Test-SongTitle([string]$s) {
    # song title: short cyrillic line, no trailing punctuation, not a chord
    $w = $s.Trim([char[]]@(' ', [char]34, [char]39, [char]0xAB, [char]0xBB))
    if ($w.Length -lt 3 -or $w.Length -gt 70) { return $false }
    if ($w -notmatch $CYR) { return $false }
    if ($w -match '[\u002E\u002C\u003B\u003A\u0021\u003F\u2026]$') { return $false }
    if (Test-ChordLine $w) { return $false }
    return $true
}

# ---------------- wikisource poetry ----------------

# runtime cyrillic literals (keeps this script pure ascii)
$LIT = @{
    STIHI     = [string][char[]]@(0x0421, 0x0442, 0x0438, 0x0445, 0x043E, 0x0442, 0x0432, 0x043E, 0x0440, 0x0435, 0x043D, 0x0438, 0x044F)
    PUSHKIN   = [string][char[]]@(0x041F, 0x0443, 0x0448, 0x043A, 0x0438, 0x043D)
    LERMONTOV = [string][char[]]@(0x041B, 0x0435, 0x0440, 0x043C, 0x043E, 0x043D, 0x0442, 0x043E, 0x0432)
    ECENIN    = [string][char[]]@(0x0415, 0x0441, 0x0435, 0x043D, 0x0438, 0x043D)
    TYUTCHEV  = [string][char[]]@(0x0422, 0x044E, 0x0442, 0x0447, 0x0435, 0x0432)
    FET       = [string][char[]]@(0x0424, 0x0435, 0x0442)
}

$MAX_PER_AUTHOR = 25
$MAX_SONGS = 60

function Find-WikiVolumes([string]$author) {
    $query = 'intitle:' + $LIT.STIHI + ' ' + $author
    $url = 'https://ru.wikisource.org/w/api.php?action=query&list=search&srsearch=' + [Uri]::EscapeDataString($query) + '&format=json&srlimit=20'
    $json = Get-Text $url $null
    if (-not $json) { return @() }
    try { $obj = $json | ConvertFrom-Json } catch { return @() }
    $titles = @()
    $pat = '^' + $LIT.STIHI + '.*' + $author
    foreach ($r in $obj.query.search) {
        if ($r.title -match $pat) { $titles += $r.title }
    }
    return $titles
}

function Clean-Line([string]$s) {
    $t = $s -replace '\{\{[^}]*\}\}', ''
    $t = $t -replace '\{\d+\}', ''
    $t = $t -replace '\[\[\u041A\u0430\u0442\u0435\u0433\u043E\u0440\u0438\u044F:[^\]]*\]\]', ''
    $t = $t.Trim()
    if ($t -match '^(=+|-{4,}|\{|\||!|<ref|</ref)') { return $null }
    return $t
}

function Split-Poems([string]$raw) {
    $poems = New-Object System.Collections.ArrayList
    $cur = New-Object System.Collections.ArrayList
    $curTitle = $null
    $lines = $raw -split "`r?`n"
    foreach ($ln in $lines) {
        $cl = Clean-Line $ln
        if ($null -eq $cl) { continue }
        if ($cl -match '^\s*=+\s*(.+?)\s*=+\s*$') {
            if ($cur.Count -ge 4 -and $curTitle) { [void]$poems.Add(@{ title = $curTitle; body = $cur }) }
            $cur = New-Object System.Collections.ArrayList
            $curTitle = ($Matches[1] -replace "[=*'']+", '').Trim()
            continue
        }
        if (Test-TitleLine $cl) {
            if ($cur.Count -ge 4 -and $curTitle) { [void]$poems.Add(@{ title = $curTitle; body = $cur }) }
            $cur = New-Object System.Collections.ArrayList
            $curTitle = $cl.Trim($TRIMCH)
            continue
        }
        if ($cl -match $CYR -and $cl.Length -le 150) { [void]$cur.Add($cl) }
    }
    if ($cur.Count -ge 4 -and $curTitle) { [void]$poems.Add(@{ title = $curTitle; body = $cur }) }
    return $poems
}

$idx = 0
foreach ($author in @('PUSHKIN','LERMONTOV','ECENIN','TYUTCHEV','FET')) {
    $a = $LIT[$author]
    Write-Host ("[poetry] {0}: searching wikisource" -f $author)
    $volumes = Find-WikiVolumes $a
    Write-Host ("         found {0} volume(s)" -f $volumes.Count)
    $saved = 0
    foreach ($v in $volumes) {
        if ($saved -ge $MAX_PER_AUTHOR) { break }
        $rawUrl = 'https://ru.wikisource.org/w/index.php?title=' + [Uri]::EscapeDataString($v) + '&action=raw'
        $raw = Get-Text $rawUrl $null
        if (-not $raw) { continue }
        foreach ($p in (Split-Poems $raw)) {
            if ($saved -ge $MAX_PER_AUTHOR) { break }
            $body = (($p.body | Select-Object -First 60) -join "`n")
            if ($body.Length -lt 120) { continue }
            $idx++
            $fn = ('poetry_{0:d3}_{1}.txt' -f $idx, $author.ToLower()) -replace '[^A-Za-z0-9_\.]', ''
            [IO.File]::WriteAllText((Join-Path $dirPoetry $fn), (($p.title + "`n`n" + $body) + "`n"), (New-Object Text.UTF8Encoding $true))
            $saved++
        }
        Start-Sleep -Milliseconds 400
    }
    Write-Host ("         saved {0} poem(s)" -f $saved)
}

# ---------------- songs: lib.ru folk songs / romances ----------------
Write-Host '[songs] downloading lib.ru/KSP/narodnye.txt'
$raw = $null
try {
    $bytes = $wc.DownloadData('https://lib.ru/KSP/narodnye.txt')
    $cand = $null
    foreach ($encName in @('koi8-r', 'windows-1251')) {
        $cand = [Text.Encoding]::GetEncoding($encName).GetString($bytes)
        if ($cand -match '[\u043F\u0435\u0441\u043D\u044B]') { $raw = $cand; Write-Host ('        decoding: ' + $encName); break }
    }
    if (-not $raw) { $raw = $cand }
} catch {
    Write-Host '  [skip] songs source unavailable'
}
if ($raw) {
    $lines = $raw -split "`r?`n"
    $n = $lines.Count
    $cur = New-Object System.Collections.ArrayList
    $savedS = 0
    for ($i = 0; $i -lt $n; $i++) {
        $L = $lines[$i]
        if (Test-ChordLine $L) { continue }
        $lat = [regex]::Matches($L, '[a-zA-Z]').Count
        $cyr = [regex]::Matches($L, $CYR).Count
        if ($lat -gt $cyr) { continue }
        $nextIsChord = (($i + 1) -lt $n) -and (Test-ChordLine $lines[$i + 1])
        if ((Test-SongTitle $L) -and $nextIsChord) {
            if ($cur.Count -ge 4) {
                $idx++
                $fn = ('song_{0:d3}.txt' -f $idx)
                [IO.File]::WriteAllText((Join-Path $dirSongs $fn), (($cur | Select-Object -First 50) -join "`n") + "`n", (New-Object Text.UTF8Encoding $true))
                $savedS++
                if ($savedS -ge $MAX_SONGS) { break }
            }
            $cur = New-Object System.Collections.ArrayList
        }
        [void]$cur.Add($L)
    }
    Write-Host ('[songs] saved {0} song(s)' -f $savedS)
}

$np = @(Get-ChildItem $dirPoetry -Filter '*.txt').Count
$ns = @(Get-ChildItem $dirSongs  -Filter '*.txt').Count
Write-Host ''
Write-Host ('[done] poetry: {0}, songs: {1}' -f $np, $ns)
