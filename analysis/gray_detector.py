"""Can the load balancer spot a slow-but-healthy backend from what it sees itself?

    python analysis/gray_detector.py results figures/ext2

A gray failure passes health checks, so the only evidence is in the data
path: requests to that backend take longer, and load-aware policies send it
fewer. We build, for every backend and every second, features the LB could
compute from its own connections, all *relative to the other backends* so
nothing depends on which backend it is:

    lat50, lat90   the backend's median / 90th-percentile connection time over
                   the last 3 s, divided by the median of the other backends'
    share          its share of requests over the last 3 s times N (1 = fair)

Labels come from our own fault injection: in the gray-failure runs backend-3
is slow from 15 s on (positive); every other backend-second, and every
backend-second of normal runs (alpha 1.0 and 1.4, no churn) is negative. The
1.4 runs matter: under heavy skew a hashing policy has a genuinely busy
backend that is *not* failing.

Three detectors, all evaluated on runs they were not trained on:
  rule      lat50 >= 2 (what an outlier-ejection threshold would do)
  logistic  logistic regression on the three features (log-scaled)
  boosted   gradient-boosted trees on the same features
Tests: (a) leave one policy out: train on ten policies, test on the eleventh;
(b) train on the 4x runs, test on the 2x and 8x runs (results/ext2_gray_x*),
which the detector has never seen. Detection delay is the time from the
slowdown to the first two consecutive positive seconds.
"""

import sys
from pathlib import Path

import numpy as np
import pandas as pd

WARMUP_S = 2
ONSET_S = 15          # SLOW_AFTER in the runs
SPAN_S = 3            # look-back window, seconds
SLOW = "backend-3"


