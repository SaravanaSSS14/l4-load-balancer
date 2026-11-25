"""Gray failure: backend-3 gets 4x slower mid-run but keeps passing health checks.

    python analysis/gray_failure.py results/ext_gray figures

Runs are named <policy>_t<trial>. Backend-3 slows down 15 s after it starts,
which is ~1-2 s before the generator's own t=15 s, so we compare a "before"
window (2-11 s) with an "after" window (17 s to the end) and report:

- p50 / p99 latency before and after, with failed requests counted at the
  2 s timeout (a policy must not look fast by timing out its slow requests)
- the share of requests that failed after the slowdown
- backend-3's share of the requests the backends *served* (completed),
  before and after, from the backends' own logs. A policy that keeps
  sending to the slow backend shows up twice: a lower served share than it
  was sent, and timeouts.
- p99 of the clients that lived on backend-3 before the slowdown (who pays?)
"""

import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from plot_sweep import COLORS, HATCHES, LABELS, POLICIES, save, style  # noqa: E402

import matplotlib.pyplot as plt  # noqa: E402

BEFORE = (2000, 11000)
TIMEOUT_MS = 2000
AFTER_FROM = 17000
SLOW = "backend-3"


def one(run_dir):
    run_dir = Path(run_dir)
    gen = pd.read_csv(run_dir / "gen.csv",
                      usecols=["ts_unix_ms", "client_ip", "latency_ms", "outcome", "backend"])
    t0 = gen.ts_unix_ms.min()
    gen["t"] = gen.ts_unix_ms - t0
    gen["lat"] = np.where(gen.outcome == "ok", gen.latency_ms, TIMEOUT_MS)
    b = gen[(gen.t >= BEFORE[0]) & (gen.t < BEFORE[1])]
    a = gen[gen.t >= AFTER_FROM]
    homed = set(b[(b.outcome == "ok") & (b.backend == SLOW)].client_ip)
    a_homed = a[a.client_ip.isin(homed)]

    # Requests each backend completed, from its own log (it logs when it
    # finishes, including replies that came too late for the client).
    def share(lo, hi):
        counts = {}
        for f in run_dir.glob("backend-*.csv"):
            x = pd.read_csv(f, usecols=["ts_unix_ms"])
            counts[f.stem] = ((x.ts_unix_ms >= t0 + lo) & (x.ts_unix_ms < t0 + hi)).sum()
        total = sum(counts.values())
        return counts.get(SLOW, 0) / total if total else np.nan

    return {
        "p50_before": b.lat.median(), "p99_before": np.percentile(b.lat, 99),
        "p50_after": a.lat.median(), "p99_after": np.percentile(a.lat, 99),
        "failed_after": (a.outcome != "ok").mean(),
        "share_before": share(*BEFORE), "share_after": share(AFTER_FROM, 10 ** 9),
        "p99_homed_after": np.percentile(a_homed.lat, 99) if len(a_homed) else np.nan,
    }


def timeline(run_dir, bin_ms=1000):
    run_dir = Path(run_dir)
    t0 = pd.read_csv(run_dir / "gen.csv", usecols=["ts_unix_ms"]).ts_unix_ms.min()
    parts = []
    for f in run_dir.glob("backend-*.csv"):
        x = pd.read_csv(f, usecols=["ts_unix_ms"])
        x["backend"] = f.stem
        parts.append(x)
    x = pd.concat(parts)
    x["bin"] = ((x.ts_unix_ms - t0) // bin_ms) * bin_ms / 1000
    return x.groupby("bin").backend.apply(lambda s: (s == SLOW).mean())


def main():
    gray_dir, out_dir = Path(sys.argv[1]), Path(sys.argv[2])
    out_dir.mkdir(parents=True, exist_ok=True)
    rows = []
    for d in sorted(gray_dir.glob("*_t*")):
        if not (d / "gen.csv").exists():
            continue
        policy, trial = d.name.rsplit("_t", 1)
        r = one(d)
        r.update(policy=policy, trial=int(trial), dir=str(d))
        rows.append(r)
    df = pd.DataFrame(rows)
    df.drop(columns=["dir"]).to_csv(out_dir / "gray_runs.csv", index=False)
    cols = ["p50_before", "p99_before", "p50_after", "p99_after", "failed_after", "share_before",
            "share_after", "p99_homed_after"]
    g = df.groupby("policy")[cols]
    summ = g.mean().join(g.std(), suffixes=("", "_std")).reindex([p for p in POLICIES + ["latency", "sticky2c", "stickylat", "maglev"] if p in set(df.policy)])
    summ.to_csv(out_dir / "gray_summary.csv")
    print(f"{'policy':<14}{'p99 before':>11}{'p99 after':>11}{'failed':>8}{'b3 share':>16}{'p99 b3 clients':>16}")
    for p, r in summ.iterrows():
        print(f"{p:<14}{r.p99_before:>11.1f}{r.p99_after:>11.1f}{r.failed_after:>8.1%}"
              f"{r.share_before:>8.0%} → {r.share_after:<6.0%}{r.p99_homed_after:>16.1f}")

    for slides in (False, True):
        style(slides)
        fig, axes = plt.subplots(1, 2, figsize=(11, 4.6) if slides else (7.0, 2.3))
        ax = axes[0]
        present = list(summ.index)
        x = np.arange(len(present))
        w = 0.38
        ax.bar(x - w / 2, summ.p99_before, w * 0.92, color="white", edgecolor=[COLORS[p] for p in present],
               hatch="////", linewidth=0.8, label="before slowdown")
        ax.bar(x + w / 2, summ.p99_after, w * 0.92, yerr=summ.p99_after_std, color=[COLORS[p] for p in present],
               edgecolor="white", linewidth=0.6, error_kw={"elinewidth": 0.7, "ecolor": "#52514e", "capsize": 1.5},
               label="after backend-3 is 4× slower")
        ax.set_xticks(x, [LABELS[p] for p in present], rotation=30, ha="right")
        ax.set_ylabel("p99 latency (ms; failures = 2 s)")
        ax.set_yscale("log")
        ax.grid(axis="x", visible=False)
        ax.legend(loc="upper left")

        ax = axes[1]
        for p in ("hash", "consistent", "leastloaded", "sticky", "stickylat"):
            s = df[(df.policy == p) & (df.trial == 1)]
            if s.empty:
                continue
            tl = timeline(s.iloc[0].dir)
            ax.plot(tl.index, tl.to_numpy(), color=COLORS[p], lw=1.8 if slides else 1.1, label=LABELS[p])
        ax.axvline(15, color="#52514e", lw=0.7, ls="--")
        ax.text(15.3, ax.get_ylim()[1] * 0.97, "backend-3\nslows down", va="top", color="#52514e",
                fontsize=plt.rcParams["font.size"] - 2)
        ax.yaxis.set_major_formatter(plt.matplotlib.ticker.PercentFormatter(1.0))
        ax.set_xlabel("seconds into the run")
        ax.set_ylabel("share of requests served by backend-3")
        ax.legend(loc="lower left", fontsize=plt.rcParams["font.size"] - 1)
        target = out_dir / "slides" if slides else out_dir
        target.mkdir(parents=True, exist_ok=True)
        save(fig, target, "gray_failure")


if __name__ == "__main__":
    main()
