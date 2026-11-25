#!/usr/bin/env bash
# The overnight runs, most valuable first, with a hard stop. Resumable.
#   1. trials 4-5 of the main sweep (the 5 trials the proposal promised)
#   2. heavy hitter: one client sends 30 % of all traffic (alpha 1.0)
#   3. pool size 10 without churn and with churn every 15 s (2 trials)
#   4. 5-minute runs under churn for four policies, to check run length
#   5. P2C over the whole skew x churn grid (3 trials)
# (Load beyond 4,800 req/s is left out: at that point the test bed itself,
# not the backends, uses most of the 16 cores, so it would measure the
# laptop rather than the policies.)
# DEADLINE (HH:MM, default 01:10): no new run starts after it.
set -euo pipefail
cd "$(dirname "$0")/.."

python=${PYTHON:-python3}
export PYTHON="$python"
duration=${DURATION:-45s}
all="roundrobin hash leastloaded p2c consistent bounded sticky"

deadline=$(date -d "${DEADLINE:-01:10}" +%s)
[ "$deadline" -lt "$(date +%s)" ] && deadline=$((deadline + 86400))
export DEADLINE_EPOCH=$deadline
in_time() { [ "$(date +%s)" -lt "$DEADLINE_EPOCH" ] || { echo "$(date +%H:%M:%S) deadline reached"; exit 0; }; }

run() { # run <dir> <config> <churn> [env...]
	local dir=$1 cfg=$2 churn=$3
	shift 3
	in_time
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
POLICIES=sticky TRIALS=5 scripts/run_sweep.sh results/sweep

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

# 3. ten backends, the churn levels not yet covered
export COMPOSE_PROFILES=ten
for t in 1 2; do
	for churn in 0 15; do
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

# 4. long runs under churn
for p in hash consistent sticky leastloaded; do
	dir=results/ext_long/${p}_c5
	[ -f "$dir/summary.json" ] && continue
	mkdir -p "$dir"
	config configs/sweep.yaml "$p" 1.0 1 300s > "$dir/run.yaml"
	run "$dir" "$dir/run.yaml" 5
done
# 5. P2C over the grid
in_time
POLICIES=p2c TRIALS=3 scripts/run_sweep.sh results/sweep

echo "$(date +%H:%M:%S) night done"
