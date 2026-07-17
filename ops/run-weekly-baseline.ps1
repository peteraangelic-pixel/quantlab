<#
.SYNOPSIS
  Cotygodniowy przebieg baseline_lgbm na wlasnych nagraniach (LOKALNY -
  ticki nie sa w repo, wiec CI tego nie zrobi).

.DESCRIPTION
  Kolejnosc: (1) bramka sanity (kod 2 = twardy blad danych -> przerywamy,
  kod 1 = znane ostrzezenia demo-feedu -> jedziemy dalej), (2) baseline
  LightGBM per symbol. Kazdy przebieg baseline_lgbm SAM dopisuje wpis do
  research/experiments.jsonl (rejestr liczy KAZDA probe - deflated Sharpe).
  Log przebiegu: ops\logs\weekly-baseline-<data>.log.

  Uruchamiane przez zadanie QuantlabWeeklyBaseline (install-weekly-
  baseline-task.ps1) albo recznie - nie wymaga administratora.
#>

param(
    [string]$RepoRoot = (Split-Path -Parent $PSScriptRoot),
    # EURUSD pominiety swiadomie: spread demo ~0 zaklamuje etykiety
    # wykonywalne (label_long bez kosztu). XTIUSD: nie streamuje.
    [string[]]$Symbols = @("XAUUSD", "NAS100", "US500", "USDJPY", "BTCUSD")
)

$ErrorActionPreference = "Continue"

$logDir = Join-Path $RepoRoot "ops\logs"
New-Item -ItemType Directory -Force $logDir | Out-Null
$log = Join-Path $logDir ("weekly-baseline-{0}.log" -f (Get-Date -Format "yyyyMMdd-HHmmss"))

$py = Join-Path $RepoRoot "research\.venv\Scripts\python.exe"
$ticks = Join-Path $RepoRoot "data\ticks"
$env:PYTHONIOENCODING = "utf-8"
$env:PYTHONPATH = Join-Path $RepoRoot "research"

"=== weekly baseline $(Get-Date -Format o) ===" | Tee-Object $log -Append

& $py -m quantlab_research.sanity $ticks 2>&1 | Tee-Object $log -Append
$sanity = $LASTEXITCODE
"sanity exit: $sanity" | Tee-Object $log -Append
if ($sanity -eq 2) {
    "TWARDY BLAD DANYCH - baseline przerwany (napraw potok, patrz log sanity)." |
        Tee-Object $log -Append
    exit 2
}

$failed = 0
foreach ($s in $Symbols) {
    "--- baseline $s ---" | Tee-Object $log -Append
    & $py -m quantlab_research.baseline_lgbm $ticks $s 2>&1 | Tee-Object $log -Append
    if ($LASTEXITCODE -ne 0) { $failed++ }
}

"gotowe; niepowodzen: $failed; log: $log" | Tee-Object $log -Append
exit $(if ($failed -gt 0) { 1 } else { 0 })
