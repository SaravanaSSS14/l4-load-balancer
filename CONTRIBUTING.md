# Working on this repo

## Setup (once)

```sh
git clone https://github.com/SaravanaSSS14/l4-load-balancer.git
cd l4-load-balancer
docker compose build                       # needs Docker + Compose v2
python3 -m venv .venv && .venv/bin/pip install -r analysis/requirements.txt
go test ./...                              # optional, needs Go 1.22+
```

Check everything works with one short run (about 40 s):

```sh
scripts/run_experiment.sh configs/demo.yaml results/check
.venv/bin/python analysis/analyze_run.py results/check
```

## How we work

- `main` always builds and passes `go vet ./... && go test ./...`.
- One branch per change (`yourname/short-topic`), push it, open a pull request, merge when it's green and someone has looked at it.
- Keep commits small and say *why* in the message.
- Results are never committed (`results/` is ignored). If a number goes into the slides or the report, write down the run folder and the command that produced it.
- Only one experiment can run at a time on a machine: all runs share the same Docker networks and addresses.

## Where things are

| You want to change | Look in |
|---|---|
| a routing policy, or add one | `internal/balancer/policies.go` (+ a test in `policies_test.go`), register the name in `New` |
| how the LB forwards or health-checks | `cmd/lb/main.go` |
| backend behaviour (workers, cache, service time) | `cmd/backend/main.go`, `backend:` section of the config |
| traffic (rate, skew, mix, duration) | `traffic:` section of `configs/*.yaml` |
| churn schedule | `churn_loop` in `scripts/run_experiment.sh` |
| what gets measured | `analysis/analyze_run.py` |
| tables and figures | `analysis/plot_sweep.py` |

## Open work

- Long-lived client connections, so churn produces real connection resets (today in-flight requests on a killed backend time out instead).
- Pool size as a sweep dimension (5 vs 10 backends).
- Longer runs / more trials for tighter confidence intervals.
- The LB could actively close connections to a backend its health check marks down.
- Maglev-style lookup table as another consistent-hashing variant.
