#!/usr/bin/env bash
# Regenerate every table and figure from whatever results exist.
#   scripts/analyze_all.sh            -> figures/ (paper size) and figures/slides/
set -uo pipefail
cd "$(dirname "$0")/.."
py=${PYTHON:-python3}
out=figures
mkdir -p "$out/slides"
$py analysis/plot_sweep.py results/sweep "$out"
$py analysis/plot_sweep.py results/sweep "$out/slides" --slides
$py analysis/queue_model.py results/sweep "$out"
$py analysis/churn_cost.py results/sweep "$out"
[ -d results/ext_gray ] && $py analysis/gray_failure.py results/ext_gray "$out"
$py analysis/detection.py results/sweep "$out"
$py analysis/dead_backend.py "$out" results/sweep
$py analysis/clock_check.py "$out" $(ls -d results/*/ | grep -v invalid)
[ -d results/ext_autoscale ] && $py analysis/autoscale.py results/ext_autoscale "$out"
$py analysis/stats.py results/sweep "$out"
$py analysis/followups.py results "$out"
$py analysis/overhead.py results/sweep "$out"
[ -d results/ext_load ] && $py analysis/load_sweep.py results/ext_load "$out"
$py analysis/night.py results "$out"
$py analysis/ledger.py results "$out"
$py analysis/report_numbers.py results "$out" report/numbers.tex
mkdir -p report/figures
for f in tradeoff remap p99_by_churn gray_failure load_sweep queue_model churn_cost cdf autoscale; do
	[ -f "$out/$f.pdf" ] && cp "$out/$f.pdf" report/figures/
done
echo "tables and figures in $out/, report numbers in report/numbers.tex"
