"""Does a textbook queueing model explain the waits we measured?

    python analysis/queue_model.py results/sweep figures

Each backend has 2 workers, so we treat it as a G/G/2 queue and use the
Allen-Cunneen approximation for the mean wait:

    Wq  ~=  Wq(M/M/2)  x  (Ca^2 + Cs^2) / 2

Wq(M/M/2) comes from Erlang C with the backend's measured arrival rate and
mean service time; Cs^2 is the squared coefficient of variation of the
measured service times; Ca^2 describes the arrival stream. Hash policies
thin each client's Poisson stream at random, so arrivals stay Poisson
(Ca^2 = 1). Round robin sends every 5th request to the same backend, so its
arrivals are Erlang-5 (Ca^2 = 1/5): much more regular, and the model says
that alone should shorten queues. Least-loaded isn't a renewal process at
all; we use Ca^2 = 1 and expect the model to overestimate its waits — the
gap is what dispatching on live load buys.

Inputs are only the run's own logs: the backend CSVs (service_us, queue_us)
and gen.csv for the time window. Output: a predicted-vs-measured scatter,
a per-policy table, and queue_model.csv.
"""

import math
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from plot_sweep import COLORS, LABELS, MARKERS, POLICIES, plain_log_ticks, save, style  # noqa: E402

import matplotlib.pyplot as plt  # noqa: E402

WORKERS = 2
WARMUP_MS = 2000
CA2 = {"roundrobin": 1 / 5}  # everything else: Poisson thinning, 1.0


def erlang_c(c, a):
    """Probability an arrival has to wait in M/M/c with offered load a = lambda/mu."""
    rho = a / c
    if rho >= 1:
        return 1.0
    top = a ** c / math.factorial(c) / (1 - rho)
    return top / (sum(a ** k / math.factorial(k) for k in range(c)) + top)


def predict_wq(lam, es, es2, ca2, c=WORKERS):
    """Allen-Cunneen mean wait (same units as es) for arrival rate lam per unit time."""
    a = lam * es
    if a / c >= 1:
        return float("inf")
    wq_mmc = erlang_c(c, a) * es / (c - a)
    cs2 = es2 / es ** 2 - 1
    return wq_mmc * (ca2 + cs2) / 2


def run_rows(run_dir, policy):
    run_dir = Path(run_dir)
    gen = pd.read_csv(run_dir / "gen.csv", usecols=["ts_unix_ms"])
    t0, t1 = gen.ts_unix_ms.min() + WARMUP_MS, gen.ts_unix_ms.max()
    secs = (t1 - t0) / 1000
    rows = []
    for f in sorted(run_dir.glob("backend-*.csv")):
        b = pd.read_csv(f)
        b = b[(b.ts_unix_ms >= t0) & (b.ts_unix_ms <= t1)]
        if len(b) < 50:
            continue
        s = b.service_us.to_numpy() / 1000.0  # ms
        lam = len(b) / (secs * 1000.0)        # per ms
        pred = predict_wq(lam, s.mean(), (s ** 2).mean(), CA2.get(policy, 1.0))
        rows.append({
            "run": run_dir.name, "policy": policy, "backend": f.stem,
            "lambda_per_s": lam * 1000, "rho": lam * s.mean() / WORKERS,
            "es_ms": s.mean(), "cs2": (s ** 2).mean() / s.mean() ** 2 - 1,
            "hit_rate": (b.cache == "hit").mean(),
            "wq_pred_ms": pred, "wq_meas_ms": b.queue_us.mean() / 1000.0,
        })
    return rows


def main():
    sweep_dir, out_dir = Path(sys.argv[1]), Path(sys.argv[2])
    out_dir.mkdir(parents=True, exist_ok=True)
    rows = []
    for d in sorted(sweep_dir.glob("a*_c0_*")):
        policy = d.name.split("_")[2]
        rows += run_rows(d, policy)
    df = pd.DataFrame(rows)
    df.to_csv(out_dir / "queue_model.csv", index=False)

    ok = df[np.isfinite(df.wq_pred_ms) & (df.wq_meas_ms > 0.01)]
    print(f"{len(df)} backend-runs, {len(ok)} with a finite prediction\n")
    print(f"{'policy':<14}{'rho':>6}{'Wq meas':>10}{'Wq pred':>10}{'pred/meas':>11}")
    summary = []
    for p in POLICIES:
        s = ok[ok.policy == p]
        if s.empty:
            continue
        # load-weighted means over backends and runs
        w = s.lambda_per_s
        meas = np.average(s.wq_meas_ms, weights=w)
        pred = np.average(s.wq_pred_ms, weights=w)
        ratio = np.median(s.wq_pred_ms / s.wq_meas_ms)
        summary.append((p, np.average(s.rho, weights=w), meas, pred, ratio))
        print(f"{p:<14}{summary[-1][1]:>6.2f}{meas:>10.2f}{pred:>10.2f}{ratio:>11.2f}")
    pd.DataFrame(summary, columns=["policy", "rho", "wq_meas_ms", "wq_pred_ms", "median_pred_over_meas"]) \
        .to_csv(out_dir / "queue_model_summary.csv", index=False)

    lo, hi = ok.wq_meas_ms.min(), max(ok.wq_meas_ms.max(), ok.wq_pred_ms.max())
    r = np.corrcoef(np.log(ok.wq_meas_ms), np.log(ok.wq_pred_ms))[0, 1]
    print(f"\ncorrelation of log(pred) and log(meas): {r:.3f}")

    for slides in (False, True):
        style(slides)
        fig, ax = plt.subplots(figsize=(8, 4.6) if slides else (3.35, 2.6))
        ax.plot([lo, hi], [lo, hi], color="#52514e", lw=0.8, ls="--")
        ax.text(hi, hi, " model = measured", color="#52514e", va="center", ha="left",
                fontsize=plt.rcParams["font.size"] - 1.5)
        for p in POLICIES:
            s = ok[ok.policy == p]
            if s.empty:
                continue
            ax.scatter(s.wq_meas_ms, s.wq_pred_ms, s=28 if slides else 10, marker=MARKERS[p], color=COLORS[p],
                       edgecolors="white", linewidths=0.4, label=LABELS[p])
        ax.set_xscale("log")
        ax.set_yscale("log")
        plain_log_ticks(ax.xaxis)
        plain_log_ticks(ax.yaxis)
        ax.set_xlabel("measured mean queue wait per backend (ms)")
        ax.set_ylabel("model prediction (ms)")
        ax.legend(loc="upper left", fontsize=plt.rcParams["font.size"] - 1.5)
        target = out_dir / "slides" if slides else out_dir
        target.mkdir(parents=True, exist_ok=True)
        save(fig, target, "queue_model")


if __name__ == "__main__":
    main()
