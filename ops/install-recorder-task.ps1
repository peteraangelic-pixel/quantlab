#requires -RunAsAdministrator
<#
.SYNOPSIS
  Rejestruje zadanie Harmonogramu 'QuantlabRecorder': recorder startuje przy
  uruchomieniu systemu i wstaje sam po awarii.

.DESCRIPTION
  Katalog roboczy zadania = katalog repo (rodzic ops/), zeby config\recorder.toml
  i data\ticks trafialy we wlasciwe miejsce. Zadanie dziala na koncie biezacego
  uzytkownika. Restart co 1 min, do 999 prob.

  Uruchom w PowerShell jako administrator. Szczegoly i zarzadzanie: ops/README.md.
#>

param(
    [string]$TaskName = "QuantlabRecorder",
    # Katalog repo (z target\release\recorder.exe i config\recorder.toml).
    # Domyslnie rodzic katalogu tego skryptu (ops/); wskaz jawnie, gdy
    # uruchamiasz skrypt spoza wdrozonego repo (np. z worktree bez binarki).
    [string]$RepoRoot = (Split-Path -Parent $PSScriptRoot)
)

$ErrorActionPreference = "Stop"

$repoRoot = $RepoRoot
$exe = Join-Path $repoRoot "target\release\recorder.exe"
$config = Join-Path $repoRoot "config\recorder.toml"

Write-Host "== Rejestracja zadania '$TaskName' ==" -ForegroundColor Cyan
Write-Host "  repo   : $repoRoot"
Write-Host "  exe    : $exe"
Write-Host "  config : $config"

if (-not (Test-Path $exe)) {
    throw "Brak binarki recordera: $exe. Zbuduj: cargo build --release"
}
if (-not (Test-Path $config)) {
    throw "Brak configu: $config. Skopiuj z config\recorder.example.toml i uzupelnij."
}

$action = New-ScheduledTaskAction -Execute $exe -Argument "`"$config`"" -WorkingDirectory $repoRoot
$trigger = New-ScheduledTaskTrigger -AtStartup

# Restart po awarii; brak limitu czasu wykonania (proces dlugozyjacy);
# uruchom nawet na zasilaniu bateryjnym.
$settings = New-ScheduledTaskSettingsSet `
    -RestartInterval (New-TimeSpan -Minutes 1) `
    -RestartCount 999 `
    -ExecutionTimeLimit (New-TimeSpan -Seconds 0) `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -StartWhenAvailable

# Konto biezacego uzytkownika, najwyzsze dostepne uprawnienia.
$principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive -RunLevel Highest

if (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) {
    Write-Host "Zadanie istnieje - nadpisuje." -ForegroundColor Yellow
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
}

Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger `
    -Settings $settings -Principal $principal `
    -Description "Quantlab tick recorder (FIX QUOTE) - autostart + restart po awarii." | Out-Null

Write-Host "`nZarejestrowano. Uwaga: recorder moze juz dzialac jako reczny proces -" -ForegroundColor Green
Write-Host "zatrzymaj stara instancje, zeby uniknac dwoch sesji zapisujacych do data\ticks." -ForegroundColor Yellow
Write-Host "Start teraz:  Start-ScheduledTask -TaskName $TaskName" -ForegroundColor Green
