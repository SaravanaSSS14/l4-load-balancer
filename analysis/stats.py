"""Are the differences between policies real? Paired tests over the sweep.

    python analysis/stats.py results/sweep figures

Two runs are a pair when they share alpha, churn level and trial (seed), so
the traffic is identical and only the policy differs. For each comparison we
report how many pairs the first policy wins, the median difference, and a
Wilcoxon signed-rank p-value. Also writes 95 % confidence intervals
(t-distribution over trials) for every cell.
"""

import sys
from pathlib import Path

import numpy as np
import pandas as pd
from scipy import stats

sys.path.insert(0, str(Path(__file__).resolve().parent))
from plot_sweep import LABELS, load  # noqa: E402

# (A, B, metric, lower_is_better, which runs)
COMPARISONS = [
    ("hash", "roundrobin", "p99_ms", True, "all"),
    ("leastloaded", "roundrobin", "p99_ms", True, "all"),
    ("consistent", "hash", "remap_on_down", True, "churn"),
    ("consistent", "hash", "needless_remap_on_down", True, "churn"),
    ("consistent", "hash", "p99_ms", True, "all"),
    ("hash", "consistent", "jain_mean", False, "all"),
    ("bounded", "consistent", "jain_mean", False, "all"),
    ("sticky", "bounded", "hit_rate", False, "all"),
    ("sticky", "bounded", "p99_ms", True, "all"),
    ("sticky", "consistent", "jain_mean", False, "all"),
    ("sticky", "consistent", "p99_ms", True, "all"),
    ("sticky", "consistent", "remap_on_up", True, "churn"),
    ("latency", "leastloaded", "p99_ms", True, "all"),
    ("sticky2c", "sticky", "p99_ms", True, "all"),
    ("maglev", "consistent", "jain_mean", False, "all"),
    ("maglev", "consistent", "remap_on_down", True, "churn"),
]


def main():
    sweep_dir, out_dir = Path(sys.argv[1]), Path(sys.argv[2])
    out_dir.mkdir(parents=True, exist_ok=True)
    df = load(sweep_dir)
    key = ["alpha", "churn", "trial"]
    rows = []
    for a, b, metric, lower, which in COMPARISONS:
        d = df if which == "all" else df[df.churn > 0]
        x = d[d.policy == a].set_index(key)[metric]
        y = d[d.policy == b].set_index(key)[metric]
        both = x.index.intersection(y.index)
        x, y = x[both].astype(float), y[both].astype(float)
        ok = ~(x.isna() | y.isna())
        x, y = x[ok], y[ok]
        if len(x) < 3:
            continue
        diff = x - y
        wins = int((diff < 0).sum() if lower else (diff > 0).sum())
        p = stats.wilcoxon(x, y).pvalue if (diff != 0).any() else 1.0
        rows.append({"A": a, "B": b, "metric": metric, "pairs": len(x), "A_better_in": wins,
                     "median_A": x.median(), "median_B": y.median(), "median_diff": diff.median(), "p_value": p})
    res = pd.DataFrame(rows)
    res.to_csv(out_dir / "stats_paired.csv", index=False)
    print(f"{'comparison':<44}{'pairs':>6}{'A wins':>8}{'median A':>10}{'median B':>10}{'p':>10}")
    for r in res.itertuples():
        name = f"{LABELS[r.A]} vs {LABELS[r.B]}: {r.metric}"
        print(f"{name:<44}{r.pairs:>6}{r.A_better_in:>8}{r.median_A:>10.3f}{r.median_B:>10.3f}{r.p_value:>10.1e}")

    # 95 % confidence intervals per cell
    metrics = ["p50_ms", "p99_ms", "jain_mean", "hit_rate", "remap_on_down", "needless_remap_on_down", "remap_on_up"]
    ci = []
    for (p, al, ch), g in df.groupby(["policy", "alpha", "churn"]):
        row = {"policy": p, "alpha": al, "churn": ch, "trials": len(g)}
        for m in metrics:
            v = g[m].astype(float).dropna()
            if len(v) >= 2:
                half = stats.t.ppf(0.975, len(v) - 1) * v.std(ddof=1) / np.sqrt(len(v))
                row[m] = v.mean()
                row[m + "_ci95"] = half
            elif len(v) == 1:
                row[m] = v.iloc[0]
        ci.append(row)
    pd.DataFrame(ci).to_csv(out_dir / "sweep_ci95.csv", index=False)


if __name__ == "__main__":
    main()
