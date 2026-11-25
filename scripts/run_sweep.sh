#!/usr/bin/env bash
# The main experiment: every policy under every skew and churn level, a few
# trials each. Runs one at a time (they share the same networks), skips runs
# that already have a summary, so it can be stopped and restarted.
#
#   scripts/run_sweep.sh [out_dir]          default: results/sweep
#
# Trials go round the outside, so after the first pass every cell has one
# result and the rest only add confidence.
set -euo pipefail
cd "$(dirname "$0")/.."

out=${1:-results/sweep}
python=${PYTHON:-python3}
policies=${POLICIES:-"roundrobin hash leastloaded consistent bounded"}
alphas=${ALPHAS:-"0.6 1.0 1.4"}
churns=${CHURNS:-"0 15 5"}
trials=${TRIALS:-3}
duration=${DURATION:-45s}

mkdir -p "$out"
docker compose build > /dev/null

for trial in $(seq 1 "$trials"); do
	for alpha in $alphas; do
		for churn in $churns; do
			for policy in $policies; do
				if [ -n "${DEADLINE_EPOCH:-}" ] && [ "$(date +%s)" -ge "$DEADLINE_EPOCH" ]; then
					echo "$(date +%H:%M:%S) deadline reached, stopping"
					exit 0
				fi
				name="a${alpha}_c${churn}_${policy}_t${trial}"
				dir="$out/$name"
				[ -f "$dir/summary.json" ] && continue

				mkdir -p "$dir"
				sed -e "s/^  policy: .*/  policy: $policy/" \
					-e "s/^  zipf_alpha: .*/  zipf_alpha: $alpha/" \
					-e "s/^  duration: .*/  duration: $duration/" \
					-e "s/^  seed: .*/  seed: $((41 + trial))/" \
					configs/sweep.yaml > "$dir/run.yaml"

				echo "$(date +%H:%M:%S) $name"
				scripts/run_experiment.sh "$dir/run.yaml" "$dir" "$churn" > /dev/null
				rm -f "$dir/run.yaml"
				"$python" analysis/analyze_run.py "$dir" | sed 's/^/    /'
			done
		done
	done
done
echo "$(date +%H:%M:%S) sweep done"
