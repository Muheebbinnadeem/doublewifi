# Enables simultaneous Wi-Fi + Ethernet connections on Windows 10/11
# by disabling Windows' fMinimizeConnections policy.

$isAdmin = ([Security.Principal.WindowsPrincipal] [Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $isAdmin) {
    Write-Host "[DoubleWiFi] Requesting Administrator privileges..."
    Start-Process powershell.exe -Verb RunAs -ArgumentList "-NoProfile -ExecutionPolicy Bypass -File `"$PSCommandPath`""
    exit
}

$regPath = "HKLM:\SOFTWARE\Policies\Microsoft\Windows\WcmSvc\GroupPolicy"
if (!(Test-Path $regPath)) {
    New-Item -Path $regPath -Force | Out-Null
}

Set-ItemProperty -Path $regPath -Name "fMinimizeConnections" -Value 0 -Type DWord
Set-ItemProperty -Path $regPath -Name "fBlockNonDomain" -Value 0 -Type DWord

Write-Host "[DoubleWiFi] Simultaneous Wi-Fi + Ethernet enabled (fMinimizeConnections = 0)." -ForegroundColor Green
Write-Host ""
Get-NetAdapter | Where-Object { $_.Status -eq "Up" } | Format-Table Name, InterfaceDescription, ifIndex, LinkSpeed -AutoSize
Pause
