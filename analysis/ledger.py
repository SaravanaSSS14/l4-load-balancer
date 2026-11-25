"""Run ledger: how many runs, trials and requests stand behind each result.

    python analysis/ledger.py results figures

Writes figures/ledger.csv and figures/ledger.md (pasted into the results
log), and prints how tight the main sweep's numbers are: the median 95 %
confidence half-width of p99, as a share of the mean.
"""

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

BLOCKS = {
    "sweep": "Main sweep (policy x skew x churn)",
    "ext_gray": "Gray failure",
    "ext_eps": "Bounded epsilon sweep",
    "ext_regions": "Regions on (WAN delay/loss)",
    "ext_ablation": "Ablation of sticky",
    "ext_pool10": "10 backends, churn 5 s",
    "ext_pool10_grid": "10 backends, other churn levels",
    "ext_load": "Load sweep",
    "ext_heavy": "Heavy hitter",
    "ext_long": "5-minute runs",
    "ext_autoscale": "Autoscaling (pool 2 -> 10)",
}


def main():
    results, out = Path(sys.argv[1]), Path(sys.argv[2])
    out.mkdir(parents=True, exist_ok=True)
    rows = []
    for d, label in BLOCKS.items():
        files = list((results / d).glob("*/summary.json"))
        if not files:
            continue
        s = [json.loads(f.read_text()) for f in files]
        rows.append({"block": label, "runs": len(s), "requests": sum(x["requests"] for x in s),
                     "failed": sum(x["timeout"] + x["reset"] + x["error"] for x in s)})
    t = pd.DataFrame(rows)
    total = {"block": "Total", "runs": t.runs.sum(), "requests": t.requests.sum(), "failed": t.failed.sum()}
    t = pd.concat([t, pd.DataFrame([total])], ignore_index=True)
    t.to_csv(out / "ledger.csv", index=False)

    # trials per policy in the main sweep, and how tight p99 is
    sw = []
    for f in (results / "sweep").glob("*/summary.json"):
        a, c, p, tr = f.parent.name.split("_")
        x = json.loads(f.read_text())
        sw.append({"policy": p, "alpha": a, "churn": c, "trial": tr, "p99": x["p99_ms"]})
    sw = pd.DataFrame(sw)
    lines = ["| Block | Runs | Requests measured | Failed |", "|---|---|---|---|"]
    for r in t.itertuples():
        lines.append(f"| {r.block} | {r.runs:,} | {r.requests:,} | {r.failed:,} |")
    if len(sw):
        per = sw.groupby("policy").trial.nunique().to_dict()
        g = sw.groupby(["policy", "alpha", "churn"]).p99
        rel = []
        for _, v in g:
            if len(v) >= 2:
                from scipy import stats
                half = stats.t.ppf(0.975, len(v) - 1) * v.std(ddof=1) / np.sqrt(len(v))
                rel.append(half / v.mean())
        lines.append("")
        lines.append("Trials per policy in the main sweep: " + ", ".join(f"{p} {n}" for p, n in sorted(per.items())))
        if rel:
            lines.append(f"Median 95 % confidence half-width of a cell's p99: {np.median(rel):.1%} of its mean "
                         f"(worst cell {np.max(rel):.1%}).")
    (out / "ledger.md").write_text("\n".join(lines) + "\n")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
