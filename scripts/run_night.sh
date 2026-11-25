#!/usr/bin/env bash
# The overnight runs, most valuable first. Resumable.
#   1. trials 4-5 of the main sweep, so every cell has the 5 trials the
#      proposal promised (all six policies), and P2C over the whole grid
#   2. heavy hitter: one client sends 30 % of all traffic (alpha 1.0)
#   3. load sweep extended to 1,500 and 2,000 req/s per region
#   4. pool size 10 over the whole churn grid (alpha 1.0, 3 trials)
#   5. 5-minute runs (alpha 1.0, no churn and churn 5 s) to check that the
#      45 s runs give the same answers
set -euo pipefail
cd "$(dirname "$0")/.."

python=${PYTHON:-python3}
export PYTHON="$python"
duration=${DURATION:-45s}
all="roundrobin hash leastloaded p2c consistent bounded sticky"

run() { # run <dir> <config> <churn> [env...]
	local dir=$1 cfg=$2 churn=$3
	shift 3
	echo "$(date +%H:%M:%S) $dir"
	env "$@" scripts/run_experiment.sh "$cfg" "$dir" "$churn" > /dev/null || true
	rm -f "$cfg"
	"$python" analysis/analyze_run.py "$dir" | sed 's/^/    /'
}

config() { # config <base> <policy> <alpha> <trial> <duration> [heavy_share]
	sed -e "s/^  policy: .*/  policy: $2/" \
		-e "s/^  zipf_alpha: .*/  zipf_alpha: $3/" \
		-e "s/^  seed: .*/  seed: $((41 + $4))/" \
		-e "s/^  duration: .*/  duration: $5/" \
		-e "s/^  heavy_share: .*/  heavy_share: ${6:-0.0}/" "$1"
}

docker compose build > /dev/null

# 1. five trials everywhere
TRIALS=5 scripts/run_sweep.sh results/sweep
POLICIES="sticky p2c" TRIALS=5 scripts/run_sweep.sh results/sweep

# 2. heavy hitter
for t in 1 2; do
	for p in $all; do
		dir=results/ext_heavy/${p}_t$t
		[ -f "$dir/summary.json" ] && continue
		mkdir -p "$dir"
		config configs/sweep.yaml "$p" 1.0 "$t" "$duration" 0.3 > "$dir/run.yaml"
		run "$dir" "$dir/run.yaml" 0
	done
done

# 3. load sweep, two more levels
RATES="1500 2000" scripts/run_load.sh

# 4. ten backends over the churn grid
export COMPOSE_PROFILES=ten
for t in 1 2 3; do
	for churn in 0 15 5; do
		for p in $all; do
			dir=results/ext_pool10_grid/${p}_c${churn}_t$t
			[ -f "$dir/summary.json" ] && continue
			mkdir -p "$dir"
			config configs/sweep10.yaml "$p" 1.0 "$t" "$duration" > "$dir/run.yaml"
			run "$dir" "$dir/run.yaml" "$churn"
		done
	done
done
docker compose down --remove-orphans > /dev/null 2>&1 || true
unset COMPOSE_PROFILES

# 5. long runs
for churn in 0 5; do
	for p in $all; do
		dir=results/ext_long/${p}_c$churn
		[ -f "$dir/summary.json" ] && continue
		mkdir -p "$dir"
		config configs/sweep.yaml "$p" 1.0 1 300s > "$dir/run.yaml"
		run "$dir" "$dir/run.yaml" "$churn"
	done
done
echo "$(date +%H:%M:%S) night done"
