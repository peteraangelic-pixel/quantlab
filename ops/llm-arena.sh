#!/bin/bash
# Arena LLM: kolejno laduje kazdy model (jeden naraz, 8 GB VRAM)
# i gra 25 min na koncie demo przez runner llm.
set -u
LMS="$HOME/.lmstudio/bin/lms.exe"
RUNNER="C:/Users/Vizua/quantlab/.claude/worktrees/trader-chaos/target/release/runner.exe"
CONFIG="C:/Users/Vizua/quantlab/config/recorder.toml"
AUDIT="C:/Users/Vizua/quantlab/data/llm_arena_audit.jsonl"
STATS="C:/Users/Vizua/quantlab/data/llm_arena_stats.jsonl"
cd "C:/Users/Vizua/quantlab/.claude/worktrees/trader-chaos"

MODELS=(
  "google/gemma-3-4b"
  "qwen3.5-4b"
  "google/gemma-4-e4b"
  "qwen/qwen3.5-9b"
  "functiongemma-270m-it"
  "google/gemma-4-26b-a4b-qat"
  "qwen/qwen3.6-27b"
)

for m in "${MODELS[@]}"; do
  echo "=== $(date -u +%H:%M:%S) ARENA: laduje $m ==="
  "$LMS" unload --all
  "$LMS" load "$m" -y --context-length 8192 || "$LMS" load "$m" -y || {
    echo "!!! nie zaladowano $m — pomijam"; continue; }
  sleep 5
  "$RUNNER" "$CONFIG" llm --model "$m" --duration-min 25 \
    --audit "$AUDIT" --stats "$STATS" 2>&1 | grep -vE "INFO.*ramka"
  echo "=== $(date -u +%H:%M:%S) ARENA: koniec $m (kod $?) ==="
done

# Przywroc szybki model — raporty weekendowego runnera go szukaja.
"$LMS" unload --all
"$LMS" load "google/gemma-3-4b" -y
echo "=== ARENA ZAKONCZONA $(date -u +%H:%M:%S) ==="
