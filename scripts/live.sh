#!/usr/bin/env bash
# Classroom demo: starts the backends, switch and LB plus the live page
# (cmd/live), and prints the link for the projector. People scan the QR code
# on the projector page, type a name and send traffic from their phones.
#
#   scripts/live.sh              # phones reach this machine over the local network
#   TUNNEL=1 scripts/live.sh     # ... or through a temporary Cloudflare quick tunnel
#
# Ctrl-C stops everything, the tunnel included. LIVE_MINUTES (default 40) is
# a hard stop in case it is left running. Other knobs: AMPLIFY (requests per
# tap, default 100), CROWD_RPS (simulated background, default 600), MAX_RPS
# (the presenter's max drive button, default 3600), BACKEND_LOG (summary: each
# backend logs one line a second with who it served; each: also every request
# from a named person; watch with docker compose logs -f backend-1).
set -euo pipefail
cd "$(dirname "$0")/.."

minutes=${LIVE_MINUTES:-40}
export RUN_CONFIG=$PWD/configs/live.yaml RUN_DIR=$PWD/results/live
export COMPOSE_PROFILES=live LB_CONTROL=:9100
export LIVE_ADMIN=${LIVE_ADMIN:-$(od -An -N4 -tx1 /dev/urandom | tr -d ' \n')}
export AMPLIFY=${AMPLIFY:-100} CROWD_RPS=${CROWD_RPS:-600} MAX_RPS=${MAX_RPS:-3600}
export BACKEND_LOG=${BACKEND_LOG:-summary}
export LB_REMOVED=backend-6,backend-7,backend-8,backend-9,backend-10 # spares: added from the projector page

tunnel_pid=
cleanup() {
	trap - EXIT INT TERM
	echo
	echo "stopping..."
	[ -n "$tunnel_pid" ] && kill "$tunnel_pid" 2> /dev/null || true
	docker compose down -t 1 --remove-orphans > /dev/null 2>&1 || true
	echo "stopped: containers down${tunnel_pid:+, tunnel closed}"
}
trap cleanup EXIT
trap 'exit 130' INT TERM

rm -rf "$RUN_DIR"
mkdir -p "$RUN_DIR"

echo "building..."
docker compose build -q > "$RUN_DIR/build.log" 2>&1 || { cat "$RUN_DIR/build.log"; exit 1; }
docker compose down --remove-orphans > /dev/null 2>&1 || true
docker compose up -d backend-1 backend-2 backend-3 backend-4 backend-5 backend-6 backend-7 backend-8 backend-9 backend-10 lb switch > /dev/null 2>&1

if [ "${TUNNEL:-0}" = 1 ]; then
	command -v cloudflared > /dev/null || { echo "cloudflared is not installed (brew install cloudflared)"; exit 1; }
	export LIVE_BIND=127.0.0.1 # the tunnel is the only way in from outside
	cloudflared tunnel --no-autoupdate --url http://localhost:8000 > "$RUN_DIR/tunnel.log" 2>&1 &
	tunnel_pid=$!
	echo "opening the tunnel..."
	url=
	for _ in $(seq 1 60); do
		url=$(grep -o 'https://[-a-z0-9]*\.trycloudflare\.com' "$RUN_DIR/tunnel.log" | head -1 || true)
		[ -n "$url" ] && break
		sleep 0.5
	done
	[ -n "$url" ] || { echo "no tunnel URL after 30 s; see $RUN_DIR/tunnel.log"; exit 1; }
else
	ip=$(ipconfig getifaddr en0 2> /dev/null || ipconfig getifaddr en1 2> /dev/null ||
		hostname -I 2> /dev/null | awk '{print $1}' || true)
	[ -n "$ip" ] || { echo "can't find this machine's network address; set PUBLIC_URL"; exit 1; }
	url=http://$ip:8000
fi
export PUBLIC_URL=${PUBLIC_URL:-$url}

docker compose up -d live > /dev/null 2>&1
for _ in $(seq 1 40); do
	curl -sf http://localhost:8000/healthz > /dev/null && break
	sleep 0.5
done
curl -sf http://localhost:8000/healthz > /dev/null || { docker compose logs live; exit 1; }

# A new quick tunnel takes a few seconds to work. Wait for cloudflared to
# connect, then check the public URL through 1.1.1.1: asking this Mac's
# resolver too early makes it cache "no such name" for minutes.
if [ -n "$tunnel_pid" ]; then
	echo "waiting for the tunnel to connect..."
	for _ in $(seq 1 60); do
		grep -q "Registered tunnel connection" "$RUN_DIR/tunnel.log" && break
		sleep 1
	done
	host=${PUBLIC_URL#https://}
	ok=
	for _ in $(seq 1 30); do
		addr=$(dig +short @1.1.1.1 "$host" 2> /dev/null | grep -E '^[0-9.]+$' | head -1 || true)
		if [ -n "$addr" ] && curl -sf --resolve "$host:443:$addr" "$PUBLIC_URL/healthz" > /dev/null; then
			ok=1
			break
		fi
		sleep 2
	done
	[ -n "$ok" ] || echo "warning: $PUBLIC_URL did not answer yet; try it on your phone (see $RUN_DIR/tunnel.log)"
fi

# keep the Mac awake while the demo runs
command -v caffeinate > /dev/null && { caffeinate -dims -w $$ & }

cat << EOF

  live demo is up (stops by itself in $minutes min; Ctrl-C to stop now)

  projector:  http://localhost:8000/screen?admin=$LIVE_ADMIN
  students:   $PUBLIC_URL        (the QR code on the projector page)

  show a failure:   docker compose stop backend-3    (and: docker compose start backend-3)
                    or remove / add backends with the buttons on the projector page
  LB log:           docker compose logs -f lb
  backend logs:     docker compose logs -f backend-1 backend-2 backend-3 backend-4 backend-5
                    (one line a second each; BACKEND_LOG=each for every request)

EOF
sleep $((minutes * 60)) &
wait $!
echo "time limit reached"
