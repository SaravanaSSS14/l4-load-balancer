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

## Until the final review (26 Nov, 15:00)

The experiments behind the slides were produced with the code as it is now, so:

1. **Don't push to `main`.** Work on a branch (`yourname/topic`), push it, open a pull request and say so in the group. Saravana reviews and merges at the checkpoints on 26 Nov: 09:00 and 11:00 (run‑through); nothing is merged after 12:00.
2. **Code freeze** on anything that changes measurements: `cmd/`, `internal/`, `configs/`, `scripts/run_*.sh`, `docker-compose.yml`. Found a bug? Report it in the group rather than fixing it, so we can decide whether it affects any result. A bug that *does* invalidate a result: tell Saravana straight away.
3. **Free to change:** typos in the report text and docs (via a branch, as above). Numbers in the report come from `report/numbers.tex`, which is generated: don't edit it.
4. **Slides:** until "deck frozen" is announced (~04:00 on 26 Nov) the deck is regenerated from the data, so don't edit `presentation/*.pptx`. Send changes as "slide N: …" in the group. After the freeze the `.pptx` is the source of truth: say "editing the deck" in the group first, one person at a time, then push.
5. **Never edit generated files by hand:** `figures/`, `docs/team/*.pdf`, `presentation/`.
6. Before pushing: `git pull --rebase origin main`, then `go vet ./... && go test ./...` (CI also checks every pull request).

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
