# L4 Load Balancer: routing policies under skew and churn

CS G525 Advanced Computer Networks, BITS Pilani, Sem I 2026–27 · Team 9 · Track C (systems) ·
presented at the final review on 26 Nov 2026

**Read first:** the [report](report/paper.pdf) (8 pages, SIGCOMM'27 format), the
[deck](presentation/Final_L4_LoadBalancer_Team9.pdf), and the one-file
[study guide](docs/team/FINAL_STUDY.md) with its one-page [flowchart](docs/team/Project_Flowchart.pdf).

A layer‑4 load balancer written from scratch in Go, and a test bed to measure it. We compare eleven
ways of picking a backend, in three families:

| Policy | Idea |
|---|---|
| `roundrobin` | next backend in turn, ignores the client |
| `leastloaded` | backend with the fewest open connections |
| `p2c` | the less loaded of two random backends |
| `latency` | two random backends; lower latency × open connections wins (as in Finagle/Linkerd) |
| `hash` | `hash(client IP) mod N`; sticky, but almost every client moves when N changes |
| `consistent` | hash ring with 100 virtual nodes per backend; only the failed backend's clients move |
| `maglev` | Maglev lookup table (Eisenbud et al., 2016), 65,537 slots |
| `bounded` | consistent hashing with bounded loads (Mirrokni et al., 2018): sticky, but no backend above (1+ε)× the average |
| `sticky` | **ours**: bounded loads checked against a smoothed load signal, with a memory of where each client went |
| `sticky2c` | **ours**: sticky, spilling to the less loaded of two candidates |
| `stickylat` | **ours**: sticky 2‑choice with each backend's load weighted by its relative latency |
| `stickydamp` | **ours, after the freeze**: sticky with a spill budget (at most one client pushed away per backend per 100 ms) |

We run them under Zipf‑skewed traffic, backend churn and a gray failure (a backend that slows down but stays healthy), and report tail latency (p50/p95/p99), load fairness
(Jain's index), cache hit rate, failed requests per churn event and the fraction of clients remapped
per event. No off‑the‑shelf load balancer (HAProxy, Nginx, IPVS) is used anywhere.

## Main results

771 runs and 47.6 M measured requests on one laptop; the main sweep is 11 policies × 3 skews × 3 churn
levels × 5 trials (495 runs of 45 s). Every policy saw the same traffic and the same failures (paired
seeds), so differences are tested with paired Wilcoxon tests; the median 95 % confidence interval of a
p99 is ±6.4 % of its mean. α = 1.0, 5 backends, 1,200 req/s, means over trials:

| Policy | p99 | Cache hits | Jain | Moved on failure / return | p99, slow backend | Capacity (req/s) |
|---|---|---|---|---|---|---|
| Round robin | 50 ms | 38 % | 1.000 | — | 20 % of requests lost | 1,200 |
| Least‑loaded | 40 ms | 37 % | 0.997 | — | 82 ms | 1,200 |
| Mod‑N hash | 8 ms | 100 % | 0.977 | 77 % / 78 % | 22 ms | 3,600 |
| Consistent hashing | 8 ms | 100 % | 0.921 | 18 % / 20 % | 20 ms | 3,600 |
| Maglev | 8 ms | 100 % | 0.976 | 18 % / 19 % | 17 ms | 3,600 |
| Bounded loads | 31 ms | 73 % | 0.988 | 47 % / 51 % | 43 ms | 3,600 |
| Sticky (ours) | 8 ms | 100 % | 0.921 | 22 % / 0 % | 16 ms | 2,400 |
| Sticky latency‑aware (ours) | 9 ms | 100 % | 0.885 | 24 % / 8 % | **13 ms** | 1,800 |

All eleven policies, with p99 under churn and failures per crash, are on the Summary slide of the deck
and in `figures/`.

- Keeping clients on the same backend beats perfect balance: 4–7× lower p99 and about 3× the capacity
  of round robin, because backends keep per-client state warm.
- One failure in five moves ~77 % of clients under mod‑N hashing and ~18 % under consistent hashing or
  Maglev, as predicted from our own hash function; the LB notices a dead backend in ~230 ms and
  afterwards sends it nothing (2 failures in 7.8 M requests).
- A backend that slows down but stays healthy makes round robin lose 20 % of all requests; load‑aware
  policies route around it, and our latency‑aware sticky policy best of all.
- With a target‑tracking autoscaler and the same traffic, round robin settled on 6.7 backends and the
  hash policies on about 3: keeping clients warm also halves the servers needed.
- Our sticky policy moves almost no clients back when a failed backend returns (consistent hashing ~20 %),
  but every policy that moves warm clients under load breaks earlier: a moved client is a cache miss,
  which makes the next backend busier.
- No policy wins every column. Raw data for every run: release
  [`data-2026-11-25`](https://github.com/SaravanaSSS14/l4-load-balancer/releases/tag/data-2026-11-25)
  (`results_raw_final.tar.zst`, 1.3 GB); `scripts/analyze_all.sh` regenerates every table, figure and
  number in the report from it (about 4 minutes).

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

- Docker with Compose v2 (`docker compose`) on Linux (tested on kernel 7.0, Docker 29.8, Compose v5)
  or macOS with Docker Desktop (the scripts avoid GNU-only `date` and `sed`; see `scripts/portable.sh`).
  On a Mac every container shares Docker Desktop's VM, so absolute numbers differ from a Linux host.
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

For the two-minute live comparison (four policies, the same traffic, a backend killed every 5 s):

```sh
scripts/demo.sh
```

To watch it live instead:

```sh
LB_POLICY=hash docker compose up --build    # Ctrl-C to stop; docker compose down afterwards
```

## Live classroom demo

```sh
TUNNEL=1 scripts/live.sh     # public https link via a temporary Cloudflare quick tunnel (brew install cloudflared)
scripts/live.sh              # or: phones reach this machine over the local network
```

Open the printed projector link (`/screen`). People scan its QR code, type a name and send
traffic from their phones: every tap sends 100 TCP requests (`AMPLIFY`) from that person's own client
address through the switch and LB, and anyone can switch the LB's policy for everyone (5 s cooldown).
A simulated crowd of 80 clients runs underneath (`CROWD_RPS`, default 600; the presenter's buttons on
the projector page go up to 1,200). The screen shows the policy, req/s, p50/p99, cache hits, every
backend, a leaderboard of names and a feed of events. `docker compose stop backend-3` shows a failure.
Ctrl-C stops everything including the tunnel; it also stops by itself after `LIVE_MINUTES` (40).
The code is `cmd/live`; the LB's policy-switching API (`LB_CONTROL`) is only switched on here.

## Experiments

```sh
TRIALS=5 scripts/run_sweep.sh results/sweep # policies x 3 skews x 3 churn levels x trials
scripts/analyze_all.sh                      # every table and figure, and report/numbers.tex
```

Beyond the main sweep: `run_extensions.sh` (gray failure, bounded ε, regions, pool of 10, ablation),
`run_load.sh` (offered load 1,200 → 4,800 req/s), `run_night.sh` (5‑minute runs, heavy hitter, newer
policies) and `run_autoscale.sh`, which starts the pool at 2 of 10 backends and lets a target‑tracking
autoscaler (`scripts/autoscale.py`) add and remove backends during the run.

Extensions after the freeze live apart from the frozen numbers (`results/ext2_*`, `figures/ext2/`):
`scripts/analyze_ext2.sh` runs per-client fairness, a learned gray-failure detector (scikit-learn,
trained on our labelled fault injections) and the comparison for `stickydamp`, sticky with a spill budget.

The sweep uses `configs/sweep.yaml`: region delay and loss off (so the LB is the only thing that
changes), 4 × 300 req/s, 60/20/20 TCP/UDP/HTTP, 5 backends with 2 workers and a 24‑client cache.
It edits the policy, `zipf_alpha` (0.6, 1.0, 1.4), the seed and the duration per run; churn is
none, every 15 s or every 5 s. A run takes about a minute; the whole sweep about two hours, and it
can be stopped and resumed.

## Repository layout

```
cmd/
  lb/           the load balancer
  live/         classroom demo: web page to send traffic and switch the policy live
  backend/      pool backend (workers + session cache)
  switch/       region switch: delay, jitter, loss, PROXY line
  trafficgen/   load generator
internal/
  balancer/     backend pool and the eleven policies (+ tests and benchmarks)
  config/       YAML config shared by all four programs
  proxyline/    PROXY protocol v1 parsing and a listener wrapper
  zipf/         Zipf sampler that also works for alpha <= 1
configs/        demo.yaml (regions on), sweep.yaml (regions off), sweep10.yaml (10 backends)
scripts/        run_experiment.sh (one run), run_sweep.sh, the extension and load scripts, autoscale,
                analyze_all.sh (regenerates every figure and table)
analysis/       per-run analysis, sweep plots, statistics, queueing model, churn cost, gray failure,
                detection and dead-backend checks, load sweep, autoscaling, report numbers
figures/        generated tables (CSV) and figures
docs/design/    original harness design notes and diagrams (Review I)
docs/team/      team PDFs (learning guide, results log, review brief with viva questions, study pack,
                requirements check, last-minute summary) and FINAL_STUDY.md, the one-file study guide
report/         final report (SIGCOMM'27 LaTeX template; build with tectonic or latexmk)
presentation/   final deck as presented (14 slides), extended deck (27 slides), PDF and Keynote
                versions, and the policy animations (animations/, with the script that renders them)
results/        run output (not committed)
```

## Team

| Stream | Member |
|---|---|
| A: data plane (LB and policies) | B Aditya Pai |
| B: workload and stress harness | Nahush Kashyap M A |
| C: measurement, experiments and analysis | Saravanasudharsan S |
