"""Autoscaling runs: how many backends does each policy need, and what does a scale-out cost?

    python analysis/autoscale.py results/ext_autoscale figures

Per run (folder <policy>_t<trial>):
  backends      time-weighted mean pool size over the last 30 s (what the autoscaler settled on)
  backend_s     backend-seconds used over the whole run (the bill)
  peak          largest pool during the run
  scale_events  containers started + stopped by the autoscaler
  settle_s      first second after which every 1 s window has p99 < 100 ms and no failures
  p99_end       p99 over the last 30 s (ms); hit_end the cache hit rate there
  failed        failed requests over the run
  moved_out     share of clients whose backend changed when a new backend joined
  new_share     the new backend's share of requests in its first 5 s, relative to a fair 1/n
"""

import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from plot_sweep import COLORS, LABELS  # noqa: E402

LABELS = dict({"maglev": "Maglev"}, **LABELS)
COLORS = dict({"maglev": "#1c5cab"}, **COLORS)
WARMUP_MS = 2000
SLO_MS = 100


def pool_timeline(run_dir, start_n, t0, t1):
    """(times, sizes) step function of the pool size the LB actually saw."""
    ev = pd.read_csv(run_dir / "lb_events.csv")
    ev = ev[(ev.ts_unix_ms >= t0 - 500) & (ev.ts_unix_ms <= t1)].sort_values("ts_unix_ms")  # not the teardown
    ts, ns = [t0], [start_n]
    for e in ev.itertuples():
        ts.append(max(e.ts_unix_ms, t0))
        ns.append(e.healthy)
    ts.append(t1)
    ns.append(ns[-1])
    return np.array(ts), np.array(ns)


def time_mean(ts, ns, a, b):
    tot = 0.0
    for i in range(len(ts) - 1):
        lo, hi = max(ts[i], a), min(ts[i + 1], b)
        if hi > lo:
            tot += ns[i] * (hi - lo)
    return tot / (b - a)


def modal_backend(g):
    return g[g.outcome == "ok"].groupby("client_ip").backend.agg(lambda s: s.value_counts().index[0])


def run_stats(run_dir):
    gen = pd.read_csv(run_dir / "gen.csv", usecols=["ts_unix_ms", "client_ip", "latency_ms", "outcome", "backend",
                                                    "cache"])
    t0, t1 = gen.ts_unix_ms.min(), gen.ts_unix_ms.max()
    start_n = int(pd.read_csv(run_dir / "autoscale.csv").backends.iloc[0])
    ts, ns = pool_timeline(run_dir, start_n, t0, t1)
    churn = pd.read_csv(run_dir / "churn.csv")

    g = gen[gen.ts_unix_ms >= t0 + WARMUP_MS].copy()
    g["sec"] = (g.ts_unix_ms - t0) // 1000
    lat = np.where(g.outcome == "ok", g.latency_ms, 2000.0)
    g["lat"] = lat
    per_s = g.groupby("sec").agg(p99=("lat", lambda x: np.percentile(x, 99)),
                                 failed=("outcome", lambda x: (x != "ok").sum()))
    bad = per_s[(per_s.p99 >= SLO_MS) | (per_s.failed > 0)].index
    settle = float(bad.max() + 1) if len(bad) else float(per_s.index.min())

    end = g[g.ts_unix_ms >= t1 - 30_000]
    ok_end = end[end.outcome == "ok"]

    # scale-out events, as the LB saw them
    ev = pd.read_csv(run_dir / "lb_events.csv")
    ups = ev[(ev.state == "up") & (ev.ts_unix_ms > t0 + WARMUP_MS) & (ev.ts_unix_ms < t1 - 5000)]
    moved, share = [], []
    for e in ups.itertuples():
        before = modal_backend(gen[(gen.ts_unix_ms >= e.ts_unix_ms - 2000) & (gen.ts_unix_ms < e.ts_unix_ms)])
        after = modal_backend(gen[(gen.ts_unix_ms >= e.ts_unix_ms + 200) & (gen.ts_unix_ms < e.ts_unix_ms + 2200)])
        both = before.index.intersection(after.index)
        if len(both):
            moved.append(float((before[both] != after[both]).mean()))
        w = gen[(gen.ts_unix_ms >= e.ts_unix_ms) & (gen.ts_unix_ms < e.ts_unix_ms + 5000) & (gen.outcome == "ok")]
        if len(w):
            share.append(float((w.backend == e.backend).mean() * e.healthy))

    return {
        "run": run_dir.name, "policy": run_dir.name.rsplit("_t", 1)[0],
        "backends": time_mean(ts, ns, t1 - 30_000, t1),
        "backend_s": time_mean(ts, ns, t0, t1) * (t1 - t0) / 1000,
        "peak": int(ns.max()),
        "scale_events": len(churn),
        "settle_s": settle,
        "p99_end": float(np.percentile(np.where(end.outcome == "ok", end.latency_ms, 2000.0), 99)),
        "hit_end": float((ok_end.cache == "hit").mean()),
        "failed": int((gen.outcome != "ok").sum()),
        "moved_out": float(np.mean(moved)) if moved else np.nan,
        "new_share": float(np.mean(share)) if share else np.nan,
    }, (ts, ns), per_s


