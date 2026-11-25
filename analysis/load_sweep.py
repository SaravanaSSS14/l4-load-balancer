"""Latency and capacity against offered load (scripts/run_load.sh).

    python analysis/load_sweep.py results/ext_load figures

For every run: offered load, goodput (successful requests per second),
p50/p99 with failed requests counted at the 2 s timeout (so a saturated
policy can't look fast by dropping its slow requests), cache hit rate, and
the LB container's median CPU. Capacity = highest offered load at which p99
stays under 100 ms and under 1 % of requests fail.
"""

import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from plot_sweep import COLORS, LABELS, MARKERS, POLICIES, save, style  # noqa: E402

import matplotlib.pyplot as plt  # noqa: E402

TIMEOUT_MS = 2000
WARMUP_MS = 2000
P99_SLO = 100
FAIL_SLO = 0.01
ORDER = ["roundrobin", "hash", "leastloaded", "p2c", "consistent", "bounded", "sticky"]
LABELS = dict(LABELS, p2c="P2C")
COLORS = dict(COLORS, p2c="#6250d6")
MARKERS = dict(MARKERS, p2c="X")


def one(d):
    gen = pd.read_csv(d / "gen.csv", usecols=["ts_unix_ms", "latency_ms", "outcome", "cache"])
    t0 = gen.ts_unix_ms.min()
    g = gen[gen.ts_unix_ms >= t0 + WARMUP_MS]
    secs = (g.ts_unix_ms.max() - g.ts_unix_ms.min()) / 1000
    lat = np.where(g.outcome == "ok", g.latency_ms, TIMEOUT_MS)
    ok = g.outcome == "ok"
    row = {"offered": len(g) / secs, "goodput": ok.sum() / secs, "fail_rate": 1 - ok.mean(),
           "p50_ms": np.percentile(lat, 50), "p99_ms": np.percentile(lat, 99),
           "hit_rate": (g[ok].cache == "hit").mean()}
    cpu = d / "cpu.csv"
    if cpu.exists():
        c = pd.read_csv(cpu)
        lb = c[c.container.str.contains("lb-1")].cpu_percent
        busy = lb[lb > 5]  # ignore samples from before/after traffic
        row["lb_cpu_pct"] = busy.median() if len(busy) else np.nan
    return row


def main():
    load_dir, out = Path(sys.argv[1]), Path(sys.argv[2])
    out.mkdir(parents=True, exist_ok=True)
    rows = []
    for d in sorted(load_dir.glob("r*_*_t*")):
        if not (d / "summary.json").exists():
            continue
        rate, rest = d.name[1:].split("_", 1)
        policy, trial = rest.rsplit("_t", 1)
        r = one(d)
        r.update(rate_per_region=int(rate), policy=policy, trial=int(trial))
        rows.append(r)
    df = pd.DataFrame(rows)
    df.to_csv(out / "load_runs.csv", index=False)
    g = df.groupby(["policy", "rate_per_region"]).mean(numeric_only=True).reset_index()
    g.to_csv(out / "load_sweep.csv", index=False)

    cap = []
    for p in ORDER:
        s = g[g.policy == p].sort_values("rate_per_region")
        if s.empty:
            continue
        okrows = s[(s.p99_ms < P99_SLO) & (s.fail_rate < FAIL_SLO)]
        top = int(okrows.rate_per_region.max() * 4) if len(okrows) else 0
        cpu = s.lb_cpu_pct / (s.offered / 1000) if "lb_cpu_pct" in s else pd.Series(dtype=float)
        cap.append({"policy": p, "capacity_req_s": top,
                    "lb_cpu_pct_per_1000_req_s": float(np.nanmedian(cpu)) if len(cpu) else np.nan})
    cap = pd.DataFrame(cap)
    cap.to_csv(out / "load_capacity.csv", index=False)
    print(g.pivot(index="policy", columns="rate_per_region", values="p99_ms").reindex(ORDER).round(1).to_string())
    print()
    print(cap.to_string(index=False, float_format=lambda x: f"{x:.1f}"))

    for slides in (False, True):
        style(slides)
        fig, ax = plt.subplots(figsize=(8, 4.6) if slides else (3.35, 2.3))
        for p in ORDER:
            s = g[g.policy == p].sort_values("rate_per_region")
            if s.empty:
                continue
            ax.plot(s.rate_per_region * 4, s.p99_ms, marker=MARKERS[p], color=COLORS[p], lw=1.6 if slides else 1,
                    ms=7 if slides else 3.5, label=LABELS[p])
        ax.axhline(P99_SLO, color="#52514e", lw=0.7, ls="--")
        ax.set_yscale("log")
        ax.yaxis.set_major_formatter(plt.matplotlib.ticker.FuncFormatter(lambda v, _: f"{v:g}"))
        ax.set_xlabel("offered load (requests/s)")
        ax.set_ylabel("p99 latency (ms, log; failures = 2 s)")
        ax.legend(ncol=2, fontsize=plt.rcParams["font.size"] - 1.5, loc="upper left")
        target = out / "slides" if slides else out
        target.mkdir(parents=True, exist_ok=True)
        save(fig, target, "load_sweep")


if __name__ == "__main__":
    main()
