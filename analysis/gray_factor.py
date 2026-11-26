"""Gray failure at 2x and 8x slower, next to the 4x runs of the main study.

    python analysis/gray_factor.py results figures/ext2

The 2x and 8x runs (results/ext2_gray_x2, _x8) are one run per policy; the
4x column comes from figures/gray_summary.csv (all trials of the main study).
"""

import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from gray_failure import one  # noqa: E402

COLS = ("p99_after", "failed_after", "share_after", "p99_homed_after")


def main():
    results, out = Path(sys.argv[1]), Path(sys.argv[2])
    rows = []
    for f in (2, 8):
        for d in sorted((results / f"ext2_gray_x{f}").glob("*_t1")):
            r = one(d)
            rows.append({"factor": f"{f}x", "policy": d.name[:-3], **{k: r[k] for k in COLS}})
    g4 = pd.read_csv(out.parent / "gray_summary.csv", index_col=0)
    for p in sorted({r["policy"] for r in rows}):
        if p in g4.index:
            rows.append({"factor": "4x (frozen)", "policy": p, **{k: g4.loc[p, k] for k in COLS}})
    df = pd.DataFrame(rows)
    out.mkdir(parents=True, exist_ok=True)
    df.to_csv(out / "gray_factor.csv", index=False)
    print(df.pivot(index="policy", columns="factor", values="p99_after").round(1).to_string())


if __name__ == "__main__":
    main()