def main():
    root, out = Path(sys.argv[1]), Path(sys.argv[2])
    out.mkdir(parents=True, exist_ok=True)
    rows, lines = [], {}
    for d in sorted(root.glob("*_t*")):
        if not (d / "autoscale.csv").exists() or not (d / "gen.csv").exists():
            continue
        r, pool, per_s = run_stats(d)
        rows.append(r)
        if d.name.endswith("_t1"):
            lines[r["policy"]] = (pool, per_s)
    if not rows:
        print("no autoscale runs")
        return
    df = pd.DataFrame(rows)
    df.to_csv(out / "autoscale_runs.csv", index=False)
    cols = ["backends", "backend_s", "peak", "scale_events", "settle_s", "p99_end", "hit_end", "failed", "moved_out",
            "new_share"]
    summ = df.groupby("policy")[cols].agg(["mean", "std"])
    summ.columns = [f"{a}_{b}" for a, b in summ.columns]
    summ["trials"] = df.groupby("policy").size()
    summ = summ.sort_values("backends_mean")
    summ.to_csv(out / "autoscale_summary.csv")
    show = summ[[c + "_mean" for c in cols] + ["trials"]]
    show.columns = cols + ["trials"]
    print(show.to_string(float_format=lambda x: f"{x:.2f}"))

    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    fig, (ax1, ax2) = plt.subplots(2, 1, figsize=(7, 4.6), sharex=True)
    for p in summ.index:
        if p not in lines:
            continue
        (ts, ns), per_s = lines[p]
        x = (ts - ts[0]) / 1000
        ax1.step(x, ns, where="post", color=COLORS.get(p, "#555"), lw=1.8, label=LABELS.get(p, p))
        ax2.plot(per_s.index, per_s.p99, color=COLORS.get(p, "#555"), lw=1.4)
    ax1.set_ylabel("backends up")
    ax1.legend(fontsize=7, ncol=4, frameon=False, loc="lower right")
    ax2.axhline(SLO_MS, color="#888", ls="--", lw=1)
    ax2.set_yscale("log")
    ax2.set_ylabel("p99 per second (ms)")
    ax2.set_xlabel("time (s)")
    for ax in (ax1, ax2):
        ax.spines[["top", "right"]].set_visible(False)
        ax.grid(axis="y", color="#e4e3df", lw=0.6)
    fig.tight_layout()
    fig.savefig(out / "autoscale.png", dpi=200)
    fig.savefig(out / "autoscale.pdf")


if __name__ == "__main__":
    main()
