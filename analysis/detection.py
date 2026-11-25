"""How long does the LB take to notice a backend failing or coming back?

    python analysis/detection.py results/sweep figures

Pairs every command in churn.csv (when the script issued docker stop/start)
with the first matching pool change in lb_events.csv (the LB marking that
backend down/up). The gap includes the time docker itself takes to stop or
start the container, plus up to one 200 ms health-check interval.
"""

import sys
from pathlib import Path

import numpy as np
import pandas as pd


def pairs(run_dir):
    run_dir = Path(run_dir)
    if not (run_dir / "churn.csv").exists() or not (run_dir / "lb_events.csv").exists():
        return []
    cmds = pd.read_csv(run_dir / "churn.csv")
    ev = pd.read_csv(run_dir / "lb_events.csv")
    want = {"stop": "down", "start": "up"}
    out = []
    for c in cmds.itertuples():
        m = ev[(ev.backend == c.backend) & (ev.state == want[c.action]) & (ev.ts_unix_ms >= c.ts_unix_ms)]
        if m.empty:
            continue
        lag = int(m.ts_unix_ms.iloc[0] - c.ts_unix_ms)
        if lag < 10_000:  # anything longer means the command came after the run ended
            out.append({"run": run_dir.name, "action": c.action, "backend": c.backend, "lag_ms": lag})
    return out


def main():
    sweep_dir, out_dir = Path(sys.argv[1]), Path(sys.argv[2])
    out_dir.mkdir(parents=True, exist_ok=True)
    rows = []
    for d in sorted(sweep_dir.glob("*")):
        rows += pairs(d)
    df = pd.DataFrame(rows)
    df.to_csv(out_dir / "detection.csv", index=False)
    summary = []
    for action, label in (("stop", "failure detected (stop -> down)"), ("start", "recovery detected (start -> up)")):
        s = df[df.action == action].lag_ms
        summary.append({"what": label, "events": len(s), "median_ms": s.median(), "p95_ms": s.quantile(0.95),
                        "min_ms": s.min(), "max_ms": s.max()})
    summ = pd.DataFrame(summary)
    summ.to_csv(out_dir / "detection_summary.csv", index=False)
    print(summ.to_string(index=False, float_format=lambda x: f"{x:.0f}"))


if __name__ == "__main__":
    main()
