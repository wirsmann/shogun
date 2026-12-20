# gitScript.ps1 - get latest edits, build everything, push to GitHub.
#
# All the real work is in build.py (playlists + EPG.xml + copy to the web root).
# EPG_Scrapper (in the folder next to this repo) runs first and adds extra guide listings.
# Logins live in config\accounts.csv (Name,Server,User,Pass), which is in .gitignore.
# Start it with gitScript.bat in the repo root (double-click or Task Scheduler).

$Repo   = Split-Path $PSScriptRoot -Parent                 # repo root (this script is in scripts\)
$Python = "E:\Programming\.venv\Scripts\python.exe"   # "python" from PATH is used if this is missing

Set-Location $Repo
$env:PYTHONIOENCODING = "utf-8"
$started = Get-Date

if (-not (Test-Path $Python)) { $Python = "python" }

$Git = (Get-Command git -ErrorAction SilentlyContinue).Source
if (-not $Git) {
    $Git = Get-ChildItem "$env:LOCALAPPDATA\GitHubDesktop\app-*\resources\app\git\cmd\git.exe" -ErrorAction SilentlyContinue |
        Sort-Object FullName -Descending | Select-Object -First 1 -ExpandProperty FullName
}
if (-not $Git) { Write-Host "Couldn't find git." -ForegroundColor Red; exit 1 }

& $Git -C $Repo symbolic-ref --quiet --short HEAD 2>$null | Out-Null
if ($LASTEXITCODE -ne 0) {
    Write-Host "Repository is in detached HEAD state. Check out main and rerun." -ForegroundColor Red
    exit 1
}

# 1. Pull first, so Channel Studio changes to edits.json are used and the push won't conflict.
#    If a previous run left a half-finished rebase, clear it.
if (Test-Path (Join-Path $Repo ".git\rebase-merge")) { & $Git -C $Repo rebase --abort 2>$null }
Write-Host "===== Pulling latest from GitHub =====" -ForegroundColor Cyan
& $Git -C $Repo pull --rebase --autostash
if ($LASTEXITCODE -ne 0) {
    & $Git -C $Repo rebase --abort 2>$null
    Write-Host "Pull failed; building from the local copy anyway." -ForegroundColor Yellow
}

# 2. Extra guide listings from EPG_Scrapper (next to this repo). It reads the
#    current wes.m3u and EPG.xml and writes work\epg_scrapper.xml, which build.py
#    merges ahead of WebGrab. A failure here doesn't stop the build: build.py
#    just uses the last epg_scrapper.xml.
$EpgScrapper = Join-Path (Split-Path $Repo -Parent) "EPG_Scrapper\run_all.ps1"
if (Test-Path $EpgScrapper) {
    Write-Host "===== EPG_Scrapper (TVPassport + GitHub guides) =====" -ForegroundColor Cyan
    & powershell.exe -NoProfile -ExecutionPolicy Bypass -File $EpgScrapper -Python $Python
    if ($LASTEXITCODE -ne 0) {
        Write-Host "EPG_Scrapper failed (see EPG_Scrapper\epg_builder.log); using its last output." -ForegroundColor Yellow
    }
    Set-Location $Repo
} else {
    Write-Host "EPG_Scrapper not found at $EpgScrapper; skipping." -ForegroundColor Yellow
}

# 3. Build
Write-Host "===== Building playlists and EPG =====" -ForegroundColor Cyan
& $Python (Join-Path $PSScriptRoot "build.py")
if ($LASTEXITCODE -ne 0) { Write-Host "Build failed. Not pushing." -ForegroundColor Red; exit 1 }

# 4. Commit and push
Write-Host "===== GitHub =====" -ForegroundColor Cyan
& $Git -C $Repo add -A
& $Git -C $Repo diff --cached --quiet
if ($LASTEXITCODE -eq 0) {
    Write-Host "Nothing changed." -ForegroundColor Green
} else {
    $stamp = Get-Date -Format "yyyy-MM-dd HH:mm"
    & $Git -C $Repo commit -q -m "Update playlists $stamp"
    if ($LASTEXITCODE -ne 0) { Write-Host "Commit failed." -ForegroundColor Red; exit 1 }

    & $Git -C $Repo push -q
    if ($LASTEXITCODE -ne 0) {
        # Someone pushed in between. Our generated files are newer, so keep ours on conflict.
        Write-Host "Push rejected; rebasing onto GitHub and retrying..." -ForegroundColor Yellow
        & $Git -C $Repo pull --rebase -X theirs
        if ($LASTEXITCODE -ne 0) {
            & $Git -C $Repo rebase --abort 2>$null
            Write-Host "Couldn't rebase. Fix by hand, then rerun." -ForegroundColor Red
            exit 1
        }
        & $Git -C $Repo push -q
        if ($LASTEXITCODE -ne 0) { Write-Host "Push failed." -ForegroundColor Red; exit 1 }
    }
    Write-Host "Pushed to GitHub ($stamp)." -ForegroundColor Green
}

Write-Host ("Finished in {0:N0} seconds." -f ((Get-Date) - $started).TotalSeconds) -ForegroundColor Green
