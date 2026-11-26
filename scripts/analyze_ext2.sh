#!/usr/bin/env bash
# Extensions after the freeze: everything goes to figures/ext2/, never to the
# frozen figures/ or report/numbers.tex.
#   scripts/analyze_ext2.sh
set -uo pipefail
cd "$(dirname "$0")/.."
py=${PYTHON:-python3}
out=figures/ext2
mkdir -p "$out/a1.4"
$py analysis/client_fairness.py results/sweep "$out" 1.0
$py analysis/client_fairness.py results/sweep "$out/a1.4" 1.4
$py analysis/gray_detector.py results "$out"
$py analysis/gray_factor.py results "$out"
$py analysis/damped.py results "$out"
echo "extension tables and figures in $out/"
