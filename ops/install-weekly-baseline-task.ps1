#requires -RunAsAdministrator
<#
.SYNOPSIS
  Rejestruje zadanie Harmonogramu 'QuantlabWeeklyBaseline': cotygodniowy
  przebieg baseline_lgbm na wlasnych nagraniach (sobota 10:00 lokalnie).

.DESCRIPTION
  Dlaczego LOKALNIE, nie w CI: ticki (data\ticks) nie sa w repo i nigdy
  nie beda (gitignored). Sobota rano = rynek zamkniety (FX/metale/indeksy),
  tydzien danych kompletny, recorder ma najmniej pracy.

  Zadanie wykonuje ops\run-weekly-baseline.ps1: bramka sanity, potem
  baseline per symbol; wyniki laduja w research\experiments.jsonl (rejestr
  eksperymentow), log w ops\logs\.

  Konwencje jak QuantlabRecorder: S4U (bez okna, dziala bez zalogowania),
  IgnoreNew, StartWhenAvailable (nadrabia, gdy maszyna spala o 10:00).
#>

param(
    [string]$TaskName = "QuantlabWeeklyBaseline",
    [string]$RepoRoot = (Split-Path -Parent $PSScriptRoot),
    [string]$At = "10:00"
)

$ErrorActionPreference = "Stop"

$runner = Join-Path $RepoRoot "ops\run-weekly-baseline.ps1"
$py = Join-Path $RepoRoot "research\.venv\Scripts\python.exe"

Write-Host "== Rejestracja zadania '$TaskName' ==" -ForegroundColor Cyan
Write-Host "  repo   : $RepoRoot"
Write-Host "  runner : $runner"

if (-not (Test-Path $runner)) { throw "Brak skryptu: $runner" }
if (-not (Test-Path $py)) { throw "Brak venv: $py (utworz research\.venv)" }

$action = New-ScheduledTaskAction -Execute "powershell.exe" `
    -Argument "-NoProfile -ExecutionPolicy Bypass -File `"$runner`"" `
    -WorkingDirectory $RepoRoot

$trigger = New-ScheduledTaskTrigger -Weekly -DaysOfWeek Saturday -At $At

# Limit 4 h: baseline na tygodniu tickow to minuty; wiszacy proces nie ma
# prawa dozyc do poniedzialkowego otwarcia rynku.
$settings = New-ScheduledTaskSettingsSet `
    -ExecutionTimeLimit (New-TimeSpan -Hours 4) `
    -MultipleInstances IgnoreNew `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -StartWhenAvailable

$principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType S4U -RunLevel Highest

if (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) {
    Write-Host "Zadanie istnieje - nadpisuje." -ForegroundColor Yellow
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
}

Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger `
    -Settings $settings -Principal $principal `
    -Description "Quantlab: cotygodniowy baseline LightGBM na wlasnych tickach (sanity gate + experiments.jsonl)." | Out-Null

Write-Host "`nZarejestrowano (sobota $At, S4U, limit 4 h)." -ForegroundColor Green
Write-Host "Test teraz:  Start-ScheduledTask -TaskName $TaskName" -ForegroundColor Green
