"""How much latency do the LB and the switch add? (no extra runs needed)

    python analysis/overhead.py results/sweep figures

Joins each successful request in gen.csv with the backend's own record of it
(same req_id) and subtracts the backend's queue + service time. What is left
is the path: generator -> switch -> LB -> backend and back, including Go
scheduling and Docker networking.
"""

import sys
from pathlib import Path

import numpy as np
import pandas as pd


def one(run_dir):
    gen = pd.read_csv(run_dir / "gen.csv", usecols=["ts_unix_ms", "req_id", "proto", "latency_ms", "outcome"])
    gen = gen[(gen.outcome == "ok") & (gen.ts_unix_ms >= gen.ts_unix_ms.min() + 2000)]
    be = pd.concat([pd.read_csv(f, usecols=["req_id", "queue_us", "service_us"]) for f in run_dir.glob("backend-*.csv")])
    m = gen.merge(be, on="req_id", how="inner")
    m["overhead_ms"] = m.latency_ms - (m.queue_us + m.service_us) / 1000
    return m


def main():
    sweep, out = Path(sys.argv[1]), Path(sys.argv[2])
    out.mkdir(parents=True, exist_ok=True)
    rows = []
    for d in sorted(sweep.glob("a1.0_c0_*_t1")):
        m = one(d)
        for proto, s in m.groupby("proto"):
            rows.append({"run": d.name, "policy": d.name.split("_")[2], "proto": proto, "requests": len(s),
                         "p50_ms": s.overhead_ms.median(), "p99_ms": s.overhead_ms.quantile(0.99)})
    df = pd.DataFrame(rows)
    df.to_csv(out / "overhead.csv", index=False)
    print(df.groupby("proto")[["p50_ms", "p99_ms"]].median().round(2).to_string())


if __name__ == "__main__":
    main()
