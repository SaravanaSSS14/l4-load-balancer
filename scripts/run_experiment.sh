#!/usr/bin/env bash
# Runs one experiment and leaves everything it produced in the run folder:
# the config used, the generator's gen.csv and console output, one CSV per
# backend, the LB's pool events and log, and (with churn) the churn schedule.
#
#   [DURATION=30s] scripts/run_experiment.sh <config.yaml> <run_dir> [churn_period_s] [lb_policy]
#
# With a churn period P, a backend is stopped every 2P seconds and started
# again P seconds later, cycling through the pool. The LB is never told: it
# has to notice through its health checks, like it would in real life.
set -euo pipefail
cd "$(dirname "$0")/.."
. scripts/portable.sh

config=$1
run_dir=$2
churn=${3:-0}
policy=${4:-}

mkdir -p "$run_dir"
run_dir=$(cd "$run_dir" && pwd)
cp "$config" "$run_dir/config.yaml"
if [ -n "${DURATION:-}" ]; then
	# no sed -i: GNU and BSD sed disagree on its argument
	sed "s/^  duration: .*/  duration: $DURATION/" "$run_dir/config.yaml" > "$run_dir/config.yaml.tmp"
	mv "$run_dir/config.yaml.tmp" "$run_dir/config.yaml"
fi

export RUN_CONFIG="$run_dir/config.yaml" RUN_DIR="$run_dir" LB_POLICY="$policy"
export HOST_UID=$(id -u) HOST_GID=$(id -g)

backends=$(docker compose config --services | grep '^backend-' | sort -V)

churn_loop() {
	local period=$1 i=0
	local victims=(backend-2 backend-4 backend-1 backend-5 backend-3)
	echo "ts_unix_ms,backend,action" > "$run_dir/churn.csv"
	sleep "$period"
	while true; do
		local b=${victims[i % ${#victims[@]}]}
		echo "$(now_ms),$b,stop" >> "$run_dir/churn.csv"
		docker compose stop -t 0 "$b" > /dev/null 2>&1
		sleep "$period"
		echo "$(now_ms),$b,start" >> "$run_dir/churn.csv"
		docker compose start "$b" > /dev/null 2>&1
		sleep "$period"
		i=$((i + 1))
	done
}

docker compose down --remove-orphans > /dev/null 2>&1 || true
docker compose up -d $backends lb switch > /dev/null 2>&1
sleep 1

churn_pid=
if [ "$churn" != "0" ]; then
	churn_loop "$churn" &
	churn_pid=$!
fi

docker compose up --no-log-prefix trafficgen > "$run_dir/console.log" 2>&1 || true

if [ -n "$churn_pid" ]; then
	kill "$churn_pid" 2> /dev/null || true
	wait "$churn_pid" 2> /dev/null || true
fi
docker compose logs --no-log-prefix lb > "$run_dir/lb.log" 2>&1 || true
docker compose down > /dev/null 2>&1

# Anything written as root after the generator's chown (late LB events).
docker run --rm -v "$run_dir:/r" alpine:3.19 chown -R "$HOST_UID:$HOST_GID" /r > /dev/null
grep -E "^Outcomes|Cache hit" "$run_dir/console.log" || echo "no summary in console.log"
