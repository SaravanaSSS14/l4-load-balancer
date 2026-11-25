"""Was the host clock stepped during a run?

    python analysis/clock_check.py figures results/sweep [more result dirs...]

The generator stamps each request with its *scheduled* send time, which it
extends from one wall-clock reading taken at start-up; latency itself is
measured on Go's monotonic clock and is not affected. The backends and the
LB read the wall clock fresh for every line. If NTP steps the host clock
mid-run, the generator's timestamps drift away from everybody else's by
the size of the step. We match request ids between gen.csv and one
backend's log and look at how far the two clocks disagree.
"""

import sys
from pathlib import Path

import numpy as np
import pandas as pd


def offset(run_dir):
    gen = pd.read_csv(run_dir / "gen.csv", usecols=["ts_unix_ms", "req_id", "latency_ms", "outcome", "proto"])
    # answered TCP requests only: at overload a backend may still work on a request (or a resent UDP
    # datagram) long after the client has its answer or gave up
    gen = gen[(gen.outcome == "ok") & (gen.proto == "tcp")]
    best = None
    for b in sorted(run_dir.glob("backend-*.csv")):
        be = pd.read_csv(b, usecols=["ts_unix_ms", "req_id"])
        if len(be) > 500:
            best = be
            break
    if best is None:
        return None
    m = gen.merge(best, on="req_id", suffixes=("_gen", "_be"))
    if m.empty:
        return None
    # backend logs when it finishes; that should be inside the request's lifetime
    gap = m.ts_unix_ms_be - m.ts_unix_ms_gen - m.latency_ms
    t = (m.ts_unix_ms_gen - m.ts_unix_ms_gen.min()) / 1000
    early, late = gap[t < 5].median(), gap[t > t.max() - 5].median()
    return {"run": run_dir.name, "matched": len(m), "gap_early_ms": early, "gap_late_ms": late,
            "step_ms": late - early, "start_ts": int(m.ts_unix_ms_gen.min())}


def main():
    out_dir = Path(sys.argv[1])
    rows = []
    for root in sys.argv[2:]:
        for d in sorted(Path(root).glob("*")):
            if (d / "gen.csv").exists():
                r = offset(d)
                if r:
                    r["set"] = Path(root).name
                    rows.append(r)
    df = pd.DataFrame(rows)
    out_dir.mkdir(parents=True, exist_ok=True)
    df.to_csv(out_dir / "clock_check.csv", index=False)
    bad = df[df.step_ms.abs() > 20]
    print(f"{len(df)} runs checked; {len(bad)} with a clock step over 20 ms")
    if len(bad):
        print(bad[["set", "run", "step_ms"]].to_string(index=False, float_format=lambda x: f"{x:.0f}"))


if __name__ == "__main__":
    main()
