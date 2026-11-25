# L4 Load Balancer: routing policies under skew and churn

CS G525 Advanced Computer Networks, BITS Pilani, Sem I 2026–27 · Team 9 · Track C (systems)

A layer‑4 load balancer written from scratch in Go, and a test bed to measure it. We compare six
ways of picking a backend:

| Policy | Idea |
|---|---|
| `roundrobin` | next backend in turn, ignores the client |
| `hash` | `hash(client IP) mod N`; sticky, but almost every client moves when N changes |
| `leastloaded` | backend with the fewest open connections |
| `consistent` | hash ring with 100 virtual nodes per backend; only the failed backend's clients move |
| `bounded` | consistent hashing with bounded loads (Mirrokni et al., 2018): sticky, but no backend above (1+ε)× the average |
| `sticky` | **ours**: bounded loads checked against a smoothed load signal, with a memory of where each client went |

under Zipf‑skewed traffic, backend churn and a gray failure (a backend that slows down but stays healthy), and report tail latency (p50/p95/p99), load fairness
(Jain's index), cache hit rate, failed requests per churn event and the fraction of clients remapped
per event. No off‑the‑shelf load balancer (HAProxy, Nginx, IPVS) is used anywhere.

## How it fits together

```
 trafficgen ──client-net──▶ switch ──server-net──▶ lb ──backend-net──▶ backend-1 … backend-5
 80 client IPs              region delay/loss       policy +            workers + per-client
 Poisson, Zipf keys         adds PROXY v1 line      health checks       session cache (LRU)
```

- **trafficgen** sends TCP, UDP and HTTP requests from 80 client addresses in 4 "regions", Poisson
  arrivals, Zipf‑distributed keys. Latency is measured from the scheduled send time.
- **switch** adds each region's one‑way delay, jitter and loss, and prepends a PROXY protocol v1 line
  so the client's real address survives the hop.
- **lb** reads the PROXY line, asks the policy for a backend, forwards the connection (or datagram)
  and health‑checks backends every 200 ms. Pool changes go to `lb_events.csv`.
- **backend** has a fixed number of workers (so queues form) and an LRU of recently seen clients.
  A cached client costs ~1 ms, an uncached one ~8 ms (exponential). This is what makes the choice
  between *balance* and *affinity* show up in latency.

The three Docker networks are `internal`, so a request has no way round the switch or the LB.

## Requirements

- Docker with Compose v2 (`docker compose`), Linux host (tested on kernel 7.0, Docker 29.8, Compose v5)
- Go 1.22 or newer, only for running the unit tests outside Docker
- Python 3.10+ with `pip install -r analysis/requirements.txt` for the analysis and plots

## Quick start

```sh
make test                                   # go vet + unit tests
docker compose build
scripts/run_experiment.sh configs/demo.yaml results/demo           # 30 s, regions on
python3 analysis/analyze_run.py results/demo
```

`run_experiment.sh <config> <run_dir> [churn_period_s] [policy]` runs one experiment. With a churn
period P it stops a backend every 2P seconds and starts it again P seconds later; the LB is not
told and has to notice through its health checks. Everything the run produced ends up in
`<run_dir>`: the config, `gen.csv` (one row per request), `backend-N.csv`, `lb_events.csv`,
`churn.csv`, the console output and the LB log.

To watch it live instead:

```sh
LB_POLICY=hash docker compose up --build    # Ctrl-C to stop; docker compose down afterwards
```

## Experiments

```sh
scripts/run_sweep.sh results/sweep          # 5 policies x 3 skews x 3 churn levels x 3 trials
python3 analysis/plot_sweep.py results/sweep figures
```

The sweep uses `configs/sweep.yaml`: region delay and loss off (so the LB is the only thing that
changes), 4 × 300 req/s, 60/20/20 TCP/UDP/HTTP, 5 backends with 2 workers and a 24‑client cache.
It edits the policy, `zipf_alpha` (0.6, 1.0, 1.4), the seed and the duration per run; churn is
none, every 15 s or every 5 s. A run takes about a minute; the whole sweep about two hours, and it
can be stopped and resumed.

## Repository layout

```
cmd/
  lb/           the load balancer
  backend/      pool backend (workers + session cache)
  switch/       region switch: delay, jitter, loss, PROXY line
  trafficgen/   load generator
internal/
  balancer/     backend pool and the five policies (+ tests)
  config/       YAML config shared by all four programs
  proxyline/    PROXY protocol v1 parsing and a listener wrapper
  zipf/         Zipf sampler that also works for alpha <= 1
configs/        demo.yaml (regions on) and sweep.yaml (regions off)
scripts/        run_experiment.sh, run_sweep.sh
analysis/       analyze_run.py (per run), plot_sweep.py (tables and figures)
docs/           original harness design notes and diagrams
docs/team/      team PDFs: learning guide, results log, presenter guide, test plan, checkpoint, bug log
report/         final report (SIGCOMM'27 LaTeX template; build with tectonic or latexmk)
presentation/   final review deck
results/        run output (not committed)
```

## Team

| Stream | Member |
|---|---|
| A: data plane (LB and policies) | B Aditya Pai |
| B: workload and stress harness | Nahush Kashyap M A |
| C: measurement, experiments and analysis | Saravanasudharsan S |
