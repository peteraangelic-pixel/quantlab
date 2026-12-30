#requires -RunAsAdministrator
<#
.SYNOPSIS
  Rejestruje zadanie Harmonogramu 'QuantlabRecorder': recorder startuje przy
  uruchomieniu systemu, a wyzwalacz powtarzalny wskrzesza go po KAZDYM wyjsciu.

.DESCRIPTION
  Katalog roboczy zadania = katalog repo. Zadanie dziala na koncie biezacego
  uzytkownika.

  DLACZEGO WYZWALACZ CO 5 MIN, A NIE SAM RESTART-PO-AWARII (lekcja 2026-07-16):
  broker rutynowo zrywa sesje FIX (os error 10054). Recorder nie ma logiki
  ponownego laczenia - loguje blad, domyka plik i wychodzi z kodem 0. Dla
  Harmonogramu kod 0 to SUKCES, wiec -RestartCount NIGDY by nie zadzialal,
  a trigger AtStartup czeka na reboot. Efekt: 15 h utraconych danych.
  Wyzwalacz powtarzalny + polityka IgnoreNew (nie startuj drugiej instancji,
  gdy pierwsza zyje) wskrzesza recordera w <=5 min po dowolnym wyjsciu.

  WAZNE: zadanie ma byc JEDYNYM wlascicielem procesu. Zatrzymaj recznie
  uruchomione instancje przed startem, inaczej beda dwie sesje pisac do
  data\ticks (duplikaty tickow).

  Wlasciwa naprawa (reconnect w recorderze) - osobne zadanie, patrz ops/README.
  Uruchom w PowerShell jako administrator. Szczegoly: ops/README.md.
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

# Dwa wyzwalacze:
#  1. AtStartup - po restarcie maszyny.
#  2. Powtarzalny co 5 min bez konca - wskrzesza recordera po KAZDYM wyjsciu
#     (takze z kodem 0, np. po zerwaniu sesji FIX przez brokera). Gdy proces
#     zyje, polityka IgnoreNew (nizej) sprawia, ze zadanie sie nie dubluje.
$tBoot = New-ScheduledTaskTrigger -AtStartup
$tRepeat = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) `
    -RepetitionInterval (New-TimeSpan -Minutes 5)
$triggers = @($tBoot, $tRepeat)

# Restart po awarii (dziala tylko przy kodzie != 0 - stad wyzwalacz wyzej);
# brak limitu czasu wykonania (proces dlugozyjacy); dziala na baterii.
$settings = New-ScheduledTaskSettingsSet `
    -RestartInterval (New-TimeSpan -Minutes 1) `
    -RestartCount 999 `
    -ExecutionTimeLimit (New-TimeSpan -Seconds 0) `
    -MultipleInstances IgnoreNew `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -StartWhenAvailable

# Konto biezacego uzytkownika, najwyzsze uprawnienia.
# LogonType S4U (nie Interactive!): proces dziala W TLE, BEZ okna konsoli
# i bez ikony na pasku zadan. Interactive pokazuje konsole recordera, ktora
# latwo zamknac przypadkiem — a to zabija nagrywanie i gubi biezacy .partial.
# S4U dziala tez, gdy user nie jest zalogowany.
$principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType S4U -RunLevel Highest

if (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) {
    Write-Host "Zadanie istnieje - nadpisuje." -ForegroundColor Yellow
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
}

Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $triggers `
    -Settings $settings -Principal $principal `
    -Description "Quantlab tick recorder (FIX QUOTE): autostart + wskrzeszanie co 5 min." | Out-Null

Write-Host "`nZarejestrowano (AtStartup + powtarzanie co 5 min, IgnoreNew)." -ForegroundColor Green
Write-Host "UWAGA: zadanie ma byc JEDYNYM wlascicielem procesu." -ForegroundColor Yellow
Write-Host "Zatrzymaj reczne instancje, inaczej beda duplikaty tickow:" -ForegroundColor Yellow
Write-Host "  Get-Process recorder -ErrorAction SilentlyContinue | Stop-Process" -ForegroundColor Yellow
Write-Host "Start teraz:  Start-ScheduledTask -TaskName $TaskName" -ForegroundColor Green
