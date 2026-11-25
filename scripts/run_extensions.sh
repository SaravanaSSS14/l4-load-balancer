#!/usr/bin/env bash
# Extension experiments, run after the main sweep:
#   1. our sticky bounded policy over the same grid as the main sweep
#   2. gray failure: backend-3 becomes 4x slower 15 s into the run (alpha 1.0)
#   3. bounded-load consistent hashing with different epsilon (alpha 1.4, no churn)
#   4. every policy with the WAN regions switched on (alpha 1.0, no churn)
# Resumable like the sweep: runs with a summary.json are skipped.
set -euo pipefail
cd "$(dirname "$0")/.."

python=${PYTHON:-python3}
trials=${TRIALS:-2}
duration=${DURATION:-45s}

run() { # run <dir> <config>
	local dir=$1 cfg=$2
	echo "$(date +%H:%M:%S) $(basename "$dir")"
	scripts/run_experiment.sh "$cfg" "$dir" 0 > /dev/null
	rm -f "$cfg"
	"$python" analysis/analyze_run.py "$dir" | sed 's/^/    /'
}

POLICIES=sticky PYTHON="$python" scripts/run_sweep.sh results/sweep

for t in $(seq 1 3); do
	for policy in roundrobin hash leastloaded consistent bounded sticky; do
		dir=results/ext_gray/${policy}_t$t
		[ -f "$dir/summary.json" ] && continue
		mkdir -p "$dir"
		sed -e "s/^  policy: .*/  policy: $policy/" \
			-e "s/^  duration: .*/  duration: $duration/" \
			-e "s/^  seed: .*/  seed: $((41 + t))/" \
			configs/sweep.yaml > "$dir/run.yaml"
		SLOW_FACTOR=4 SLOW_AFTER=15s run "$dir" "$dir/run.yaml"
	done
done

for eps in 0.1 0.25 0.5 1 2; do
	for t in $(seq 1 "$trials"); do
		dir=results/ext_eps/e${eps}_t$t
		[ -f "$dir/summary.json" ] && continue
		mkdir -p "$dir"
		sed -e "s/^  policy: .*/  policy: bounded/" \
			-e "s/^  bound_epsilon: .*/  bound_epsilon: $eps/" \
			-e "s/^  zipf_alpha: .*/  zipf_alpha: 1.4/" \
			-e "s/^  duration: .*/  duration: $duration/" \
			-e "s/^  seed: .*/  seed: $((41 + t))/" \
			configs/sweep.yaml > "$dir/run.yaml"
		run "$dir" "$dir/run.yaml"
	done
done

# Regions on: the sweep config with demo.yaml's region delays and losses.
for policy in roundrobin hash leastloaded consistent bounded sticky; do
	dir=results/ext_regions/$policy
	[ -f "$dir/summary.json" ] && continue
	mkdir -p "$dir"
	awk 'NR == FNR { if ($0 ~ /^  - \{ name:/) r = r $0 "\n"; next }
	     /^  - \{ name:/ { if (!done) { printf "%s", r; done = 1 }; next }
	     { print }' configs/demo.yaml configs/sweep.yaml |
		sed -e "s/^  policy: .*/  policy: $policy/" -e "s/^  duration: .*/  duration: $duration/" > "$dir/run.yaml"
	run "$dir" "$dir/run.yaml"
done
echo "$(date +%H:%M:%S) extensions done"
