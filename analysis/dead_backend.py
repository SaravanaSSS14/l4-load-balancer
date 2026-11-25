"""Does the LB stop sending traffic to a dead backend, and what does a failure cost?

    python analysis/dead_backend.py figures results/sweep [more result dirs...]

For every docker stop in churn.csv we take the LB's own "down" event for that
backend and split the requests around it by when they were *scheduled*:

  in flight   sent in the 2 s before the stop (may have been on the dying backend)
  blind       sent between the stop and the LB marking the backend down
  after       sent between the LB marking it down and the backend coming back

If the LB keeps routing to a dead backend, the "after" window fills with
failures. It should be (close to) empty: anything left there is a request
that was already queued, not a new pick.
"""

import sys
from pathlib import Path

import numpy as np
import pandas as pd

BEFORE_MS = 2000


def run_events(run_dir):
    cmds = pd.read_csv(run_dir / "churn.csv")
    ev = pd.read_csv(run_dir / "lb_events.csv")
    out = []
    for c in cmds[cmds.action == "stop"].itertuples():
        down = ev[(ev.backend == c.backend) & (ev.state == "down") & (ev.ts_unix_ms >= c.ts_unix_ms)]
        if down.empty or down.ts_unix_ms.iloc[0] - c.ts_unix_ms > 10_000:
            continue
        t_down = int(down.ts_unix_ms.iloc[0])
        up = ev[(ev.backend == c.backend) & (ev.state == "up") & (ev.ts_unix_ms > t_down)]
        t_up = int(up.ts_unix_ms.iloc[0]) if not up.empty else None
        out.append((c.backend, int(c.ts_unix_ms), t_down, t_up))
    return out


def backend_log(run_dir, backend):
    f = run_dir / f"{backend}.csv"
    return pd.read_csv(f, usecols=["ts_unix_ms"]).ts_unix_ms if f.exists() else None


def analyse(run_dir):
    gen = pd.read_csv(run_dir / "gen.csv", usecols=["ts_unix_ms", "outcome", "backend", "latency_ms"])
    end = gen.ts_unix_ms.max()
    policy = run_dir.name.split("_")[2] if run_dir.name.count("_") >= 2 else run_dir.name
    rows = []
    for backend, t_stop, t_down, t_up in run_events(run_dir):
        t_end = t_up if t_up is not None else end
        windows = {"in_flight": (t_stop - BEFORE_MS, t_stop), "blind": (t_stop, t_down), "after": (t_down, t_end)}
        row = {"run": run_dir.name, "policy": policy, "backend": backend, "blind_ms": t_down - t_stop,
               "after_ms": t_end - t_down}
        for name, (a, b) in windows.items():
            w = gen[(gen.ts_unix_ms >= a) & (gen.ts_unix_ms < b)]
            row[f"{name}_sent"] = len(w)
            row[f"{name}_failed"] = int((w.outcome != "ok").sum())
            row[f"{name}_p99"] = float(np.percentile(w[w.outcome == "ok"].latency_ms, 99)) if len(w) else np.nan
        # requests the dead backend itself logged between being marked down and coming back. Its own log
        # is used rather than gen.csv: the generator stamps the *scheduled* time from one wall-clock
        # reading at start-up, so an NTP step mid-run shifts it (see clock_check.py)
        be = backend_log(run_dir, backend)
        row["after_served_by_dead"] = int(((be >= t_down) & (be < t_end)).sum()) if be is not None else 0
        rows.append(row)
    return rows


def main():
    out_dir = Path(sys.argv[1])
    rows = []
    for root in sys.argv[2:]:
        for d in sorted(Path(root).glob("*")):
            if (d / "churn.csv").exists() and (d / "lb_events.csv").exists() and (d / "gen.csv").exists():
                rows += analyse(d)
    df = pd.DataFrame(rows)
    out_dir.mkdir(parents=True, exist_ok=True)
    df.to_csv(out_dir / "dead_backend.csv", index=False)

    tot = {k: df[k].sum() for k in df.columns if k.endswith(("_sent", "_failed")) or k == "after_served_by_dead"}
    print(f"{len(df)} backend failures in {df.run.nunique()} runs")
    for w in ("in_flight", "blind", "after"):
        s, f = tot[f"{w}_sent"], tot[f"{w}_failed"]
        print(f"  {w:9s}: {f:6d} failed of {s:8d} sent ({100 * f / max(s, 1):.3f} %)")
    print(f"  served by the dead backend after it was marked down: {tot['after_served_by_dead']}")
    print(f"  blind window: median {df.blind_ms.median():.0f} ms, p95 {df.blind_ms.quantile(.95):.0f} ms")

    per = df.groupby("policy").agg(events=("run", "size"), in_flight_failed=("in_flight_failed", "sum"),
                                   blind_failed=("blind_failed", "sum"), blind_sent=("blind_sent", "sum"),
                                   after_failed=("after_failed", "sum"), after_sent=("after_sent", "sum"))
    per["failed_per_event"] = (per.in_flight_failed + per.blind_failed + per.after_failed) / per.events
    per["after_failed_pct"] = 100 * per.after_failed / per.after_sent
    per.to_csv(out_dir / "dead_backend_summary.csv")
    print(per.to_string(float_format=lambda x: f"{x:.3f}"))


if __name__ == "__main__":
    main()
