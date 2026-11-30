#!/usr/bin/env bash
# Full backbone benchmark: every candidate in both roles, 4 processes at a time, resumable.
cd "$(dirname "$0")/../.."
ASSIST="gemma4:31b gpt-oss:120b deepseek-v4.1-flash deepseek-v4-pro:0813 glm-5.3 glm-5.3-flash kimi-k2.6 kimi-k3 nemotron-3-super mimo-v2.6-pro minimax-m3 mistral-large-4"
OPP="$ASSIST mimo-v2.6-flash"
mkdir -p benchmarks/backbones/results/logs
{ echo "control none"; for m in $OPP; do echo "opponent $m"; done; for m in $ASSIST; do echo "assistant $m"; done; for m in $ASSIST; do echo "assistant_opt $m"; done; } |
  xargs -P 4 -L 1 sh -c '.venv/bin/python benchmarks/backbones/bench.py "$0" "$1" --plan full > "benchmarks/backbones/results/logs/$0-$(echo $1 | tr : _).log" 2>&1'
echo ALL DONE
