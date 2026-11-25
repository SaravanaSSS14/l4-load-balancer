"""What does one backend failure (or recovery) cost, and does it match theory?

    python analysis/churn_cost.py results/sweep figures

For every pool change in every churn run:

- extra misses: cache misses in the 3 s after the change, minus what the
  pre-change hit rate would have given for the same number of requests;
- recovery time: from the change until the hit rate (250 ms bins) is back
  within 3 points of its pre-change level and stays there for a second;
- failed requests in the 2 s around the change.

It also predicts the remap fraction exactly: the LB's hash (FNV-1a + splitmix64)
is reimplemented here and applied to the real 80 client addresses, for each
backend the churn script actually stopped, under mod-N hashing and under the
ring. Measured vs predicted goes into churn_theory.csv.
"""

import sys
from bisect import bisect_left
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from plot_sweep import COLORS, HATCHES, LABELS, POLICIES, save, style  # noqa: E402

import matplotlib.pyplot as plt  # noqa: E402

BIN_MS = 250
BEFORE_MS = 3000
AFTER_MS = 3000
HORIZON_MS = 8000
TOL = 0.03
M64 = (1 << 64) - 1

# ---- exact remap prediction ------------------------------------------------


def hash64(s):
    h = 14695981039346656037
    for byte in s.encode():
        h ^= byte
        h = (h * 1099511628211) & M64
    h ^= h >> 30
    h = (h * 0xBF58476D1CE4E5B9) & M64
    h ^= h >> 27
    h = (h * 0x94D049BB133111EB) & M64
    h ^= h >> 31
    return h


CLIENTS = [f"10.10.{r}.{i}" for r in range(1, 5) for i in range(1, 21)]
BACKENDS = [f"backend-{i}" for i in range(1, 6)]


def modn(healthy, ip):
    return healthy[hash64(ip) % len(healthy)]


def ring(healthy, vnodes=100):
    pts = sorted((hash64(f"{b}#{i}"), b) for b in healthy for i in range(vnodes))
    keys = [p[0] for p in pts]

    def pick(ip):
        i = bisect_left(keys, hash64(ip))
        return pts[i % len(pts)][1]
    return pick


def maglev(healthy, size=65537):
    """Python version of the LB's Maglev table (internal/balancer/policies.go)."""
    m, n = size, len(healthy)
    offset = [hash64(b + "#offset") % m for b in healthy]
    skip = [hash64(b + "#skip") % (m - 1) + 1 for b in healthy]
    nxt = [0] * n
    table = [None] * m
    filled = 0
    while filled < m:
        for i, b in enumerate(healthy):
            c = (offset[i] + nxt[i] * skip[i]) % m
            while table[c] is not None:
                nxt[i] += 1
                c = (offset[i] + nxt[i] * skip[i]) % m
            table[c] = b
            nxt[i] += 1
            filled += 1
            if filled == m:
                break
    return lambda ip: table[hash64(ip) % m]


def predicted_remap(victim, backends=BACKENDS):
    """Fraction of the 80 clients that move when victim fails, per policy.
    backends is the pool before the failure, sorted the way the LB sorts it."""
    backends = sorted(backends)
    after = [b for b in backends if b != victim]
    out = {}
    out["hash"] = np.mean([modn(backends, c) != modn(after, c) for c in CLIENTS])
    before, now = ring(backends), ring(after)
    out["consistent"] = np.mean([before(c) != now(c) for c in CLIENTS])
    before, now = maglev(backends), maglev(after)
    out["maglev"] = np.mean([before(c) != now(c) for c in CLIENTS])
    return out


# ---- measured cost per event ----------------------------------------------


