#!/usr/bin/env bash
# Load sweep: every policy at increasing offered load (alpha 1.0, no churn),
# to find where each one's tail latency breaks. Container CPU is sampled
# once a second into cpu.csv. Also adds P2C to the gray-failure runs.
# Trials go round the outside so one full pass finishes first. Resumable.
set -euo pipefail
cd "$(dirname "$0")/.."
. scripts/portable.sh

python=${PYTHON:-python3}
trials=${TRIALS:-2}
duration=${DURATION:-45s}
rates=${RATES:-"300 450 600 900 1200"}
policies=${POLICIES:-"roundrobin hash leastloaded p2c consistent bounded sticky"}

sample_cpu() { # sample_cpu <file>: until killed
	echo "ts_unix_ms,container,cpu_percent" > "$1"
	while true; do
		ts=$(now_ms)
		docker stats --no-stream --format '{{.Name}},{{.CPUPerc}}' 2> /dev/null |
			sed -e "s/^/$ts,/" -e 's/%$//' >> "$1" || true
		sleep 1
	done
}

run() { # run <dir> <config> [env...]
	local dir=$1 cfg=$2
	shift 2
	echo "$(date +%H:%M:%S) $(basename "$dir")"
	sample_cpu "$dir/cpu.csv" &
	local sampler=$!
	env "$@" scripts/run_experiment.sh "$cfg" "$dir" 0 > /dev/null || true
	kill "$sampler" 2> /dev/null || true
	wait "$sampler" 2> /dev/null || true
	rm -f "$cfg"
	"$python" analysis/analyze_run.py "$dir" | sed 's/^/    /'
}

docker compose build > /dev/null

for t in $(seq 1 3); do
	dir=results/ext_gray/p2c_t$t
	[ -f "$dir/summary.json" ] && continue
	mkdir -p "$dir"
	sed -e "s/^  policy: .*/  policy: p2c/" -e "s/^  duration: .*/  duration: $duration/" \
		-e "s/^  seed: .*/  seed: $((41 + t))/" configs/sweep.yaml > "$dir/run.yaml"
	run "$dir" "$dir/run.yaml" SLOW_FACTOR=4 SLOW_AFTER=15s
done

for t in $(seq 1 "$trials"); do
	for rate in $rates; do
		for policy in $policies; do
			if [ -n "${DEADLINE_EPOCH:-}" ] && [ "$(date +%s)" -ge "$DEADLINE_EPOCH" ]; then
				echo "$(date +%H:%M:%S) deadline reached, stopping"
				exit 0
			fi
			dir=results/ext_load/r${rate}_${policy}_t$t
			[ -f "$dir/summary.json" ] && continue
			mkdir -p "$dir"
			sed -e "s/^  policy: .*/  policy: $policy/" \
				-e "s/^  rate_per_region: .*/  rate_per_region: $rate/" \
				-e "s/^  duration: .*/  duration: $duration/" \
				-e "s/^  seed: .*/  seed: $((41 + t))/" configs/sweep.yaml > "$dir/run.yaml"
			run "$dir" "$dir/run.yaml"
		done
	done
done
echo "$(date +%H:%M:%S) load sweep done"
