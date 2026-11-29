# Creates a Desktop shortcut for one-click daily launch of DoubleWiFi on Windows.
$RepoDir = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
$Desktop = [Environment]::GetFolderPath("Desktop")
$ShortcutPath = Join-Path $Desktop "DoubleWiFi.lnk"

$WshShell = New-Object -ComObject WScript.Shell
$Shortcut = $WshShell.CreateShortcut($ShortcutPath)
$Shortcut.TargetPath = Join-Path $RepoDir "start.bat"
$Shortcut.WorkingDirectory = $RepoDir
$Shortcut.Description = "DoubleWiFi Multi-WAN Speed Combiner | Made by Muheeb Bin Nadeem | Support Askari Bank: 02110200000209"
$Shortcut.Save()

Write-Host "[DoubleWiFi] Created Desktop shortcut: $ShortcutPath" -ForegroundColor Green
