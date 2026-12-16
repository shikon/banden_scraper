$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot

python scraper.py
if ($LASTEXITCODE -ne 0) {
    exit $LASTEXITCODE
}

git add docs/data/prices.json docs/data/prices.csv
git diff --cached --quiet
if ($LASTEXITCODE -eq 0) {
    Write-Host "No changes to push."
} else {
    $today = Get-Date -Format 'yyyy-MM-dd'
    git commit -m "chore: update tire price ($today)"
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    git push
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    Write-Host "Pushed updated price history to GitHub."
}
