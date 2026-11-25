#!/usr/bin/env bash
# Autoscaling experiment: the pool starts small and a target-tracking
# autoscaler (scripts/autoscale.py) adds and removes backends, out of the ten
# the stack defines, while traffic runs. Everything else is as in a normal
# run, and the run folder ends up with the same files plus autoscale.csv.
#
#   scripts/run_autoscale.sh <config.yaml> <run_dir> [start_backends] [target_utilisation]
#
# The config must list all ten backends (configs/sweep10.yaml does).
set -euo pipefail
cd "$(dirname "$0")/.."

config=$1
run_dir=$2
start=${3:-2}
target=${4:-0.6}
py=${PYTHON:-python3}

mkdir -p "$run_dir"
run_dir=$(cd "$run_dir" && pwd)
cp "$config" "$run_dir/config.yaml"

export RUN_CONFIG="$run_dir/config.yaml" RUN_DIR="$run_dir" LB_POLICY="" COMPOSE_PROFILES=ten
export HOST_UID=$(id -u) HOST_GID=$(id -g)

backends=$(docker compose config --services | grep '^backend-' | sort -V)
spare=$(echo "$backends" | tail -n +$((start + 1)))

docker compose down --remove-orphans > /dev/null 2>&1 || true
docker compose up -d $backends lb switch > /dev/null 2>&1
docker compose stop -t 0 $spare > /dev/null 2>&1
sleep 1

$py scripts/autoscale.py "$run_dir" --start "$start" --target "$target" &
scaler=$!

# --no-deps: the generator depends on backends 1-5, and a plain "up" would
# quietly start the stopped ones again
docker compose up --no-deps --no-log-prefix trafficgen > "$run_dir/console.log" 2>&1 || true

kill "$scaler" 2> /dev/null || true
wait "$scaler" 2> /dev/null || true
docker compose logs --no-log-prefix lb > "$run_dir/lb.log" 2>&1 || true
docker compose down > /dev/null 2>&1

docker run --rm -v "$run_dir:/r" alpine:3.19 chown -R "$HOST_UID:$HOST_GID" /r > /dev/null
grep -E "^Outcomes|Cache hit" "$run_dir/console.log" || echo "no summary in console.log"
