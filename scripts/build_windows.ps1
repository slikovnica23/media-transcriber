$ErrorActionPreference = "Stop"

$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$projectRoot = (Resolve-Path (Join-Path $scriptDir "..")).Path
$pythonExe = Join-Path $projectRoot ".venv\Scripts\python.exe"
$specPath = Join-Path $projectRoot "packaging\MediaTranscriber.spec"

if (-not (Test-Path -LiteralPath $pythonExe)) {
    throw "Virtual environment Python not found: $pythonExe. Create .venv first."
}
if (-not (Test-Path -LiteralPath $specPath)) {
    throw "PyInstaller spec not found: $specPath"
}

Push-Location $projectRoot
try {
    & $pythonExe -m PyInstaller `
        --noconfirm `
        --clean `
        $specPath

    if ($LASTEXITCODE -ne 0) {
        throw "PyInstaller build failed. Exit code: $LASTEXITCODE"
    }
}
finally {
    Pop-Location
}

$outputPath = Join-Path $projectRoot "dist\MediaTranscriber\MediaTranscriber.exe"
Write-Host "Build complete: $outputPath"
Write-Host "Models are downloaded separately on first use to the user data directory."
Write-Host "You may also place a manually downloaded model beside the exe in models\."
