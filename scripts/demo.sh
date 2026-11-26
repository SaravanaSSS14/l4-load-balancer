#!/usr/bin/env bash
# Live demo, about two minutes: the same skewed traffic through four policies while a backend is killed
# every 5 s. Each run narrates the failures as they happen (the test kills a backend, the LB notices on
# its own), and the end prints the four side by side.
#
#   scripts/demo.sh                        # round robin, mod-N hash, consistent hashing, sticky (ours)
#   POLICIES="hash consistent sticky" DURATION=20s scripts/demo.sh
#
# Needs the images built (docker compose build) and, for the analysis, the project's Python (../.venv).
set -uo pipefail
cd "$(dirname "$0")/.."

policies=${POLICIES:-"roundrobin hash consistent sticky"}
duration=${DURATION:-20s}
churn=${CHURN:-5}
py=${PYTHON:-}
[ -z "$py" ] && { [ -x ../.venv/bin/python ] && py=../.venv/bin/python || py=python3; }
out=results/demo

declare -A NAME=([roundrobin]="Round robin" [hash]="Mod-N hash" [leastloaded]="Least-loaded" [p2c]="P2C"
	[consistent]="Consistent hashing" [maglev]="Maglev" [bounded]="Bounded CH" [sticky]="Sticky (ours)"
	[sticky2c]="Sticky 2-choice (ours)" [stickylat]="Sticky latency-aware (ours)" [latency]="Latency P2C")
B=$'\e[1m' D=$'\e[2m' R=$'\e[31m' G=$'\e[32m' Y=$'\e[33m' C=$'\e[36m' N=$'\e[0m'

watcher=
cleanup() {
	[ -n "$watcher" ] && { pkill -P "$watcher" 2> /dev/null; kill "$watcher" 2> /dev/null; }
	docker compose down > /dev/null 2>&1
}
trap 'cleanup; echo; exit 130' INT TERM

# print churn commands and the LB's own pool changes as they happen
narrate() {
	local dir=$1 t0=$2
	declare -A stopped
	tail -q -n +1 -F "$dir/churn.csv" "$dir/lb_events.csv" 2> /dev/null | while IFS=, read -r ts b a h; do
		[[ $ts =~ ^[0-9]+$ ]] || continue
		local t
		t=$(awk -v d=$((ts - t0)) 'BEGIN { printf "%5.1f", d / 1000 }')
		if [ -z "$h" ]; then
			if [ "$a" = stop ]; then
				stopped[$b]=$ts
				echo "   ${D}${t} s${N}  test kills ${R}$b${N} (docker stop; nobody tells the LB)"
			else
				echo "   ${D}${t} s${N}  test restarts ${G}$b${N}"
			fi
		elif [ "$a" = down ]; then
			local lag=""
			[ -n "${stopped[$b]:-}" ] && lag=" — $((ts - stopped[$b])) ms after the kill"
			echo "   ${D}${t} s${N}  ${B}LB notices${N}: $b is ${R}down${N} ($h healthy)$lag"
		else
			echo "   ${D}${t} s${N}  ${B}LB notices${N}: $b is ${G}back${N} ($h healthy)"
		fi
	done
}

n=$(wc -w <<< "$policies")
echo
echo "${B}L4 load balancer — live comparison${N}"
echo "${D}$n policies × $duration, 1,200 req/s from 80 clients, a backend killed every ${churn} s${N}"
echo

i=0
for p in $policies; do
	i=$((i + 1))
	dir=$out/$p
	rm -rf "$dir"
	mkdir -p "$dir"
	echo "${C}${B}[$i/$n] ${NAME[$p]:-$p}${N}"
	t0=$(date +%s%3N)
	narrate "$dir" "$t0" &
	watcher=$!
	DURATION=$duration scripts/run_experiment.sh configs/sweep.yaml "$dir" "$churn" "$p" > "$dir/demo.log" 2>&1
	sleep 0.5                                   # let the last pool change print
	pkill -P "$watcher" 2> /dev/null            # the tail and the loop reading it
	kill "$watcher" 2> /dev/null
	wait "$watcher" 2> /dev/null
	watcher=
	$py analysis/analyze_run.py "$dir" >> "$dir/demo.log" 2>&1
	$py - "$dir/summary.json" "$p" << 'EOF'
import json, sys
s = json.load(open(sys.argv[1]))
blind = sys.argv[2] in ("roundrobin", "leastloaded", "p2c", "latency")
line = f"   → p99 {s['p99_ms']:.0f} ms · cache hits {s['hit_rate']:.0%}"
if not blind and s.get("remap_on_down") is not None:
    line += (f" · moved on failure {s['remap_on_down']:.0%} (needless {s['needless_remap_on_down']:.0%})"
             f" · moved back on return {s['remap_on_up']:.0%}" if s.get("remap_on_up") is not None else "")
print(line)
EOF
	echo
done

echo "${B}Side by side${N}  ${D}(same traffic, same kills)${N}"
$py - "$out" $policies << 'EOF'
import json, sys
from pathlib import Path
names = {"roundrobin": "Round robin", "hash": "Mod-N hash", "leastloaded": "Least-loaded", "p2c": "P2C",
         "consistent": "Consistent hashing", "maglev": "Maglev", "bounded": "Bounded CH", "sticky": "Sticky (ours)",
         "sticky2c": "Sticky 2-choice (ours)", "stickylat": "Sticky latency-aware (ours)", "latency": "Latency P2C"}
blind = {"roundrobin", "leastloaded", "p2c", "latency"}
pct = lambda v: "—" if v is None else f"{v:.0%}"
print(f"   {'policy':<24}{'p99':>8}{'cache hits':>12}{'moved on failure':>18}{'needless':>10}{'moved back':>12}")
for p in sys.argv[2:]:
    f = Path(sys.argv[1]) / p / "summary.json"
    if not f.exists():
        continue
    s = json.loads(f.read_text())
    a = p in blind
    print(f"   {names.get(p, p):<24}{s['p99_ms']:>6.0f} ms{s['hit_rate']:>12.0%}"
          f"{'no affinity' if a else pct(s.get('remap_on_down')):>18}{'' if a else pct(s.get('needless_remap_on_down')):>10}"
          f"{'' if a else pct(s.get('remap_on_up')):>12}")
print()
print("   Round robin: perfectly even but cold caches → highest tail latency.")
print("   Mod-N hash: warm, but one failure reshuffles most clients (theory (N-1)/N = 80 %).")
print("   Consistent hashing: only the failed backend's clients move (theory 1/N = 20 %), none needlessly.")
print("   Sticky (ours): moves like consistent hashing on failure, but almost no one moves back on return.")
EOF
echo
cleanup