def event_costs(run_dir):
    run_dir = Path(run_dir)
    ev_path = run_dir / "lb_events.csv"
    if not ev_path.exists():
        return []
    events = pd.read_csv(ev_path)
    gen = pd.read_csv(run_dir / "gen.csv", usecols=["ts_unix_ms", "outcome", "cache", "proto"])
    ok = gen[gen.outcome == "ok"]
    rows = []
    for e in events.itertuples():
        t = e.ts_unix_ms
        before = ok[(ok.ts_unix_ms >= t - BEFORE_MS) & (ok.ts_unix_ms < t)]
        if len(before) < 100:
            continue
        base = (before.cache == "hit").mean()
        after = ok[(ok.ts_unix_ms >= t) & (ok.ts_unix_ms < t + AFTER_MS)]
        extra = (after.cache == "miss").sum() - (1 - base) * len(after)

        win = ok[(ok.ts_unix_ms >= t) & (ok.ts_unix_ms < t + HORIZON_MS)].copy()
        win["bin"] = (win.ts_unix_ms - t) // BIN_MS
        hit = win.groupby("bin").cache.apply(lambda c: (c == "hit").mean())
        good = (hit >= base - TOL).reindex(range(HORIZON_MS // BIN_MS), fill_value=False).to_numpy()
        need = 1000 // BIN_MS
        rec = HORIZON_MS
        for i in range(len(good) - need + 1):
            if good[i:i + need].all():
                rec = i * BIN_MS
                break
        failed = gen[(gen.ts_unix_ms >= t - 500) & (gen.ts_unix_ms < t + 1500) & (gen.outcome != "ok")]
        rows.append({"run": run_dir.name, "ts": t, "backend": e.backend, "state": e.state,
                     "base_hit": base, "extra_misses": max(extra, 0.0), "recovery_ms": rec,
                     "failed": len(failed)})
    return rows


def main():
    sweep_dir, out_dir = Path(sys.argv[1]), Path(sys.argv[2])
    out_dir.mkdir(parents=True, exist_ok=True)

    rows = []
    for d in sorted(sweep_dir.glob("a*_c[1-9]*_*")):
        _, c, policy, trial = d.name.split("_")
        for r in event_costs(d):
            r.update(policy=policy, churn=int(c[1:]), alpha=float(d.name.split("_")[0][1:]))
            rows.append(r)
    ev = pd.DataFrame(rows)
    ev.to_csv(out_dir / "churn_events.csv", index=False)

    print(f"{len(ev)} pool changes\n")
    print(f"{'policy':<14}{'state':>6}{'extra misses':>14}{'recovery ms':>13}{'failed':>8}")
    summ = []
    for p in POLICIES:
        for st in ("down", "up"):
            s = ev[(ev.policy == p) & (ev.state == st)]
            if s.empty:
                continue
            summ.append({"policy": p, "state": st, "events": len(s),
                         "extra_misses": s.extra_misses.mean(), "extra_misses_std": s.extra_misses.std(),
                         "recovery_ms": s.recovery_ms.median(), "failed": s.failed.mean()})
            print(f"{p:<14}{st:>6}{s.extra_misses.mean():>14.0f}{s.recovery_ms.median():>13.0f}{s.failed.mean():>8.1f}")
    summ = pd.DataFrame(summ)
    summ.to_csv(out_dir / "churn_cost.csv", index=False)

    # theory vs measured remap on failures
    import json
    victims = ev[ev.state == "down"].backend.value_counts(normalize=True)
    pred = {"hash": 0.0, "consistent": 0.0, "maglev": 0.0}
    for v, w in victims.items():
        pr = predicted_remap(v)
        for k in pred:
            pred[k] += w * pr[k]
    meas = {}
    for p in ("hash", "consistent", "maglev"):
        vals = []
        for f in sweep_dir.glob(f"a*_c[1-9]*_{p}_*/summary.json"):
            s = json.loads(f.read_text())
            if s.get("remap_on_down") is not None:
                vals.append(s["remap_on_down"])
        meas[p] = (np.mean(vals), np.std(vals)) if vals else (np.nan, np.nan)
    th = pd.DataFrame([{"policy": p, "predicted": pred[p], "measured": meas[p][0], "measured_std": meas[p][1]}
                       for p in pred])
    th.to_csv(out_dir / "churn_theory.csv", index=False)
    print("\nremap on failure, predicted from the real hash vs measured:")
    print(th.to_string(index=False, float_format=lambda x: f"{x:.3f}"))

    # figure: extra misses per failure / recovery, by policy
    for slides in (False, True):
        style(slides)
        fig, ax = plt.subplots(figsize=(8, 4.6) if slides else (3.35, 2.1))
        present = [p for p in POLICIES if ((summ.policy == p) & (summ.state == "down")).any()]
        x = np.arange(len(present))
        w = 0.38
        for j, st in enumerate(("down", "up")):
            vals = [float(summ[(summ.policy == p) & (summ.state == st)].extra_misses.mean()) for p in present]
            errs = [float(summ[(summ.policy == p) & (summ.state == st)].extra_misses_std.mean()) for p in present]
            ax.bar(x + (j - 0.5) * w, vals, w * 0.92, yerr=errs,
                   color=[COLORS[p] for p in present] if st == "down" else "white",
                   edgecolor=[COLORS[p] for p in present], hatch="" if st == "down" else "////",
                   linewidth=0.8, error_kw={"elinewidth": 0.7, "ecolor": "#52514e", "capsize": 1.5},
                   label="backend fails" if st == "down" else "backend returns")
        ax.set_xticks(x, [LABELS[p] for p in present], rotation=0 if slides else 30, ha="center" if slides else "right")
        ax.set_ylabel("extra cache misses per event")
        ax.grid(axis="x", visible=False)
        ax.legend(loc="upper right")
        target = out_dir / "slides" if slides else out_dir
        target.mkdir(parents=True, exist_ok=True)
        save(fig, target, "churn_cost")


if __name__ == "__main__":
    main()
