#!/usr/bin/env bash
# Two follow-up experiments, resumable like the others:
#   1. ablation of the sticky policy: both changes, smoothing only, memory
#      only, neither — at high skew without churn, and under churn
#   2. pool size 10: every policy with 10 backends under churn every 5 s
set -euo pipefail
cd "$(dirname "$0")/.."

python=${PYTHON:-python3}
trials=${TRIALS:-2}
duration=${DURATION:-45s}

run() { # run <dir> <config> <churn>
	local dir=$1 cfg=$2 churn=$3
	echo "$(date +%H:%M:%S) $(basename "$dir")"
	scripts/run_experiment.sh "$cfg" "$dir" "$churn" > /dev/null
	rm -f "$cfg"
	"$python" analysis/analyze_run.py "$dir" | sed 's/^/    /'
}

config() { # config <base> <policy> <alpha> <trial>
	sed -e "s/^  policy: .*/  policy: $2/" \
		-e "s/^  zipf_alpha: .*/  zipf_alpha: $3/" \
		-e "s/^  duration: .*/  duration: $duration/" \
		-e "s/^  seed: .*/  seed: $((41 + $4))/" "$1"
}

docker compose build > /dev/null

for t in $(seq 1 "$trials"); do
	for cond in "1.4 0" "1.0 5"; do
		set -- $cond
		alpha=$1 churn=$2
		for v in sticky sticky-nosmooth sticky-nomemory sticky-neither; do
			dir=results/ext_ablation/${v}_a${alpha}_c${churn}_t$t
			[ -f "$dir/summary.json" ] && continue
			mkdir -p "$dir"
			config configs/sweep.yaml "$v" "$alpha" "$t" > "$dir/run.yaml"
			run "$dir" "$dir/run.yaml" "$churn"
		done
	done
done

export COMPOSE_PROFILES=ten
for t in $(seq 1 "$trials"); do
	for policy in roundrobin hash leastloaded consistent bounded sticky; do
		dir=results/ext_pool10/${policy}_t$t
		[ -f "$dir/summary.json" ] && continue
		mkdir -p "$dir"
		config configs/sweep10.yaml "$policy" 1.0 "$t" > "$dir/run.yaml"
		run "$dir" "$dir/run.yaml" 5
	done
done
docker compose down --remove-orphans > /dev/null 2>&1 || true
echo "$(date +%H:%M:%S) more done"
