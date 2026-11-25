"""Does damping the spills fix sticky's early breakdown under load?

    python analysis/damped.py results figures/ext2

Compares stickydamp (sticky with a spill budget, results/ext2_damp_*) with
sticky and consistent hashing from the frozen runs, on the same seeds, so
every comparison is paired:

  load   p99 (failures = 2 s), failed share and cache hit rate at 1,200 →
         3,600 req/s; capacity = highest load with p99 < 100 ms, < 1 % failed
  churn  p99, clients moved on failure and on return (alpha 1.0)
  gray   p99 after backend-3 becomes 4x slower, and its share of traffic
"""

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from load_sweep import FAIL_SLO, P99_SLO, one  # noqa: E402

POLICIES = ["consistent", "sticky", "stickydamp"]


def load_rows(results):
    rows = []
    for p in POLICIES:
        root = results / ("ext2_damp_load" if p == "stickydamp" else "ext_load")
        for d in sorted(root.glob(f"r*_{p}_t*")):
            if not (d / "gen.csv").exists() or not d.name.startswith("r"):
                continue
            rate = int(d.name.split("_")[0][1:])
            if rate > 900:
                continue
            # the nominal load, not the measured one, so trials line up
            rows.append({**one(d), "policy": p, "offered": rate * 4, "trial": int(d.name.rsplit("_t", 1)[1])})
    return pd.DataFrame(rows)


def summary(path):
    f = path / "summary.json"
    return json.loads(f.read_text()) if f.exists() else None


def churn_rows(results):
    rows = []
    for p in POLICIES:
        root = results / ("ext2_damp_sweep" if p == "stickydamp" else "sweep")
        for c in (0, 15, 5):
            for t in (1, 2, 3):
                s = summary(root / f"a1.0_c{c}_{p}_t{t}")
                if s:
                    rows.append({"policy": p, "churn": c, "trial": t, "p99_ms": s["p99_ms"], "hit_rate": s["hit_rate"],
                                 "jain": s["jain_mean"], "remap_on_down": s.get("remap_on_down"),
                                 "remap_on_up": s.get("remap_on_up")})
    return pd.DataFrame(rows)


def gray_rows(results):
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from gray_failure import one as run_stats  # noqa: E402
    rows = []
    for p in POLICIES:
        root = results / ("ext2_damp_gray" if p == "stickydamp" else "ext_gray")
        for t in (1, 2, 3):
            d = root / f"{p}_t{t}"
            if (d / "gen.csv").exists():
                rows.append({"policy": p, "trial": t, **run_stats(d)})
    return pd.DataFrame(rows)


def main():
    results, out = Path(sys.argv[1]), Path(sys.argv[2])
    out.mkdir(parents=True, exist_ok=True)
    ld = load_rows(results)
    if ld.empty or "stickydamp" not in set(ld.policy):
        print("no stickydamp runs yet")
        return
    load = ld.groupby(["policy", "offered"])[["p99_ms", "fail_rate", "hit_rate"]].mean().reset_index()
    load.to_csv(out / "damped_load.csv", index=False)
    cap = {}
    for p, s in load.groupby("policy"):
        ok = s[(s.p99_ms < P99_SLO) & (s.fail_rate < FAIL_SLO)]
        cap[p] = int(ok.offered.max()) if len(ok) else 0
    print("capacity (req/s):", cap)
    print(load.pivot(index="offered", columns="policy", values=["p99_ms", "hit_rate"]).round(3).to_string())
    ch = churn_rows(results)
    if not ch.empty:
        cs = ch.groupby(["policy", "churn"])[["p99_ms", "hit_rate", "jain", "remap_on_down", "remap_on_up"]].mean()
        cs.to_csv(out / "damped_churn.csv")
        print(cs.round(3).to_string())
    try:
        gr = gray_rows(results)
    except Exception as e:  # gray_failure's helper may differ; the load and churn parts still stand
        print("gray comparison skipped:", e)
        gr = pd.DataFrame()
    if not gr.empty:
        gs = gr.groupby("policy").mean(numeric_only=True)
        gs.to_csv(out / "damped_gray.csv")
        print(gs.round(3).to_string())
    pd.DataFrame([{"policy": p, "capacity_req_s": c} for p, c in cap.items()]).to_csv(out / "damped_capacity.csv",
                                                                                         index=False)


if __name__ == "__main__":
    main()
