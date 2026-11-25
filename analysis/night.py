"""Tables for the overnight runs (scripts/run_night.sh).

    python analysis/night.py results figures

- heavy hitter: one client sends 30 % of all traffic (results/ext_heavy)
- run length: 5-minute runs against the 45 s sweep runs (results/ext_long)
- pool size: 5 vs 10 backends over the churn grid (results/ext_pool10_grid)
"""

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from plot_sweep import LABELS, POLICIES  # noqa: E402

M = ["p50_ms", "p99_ms", "jain_mean", "hit_rate", "max_share", "remap_on_down", "needless_remap_on_down", "remap_on_up"]


def collect(d, pattern):
    rows = []
    for f in sorted(Path(d).glob(f"{pattern}/summary.json")):
        s = json.loads(f.read_text())
        r = {k: (np.nan if s.get(k) is None else s.get(k)) for k in M}
        r["run"] = f.parent.name
        rows.append(r)
    return pd.DataFrame(rows)


def heavy(results, out):
    df = collect(results / "ext_heavy", "*")
    if df.empty:
        return
    df["policy"] = df.run.str.rsplit("_t", n=1).str[0]
    g = df.groupby("policy")[["p99_ms", "jain_mean", "hit_rate", "max_share"]].mean().reindex(
        [p for p in POLICIES if p in set(df.policy)])
    base = collect(results / "sweep", "a1.0_c0_*")
    base["policy"] = base.run.str.split("_").str[2]
    b = base.groupby("policy")[["p99_ms", "jain_mean"]].mean()
    g["p99_without"] = b.p99_ms
    g["jain_without"] = b.jain_mean
    g.to_csv(out / "heavy.csv")
    print("Heavy hitter (30 % of traffic from one client), alpha 1.0, no churn:")
    print(g.round(3).to_string())


def long_runs(results, out):
    df = collect(results / "ext_long", "*")
    if df.empty:
        return
    df[["policy", "churn"]] = df.run.str.extract(r"^(.+)_c(\d+)$")
    rows = []
    for r in df.itertuples():
        short = collect(results / "sweep", f"a1.0_c{r.churn}_{r.policy}_t*")
        if short.empty:
            continue
        rows.append({"policy": r.policy, "churn": int(r.churn),
                     "p99_long": r.p99_ms, "p99_short": short.p99_ms.mean(), "p99_short_sd": short.p99_ms.std(),
                     "jain_long": r.jain_mean, "jain_short": short.jain_mean.mean(),
                     "remap_long": r.remap_on_down, "remap_short": short.remap_on_down.astype(float).mean()})
    t = pd.DataFrame(rows)
    t.to_csv(out / "long_runs.csv", index=False)
    print("\n5-minute runs vs 45 s runs (alpha 1.0):")
    print(t.round(3).to_string(index=False))


def pool_grid(results, out):
    df = collect(results / "ext_pool10_grid", "*")
    if df.empty:
        return
    df[["policy", "churn", "trial"]] = df.run.str.extract(r"^(.+)_c(\d+)_t(\d+)$")
    ten = df.groupby(["policy", "churn"])[M].mean()
    five = collect(results / "sweep", "a1.0_c*")
    five[["churn", "policy"]] = five.run.str.extract(r"^a1\.0_c(\d+)_(.+)_t\d+$")
    five = five.groupby(["policy", "churn"])[M].mean()
    t = ten.join(five, lsuffix="_10", rsuffix="_5").reset_index()
    t.to_csv(out / "pool_grid.csv", index=False)
    print("\nPool size 10 vs 5 (alpha 1.0):")
    cols = ["policy", "churn", "p99_ms_5", "p99_ms_10", "jain_mean_5", "jain_mean_10", "remap_on_down_5", "remap_on_down_10"]
    print(t[cols].round(3).to_string(index=False))


def main():
    results, out = Path(sys.argv[1]), Path(sys.argv[2])
    out.mkdir(parents=True, exist_ok=True)
    heavy(results, out)
    long_runs(results, out)
    pool_grid(results, out)


if __name__ == "__main__":
    main()
