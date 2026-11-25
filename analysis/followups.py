"""Tables for the two follow-up experiments (scripts/run_more.sh).

    python analysis/followups.py results figures

Ablation (results/ext_ablation): which of sticky's two changes does the
work? Pool size (results/ext_pool10 against the 5-backend sweep runs with the
same settings): does the remap gap widen as theory says, (N-1)/N vs 1/N?
"""

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from churn_cost import predicted_remap  # noqa: E402
from plot_sweep import LABELS, POLICIES  # noqa: E402

VARIANTS = {"sticky": "both (sticky)", "sticky-nomemory": "smoothing only",
            "sticky-nosmooth": "memory only", "sticky-neither": "neither"}
METRICS = ["p99_ms", "jain_mean", "hit_rate", "remap_on_down", "needless_remap_on_down", "remap_on_up"]


def summaries(pattern_dir):
    rows = []
    for f in sorted(Path(pattern_dir).glob("*/summary.json")):
        s = json.loads(f.read_text())
        row = {k: s.get(k) for k in METRICS}
        row["run"] = f.parent.name
        rows.append(row)
    return pd.DataFrame(rows)


def ablation(results, out):
    df = summaries(results / "ext_ablation")
    if df.empty:
        return
    parts = df.run.str.extract(r"^(?P<variant>.+)_a(?P<alpha>[\d.]+)_c(?P<churn>\d+)_t(?P<trial>\d+)$")
    df = pd.concat([df, parts], axis=1)
    g = df.groupby(["alpha", "churn", "variant"])[METRICS].mean().reset_index()
    g.to_csv(out / "ablation.csv", index=False)
    print("Ablation of sticky (mean over trials)")
    for (al, ch), sub in g.groupby(["alpha", "churn"]):
        print(f"  alpha {al}, churn {ch}:")
        for v in VARIANTS:
            r = sub[sub.variant == v]
            if r.empty:
                continue
            r = r.iloc[0]
            extra = f"  remap on recovery {r.remap_on_up:.0%}" if r.remap_on_up == r.remap_on_up and r.remap_on_up is not None else ""
            print(f"    {VARIANTS[v]:<16} p99 {r.p99_ms:6.1f} ms  Jain {r.jain_mean:.3f}  hit {r.hit_rate:.0%}{extra}")


def pool_size(results, out):
    ten = summaries(results / "ext_pool10")
    if ten.empty:
        return
    ten["policy"] = ten.run.str.rsplit("_t", n=1).str[0]
    five = summaries(results / "sweep")
    five = five[five.run.str.match(r"^a1\.0_c5_")]
    five["policy"] = five.run.str.split("_").str[2]
    victims = ["backend-2", "backend-4", "backend-1", "backend-5", "backend-3"]
    pred = {}
    for n in (5, 10):
        pool = [f"backend-{i}" for i in range(1, n + 1)]
        ps = [predicted_remap(v, pool) for v in victims]
        pred[n] = {k: float(np.mean([p[k] for p in ps])) for k in ("hash", "consistent")}
    rows = []
    for p in POLICIES:
        for n, d in ((5, five), (10, ten)):
            s = d[d.policy == p]
            if s.empty:
                continue
            rows.append({"policy": p, "backends": n, "runs": len(s),
                         "p99_ms": s.p99_ms.mean(), "jain_mean": s.jain_mean.mean(), "hit_rate": s.hit_rate.mean(),
                         "remap_on_down": s.remap_on_down.astype(float).mean(),
                         "needless_remap_on_down": s.needless_remap_on_down.astype(float).mean(),
                         "predicted_remap": pred[n].get(p, np.nan)})
    t = pd.DataFrame(rows)
    t.to_csv(out / "pool_size.csv", index=False)
    print("\nPool size 5 vs 10 (alpha 1.0, churn every 5 s)")
    print(t.to_string(index=False, float_format=lambda x: f"{x:.3f}"))


def main():
    results, out = Path(sys.argv[1]), Path(sys.argv[2])
    out.mkdir(parents=True, exist_ok=True)
    ablation(results, out)
    pool_size(results, out)


if __name__ == "__main__":
    main()
