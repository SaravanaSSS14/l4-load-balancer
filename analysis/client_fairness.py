"""Fair to backends, but fair to clients? Per-client tail latency for each policy.

    python analysis/client_fairness.py results/sweep figures [alpha] [churn]

Jain's index in the sweep is computed over backends: how evenly the work is
spread. A client does not see that; it sees its own latency. With hashing a
client is pinned to one backend, so a client that lands on a busy backend
may be slow every time, while round robin spreads everyone's bad luck
evenly. For every run at the given skew and churn (default alpha 1.0, no
churn) we take each client's p99 (failures count as 2 s) and report, per
policy: the median client's p99, the worst client's p99, their ratio, and
Jain's index over the clients' mean latencies.
"""

import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from plot_sweep import COLORS, LABELS  # noqa: E402

WARMUP_MS = 2000


def jain(x):
    x = np.asarray(x, float)
    return float(x.sum() ** 2 / (len(x) * (x ** 2).sum())) if len(x) else np.nan


def run_clients(run_dir):
    g = pd.read_csv(run_dir / "gen.csv", usecols=["ts_unix_ms", "client_ip", "latency_ms", "outcome"])
    g = g[g.ts_unix_ms >= g.ts_unix_ms.min() + WARMUP_MS]
    g["lat"] = np.where(g.outcome == "ok", g.latency_ms, 2000.0)
    per = g.groupby("client_ip").lat.agg(p99=lambda x: np.percentile(x, 99), mean="mean", n="size")
    return per


def main():
    sweep, out = Path(sys.argv[1]), Path(sys.argv[2])
    alpha = float(sys.argv[3]) if len(sys.argv) > 3 else 1.0
    churn = int(sys.argv[4]) if len(sys.argv) > 4 else 0
    rows, clients = [], []
    for d in sorted(sweep.glob(f"a{alpha:.1f}_c{churn}_*_t*")):
        if not (d / "gen.csv").exists():
            continue
        policy = d.name.split("_")[2]
        per = run_clients(d)
        rows.append({"run": d.name, "policy": policy, "clients": len(per),
                     "median_client_p99": float(per.p99.median()), "worst_client_p99": float(per.p99.max()),
                     "worst_over_median": float(per.p99.max() / per.p99.median()),
                     "jain_clients": jain(per["mean"])})
        per = per.assign(policy=policy, run=d.name)
        clients.append(per.reset_index())
    if not rows:
        print("no runs")
        return
    df = pd.DataFrame(rows)
    out.mkdir(parents=True, exist_ok=True)
    df.to_csv(out / "client_fairness_runs.csv", index=False)
    summ = df.groupby("policy")[["median_client_p99", "worst_client_p99", "worst_over_median", "jain_clients"]].mean()
    summ["runs"] = df.groupby("policy").size()
    summ = summ.sort_values("worst_client_p99")
    summ.to_csv(out / "client_fairness.csv")
    print(f"alpha {alpha:g}, churn {churn}: per-client p99 (failures = 2 s), mean over runs")
    print(summ.to_string(float_format=lambda x: f"{x:.3f}"))

    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    allc = pd.concat(clients)
    fig, ax = plt.subplots(figsize=(7, 3.6))
    for p in summ.index:
        x = np.sort(allc[allc.policy == p].p99.to_numpy())
        ax.plot(x, np.arange(1, len(x) + 1) / len(x), color=COLORS.get(p, "#555"), lw=1.6, label=LABELS.get(p, p))
    ax.set_xscale("log")
    ax.set_xlabel("a client's own p99 latency (ms, log)")
    ax.set_ylabel("share of clients")
    ax.spines[["top", "right"]].set_visible(False)
    ax.grid(axis="y", color="#e4e3df", lw=0.6)
    ax.legend(fontsize=7, ncol=2, frameon=False)
    fig.tight_layout()
    fig.savefig(out / "client_fairness.png", dpi=200)
    fig.savefig(out / "client_fairness.pdf")


if __name__ == "__main__":
    main()
