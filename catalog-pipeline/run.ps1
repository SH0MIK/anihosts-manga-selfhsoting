param(
    [ValidateSet("menu","dashboard","rebuild","export","sync","backfill-images","backfill-chapters","check","stats")]
    [string]$Action = "menu"
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
$Py = (Get-Command python -ErrorAction SilentlyContinue).Source
if (-not $Py) {
    $cand = "C:\Users\anige\AppData\Local\Microsoft\WindowsApps\python3.13.exe"
    if (Test-Path $cand) { $Py = $cand } else { throw "Python not found in PATH." }
}

function Run-Script([string]$RelPath, [string[]]$ArgsList = @()) {
    Write-Host "`n>>> $RelPath $($ArgsList -join ' ')" -ForegroundColor Cyan
    & $Py -u (Join-Path $Root $RelPath) @ArgsList
}

if ($Action -eq "menu") {
    Write-Host "=== Anihosts Manga Catalog Pipeline ($Root) ===" -ForegroundColor Green
    Write-Host "  1) Dashboard       (http://127.0.0.1:8787)"
    Write-Host "  2) Rebuild Catalog (merge all 9 sources -> output/catalog_master.db + 5 CSVs)"
    Write-Host "  3) Export Bundle   (refresh output/anihosts_integration/)"
    Write-Host "  4) Auto-Sync       (watch all 9 DBs every 5 min)"
    Write-Host "  5) Backfill Images (priority MangaDex GOLD images, <=250 ch cap)"
    Write-Host "  6) Backfill Ch     (priority MangaDex missing chapter lists, <=250 ch cap)"
    Write-Host "  7) Integrity Check (PRAGMA quick_check on all 10 SQLite DBs)"
    Write-Host "  8) Catalog Stats   (exact counts + strict MAL/Banner/Volumes funnel)"
    $pick = Read-Host "Choose 1-8"
    $map = @{
        "1"="dashboard"; "2"="rebuild"; "3"="export"; "4"="sync";
        "5"="backfill-images"; "6"="backfill-chapters"; "7"="check"; "8"="stats"
    }
    if (-not $map.ContainsKey($pick)) { Write-Host "Cancelled."; exit 0 }
    $Action = $map[$pick]
}

switch ($Action) {
    "dashboard"         { Run-Script "scripts\dashboard\dashboard.py" @("--host","127.0.0.1","--port","8787") }
    "rebuild"           { Run-Script "scripts\pipeline\rebuild_unified_catalog.py" }
    "export"            { Run-Script "scripts\pipeline\export_anihosts_bundle.py" @("--skip-live-match") }
    "sync"              { Run-Script "scripts\pipeline\live_catalog_sync.py" @("--interval","300","--skip-initial") }
    "backfill-images"   { Run-Script "scripts\backfill\backfill_gold_images.py" @("--delay","1.55","--max-chapters","250") }
    "backfill-chapters" { Run-Script "scripts\backfill\backfill_md_chapters.py" @("--delay","0.35","--max-chapters","250") }
    "check"             { Run-Script "scripts\tools\integrity_check_all.py" }
    "stats"             { Run-Script "scripts\tools\catalog_stats.py" }
}
