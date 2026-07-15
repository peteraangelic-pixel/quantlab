#requires -RunAsAdministrator
<#
.SYNOPSIS
  Wlacza i konfiguruje usluge Czasu Windows (w32time) jako trwaly demon NTP
  z czestym odpytywaniem - lekarstwo na dryf zegara ~90 ms/h tej maszyny.

.DESCRIPTION
  Jednorazowa synchronizacja nie wystarcza: bez uslugi zegar odjezdza ~2 s
  na dobe. Skrypt ustawia zrodlo NTP, interwal odpytywania 15 min, pozwala
  na korekte duzych przesuniec, ustawia autostart uslugi i wymusza resync.

  Uruchom w PowerShell jako administrator. Szczegoly: ops/README.md.
#>

param(
    [string]$NtpServers = "time.google.com,pool.ntp.org",
    [int]$PollIntervalSeconds = 900
)

$ErrorActionPreference = "Stop"

Write-Host "== Konfiguracja synchronizacji czasu (w32time) ==" -ForegroundColor Cyan

# 1. Usluga musi istniec i startowac automatycznie.
Set-Service -Name w32time -StartupType Automatic
if ((Get-Service w32time).Status -ne "Running") {
    Start-Service w32time
}

# 2. Zrodlo NTP + flaga 0x9 (SpecialInterval | Client) dla kazdego serwera.
$peerList = ($NtpServers -split "," | ForEach-Object { "$($_.Trim()),0x9" }) -join " "
& w32tm /config /manualpeerlist:"$peerList" /syncfromflags:manual /reliable:no /update | Out-Host

# 3. Czesty interwal odpytywania i zgoda na korekte duzych offsetow.
#    Przy dryfie 90 ms/h i interwale 900 s zegar nie odjedzie dalej niz ~22 ms.
$paramKey = "HKLM:\SYSTEM\CurrentControlSet\Services\W32Time\TimeProviders\NtpClient"
$cfgKey   = "HKLM:\SYSTEM\CurrentControlSet\Services\W32Time\Config"
Set-ItemProperty -Path $paramKey -Name SpecialPollInterval -Value $PollIntervalSeconds -Type DWord
Set-ItemProperty -Path $cfgKey   -Name MaxPosPhaseCorrection -Value 3600 -Type DWord
Set-ItemProperty -Path $cfgKey   -Name MaxNegPhaseCorrection -Value 3600 -Type DWord

# 4. Przeladuj konfiguracje i wymus pierwsza resynchronizacje.
& w32tm /config /update | Out-Host
Restart-Service w32time
Start-Sleep -Seconds 2
& w32tm /resync /rediscover | Out-Host

Write-Host "`n== Status po synchronizacji ==" -ForegroundColor Cyan
& w32tm /query /status | Out-Host

Write-Host "`nGotowe. Sprawdz dryf po ~1 h:" -ForegroundColor Green
Write-Host "  python -m quantlab_research.sanity data/ticks" -ForegroundColor Green