def features(run_dir, gray):
    g = pd.read_csv(run_dir / "gen.csv", usecols=["ts_unix_ms", "latency_ms", "outcome", "backend"])
    t0 = g.ts_unix_ms.min()
    g = g[(g.outcome == "ok") & g.backend.notna()]
    g["sec"] = ((g.ts_unix_ms - t0) // 1000).astype(int)
    backends = sorted(g.backend.unique())
    rows = []
    for s in range(WARMUP_S + SPAN_S, int(g.sec.max()) + 1):
        w = g[(g.sec > s - SPAN_S) & (g.sec <= s)]
        if w.empty:
            continue
        per = w.groupby("backend").latency_ms.agg(p50="median", p90=lambda x: np.percentile(x, 90), n="size")
        per = per.reindex(backends)
        total = per.n.sum()
        for b in backends:
            others = per.drop(index=b)
            ref50, ref90 = others.p50.median(), others.p90.median()
            r = per.loc[b]
            n = 0 if np.isnan(r.n) else r.n
            rows.append({
                "run": run_dir.name, "sec": s, "backend": b,
                "lat50": (r.p50 / ref50) if n and ref50 else np.nan,
                "lat90": (r.p90 / ref90) if n and ref90 else np.nan,
                "share": n / total * len(backends) if total else np.nan,
                "label": int(gray and b == SLOW and s >= ONSET_S),
                "ambiguous": gray and b == SLOW and ONSET_S - 2 <= s < ONSET_S,
            })
    df = pd.DataFrame(rows)
    # an LB that stops sending to a backend keeps its last latency estimate
    df[["lat50", "lat90"]] = df.groupby("backend")[["lat50", "lat90"]].ffill().fillna(1.0)
    return df[~df.ambiguous].drop(columns="ambiguous")


def dataset(results):
    parts = []
    for d in sorted((results / "ext_gray").glob("*_t*")):
        if (d / "gen.csv").exists():
            parts.append(features(d, True).assign(policy=d.name.rsplit("_t", 1)[0], set="gray4", factor=4))
    for f in (2, 8):
        for d in sorted((results / f"ext2_gray_x{f}").glob("*_t*")):
            if (d / "gen.csv").exists():
                parts.append(features(d, True).assign(policy=d.name.rsplit("_t", 1)[0], set=f"gray{f}", factor=f))
    for a in ("1.0", "1.4"):
        for d in sorted((results / "sweep").glob(f"a{a}_c0_*_t[12]")):
            if (d / "gen.csv").exists():
                parts.append(features(d, False).assign(policy=d.name.split("_")[2], set=f"normal{a}", factor=1))
    return pd.concat(parts, ignore_index=True)


def X(df):
    return np.column_stack([np.log(df.lat50.clip(0.05)), np.log(df.lat90.clip(0.05)), df.share.fillna(1.0)])


def models():
    from sklearn.ensemble import HistGradientBoostingClassifier
    from sklearn.linear_model import LogisticRegression
    from sklearn.pipeline import make_pipeline
    from sklearn.preprocessing import StandardScaler
    return {"logistic": lambda: make_pipeline(StandardScaler(), LogisticRegression(class_weight="balanced", max_iter=500)),
            "boosted": lambda: HistGradientBoostingClassifier(max_depth=3, learning_rate=0.1, max_iter=200,
                                                               class_weight="balanced", random_state=0)}


def score(df, pred):
    y = df.label.to_numpy()
    tp = int(((pred == 1) & (y == 1)).sum())
    fp = int(((pred == 1) & (y == 0)).sum())
    fn = int(((pred == 0) & (y == 1)).sum())
    prec = tp / (tp + fp) if tp + fp else np.nan
    rec = tp / (tp + fn) if tp + fn else np.nan
    neg = df[(y == 0)]
    fp_normal = float(pred[(y == 0) & df.set.str.startswith("normal").to_numpy()].mean()) if len(neg) else np.nan
    # delay: first two consecutive positive seconds on backend-3 after the onset, per gray run
    delays = []
    d = df.assign(pred=pred)
    for run, r in d[(d.backend == SLOW) & d.set.str.startswith("gray")].groupby("run"):
        r = r.sort_values("sec")
        r = r[r.sec >= ONSET_S]
        hit = r.pred.to_numpy()
        both = np.flatnonzero(hit[:-1] & hit[1:]) if len(hit) > 1 else []
        delays.append(float(r.sec.iloc[both[0] + 1] - ONSET_S) if len(both) else np.nan)
    det = np.array(delays, float)
    return {"precision": prec, "recall": rec, "false_alarm_rate_normal": fp_normal,
            "detected_runs": f"{int(np.isfinite(det).sum())}/{len(det)}",
            "median_delay_s": float(np.nanmedian(det)) if np.isfinite(det).any() else np.nan}


def main():
    results, out = Path(sys.argv[1]), Path(sys.argv[2])
    out.mkdir(parents=True, exist_ok=True)
    df = dataset(results)
    df.to_csv(out / "gray_detector_features.csv.gz", index=False)
    print(f"{len(df):,} backend-seconds from {df.run.nunique()} runs; {int(df.label.sum()):,} slow")
    rows = []

    # (a) leave one policy out, on the 4x gray runs + normal runs
    base = df[df.set.isin(["gray4", "normal1.0", "normal1.4"])]
    preds = {"rule": np.zeros(len(base), int)}
    for name in models():
        preds[name] = np.zeros(len(base), int)
    preds["rule"] = (base.lat50 >= 2).astype(int).to_numpy()
    for p in sorted(base.policy.unique()):
        tr, te = base.policy != p, base.policy == p
        for name, make in models().items():
            m = make().fit(X(base[tr]), base.label[tr])
            preds[name][te.to_numpy()] = m.predict(X(base[te]))
    for name, pr in preds.items():
        rows.append({"test": "leave one policy out (4x)", "detector": name, **score(base, pr)})

    # (b) trained on 4x, tested on 2x and 8x
    unseen = df[df.set.isin(["gray2", "gray8"])]
    if len(unseen):
        for f in (2, 8):
            te = df[df.set == f"gray{f}"]
            if te.empty:
                continue
            rows.append({"test": f"train 4x, test {f}x", "detector": "rule",
                         **score(te, (te.lat50 >= 2).astype(int).to_numpy())})
            for name, make in models().items():
                m = make().fit(X(base), base.label)
                rows.append({"test": f"train 4x, test {f}x", "detector": name, **score(te, m.predict(X(te)))})

    res = pd.DataFrame(rows)
    res.to_csv(out / "gray_detector.csv", index=False)
    print(res.to_string(index=False, float_format=lambda x: f"{x:.3f}"))


if __name__ == "__main__":
    main()
