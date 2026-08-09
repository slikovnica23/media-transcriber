param(
    [string]$ExecutablePath = ""
)

$ErrorActionPreference = "Stop"

$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$projectRoot = (Resolve-Path (Join-Path $scriptDir "..")).Path
if (-not $ExecutablePath) {
    $ExecutablePath = Join-Path $projectRoot "dist\MediaTranscriber\MediaTranscriber.exe"
}

$resolvedExe = (Resolve-Path -LiteralPath $ExecutablePath).Path
$desktopPath = [Environment]::GetFolderPath("Desktop")
$shortcutPath = Join-Path $desktopPath "MediaTranscriber.lnk"
$workingDirectory = Split-Path -Parent $resolvedExe

$shell = New-Object -ComObject WScript.Shell
$shortcut = $shell.CreateShortcut($shortcutPath)
$shortcut.TargetPath = $resolvedExe
$shortcut.WorkingDirectory = $workingDirectory
$shortcut.IconLocation = "$resolvedExe,0"
$shortcut.Description = "Media Transcriber speech transcription"
$shortcut.Save()

Write-Host "Shortcut created: $shortcutPath"
Write-Host "Target: $resolvedExe"
