"""Metrics for one run folder (what scripts/run_experiment.sh leaves behind).

    python analysis/analyze_run.py results/sweep/<run>      # prints, writes summary.json

Everything is computed from the client's view (gen.csv) plus the load
balancer's pool events (lb_events.csv):

- latency percentiles of successful requests, after a short warm-up
- outcomes: ok / timeout / reset / error
- load share per backend and Jain's fairness index, per 1 s window over
  the backends that were up for that whole window, then averaged
- cache hit rate
- per churn event: failed requests around it, the fraction of clients that
  ended up on a different backend, and how many of those moved even though
  their old backend was still healthy
"""

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

WARMUP_MS = 2000      # ignore the first two seconds
WINDOW_MS = 1000      # Jain's index window
EVENT_BEFORE_MS = 3000
EVENT_SETTLE_MS = 500  # give the LB's health check time to notice
EVENT_AFTER_MS = 3000
FAIL_WINDOW_MS = (-500, 1500)


def jain(x):
    x = np.asarray(x, dtype=float)
    if len(x) == 0 or x.sum() == 0:
        return np.nan
    return x.sum() ** 2 / (len(x) * (x ** 2).sum())


def load_run(run_dir):
    run_dir = Path(run_dir)
    gen = pd.read_csv(run_dir / "gen.csv")
    events = pd.DataFrame(columns=["ts_unix_ms", "backend", "state", "healthy"])
    if (run_dir / "lb_events.csv").exists():
        events = pd.read_csv(run_dir / "lb_events.csv")
    return gen, events


def backend_ids(gen):
    ids = gen.loc[gen.outcome == "ok", "backend"].dropna().unique()
    return sorted(ids, key=lambda s: int(s.split("-")[-1]))


def up_intervals(events, ids, t0, t1):
    """For each backend, the list of [start, end) times it was up."""
    spans = {}
    for b in ids:
        ev = events[events.backend == b].sort_values("ts_unix_ms")
        up, since, out = True, t0, []
        for _, e in ev.iterrows():
            if e.state == "down" and up:
                out.append((since, e.ts_unix_ms))
                up = False
            elif e.state == "up" and not up:
                since, up = e.ts_unix_ms, True
        if up:
            out.append((since, t1))
        spans[b] = out
    return spans


def up_for_whole(spans, b, start, end):
    return any(s <= start and end <= e for s, e in spans[b])


def churn_metrics(gen, events, ids, spans):
    ok = gen[gen.outcome == "ok"]
    downs = events[events.state == "down"].sort_values("ts_unix_ms")
    rows = []
    for _, e in events.sort_values("ts_unix_ms").iterrows():
        t = e.ts_unix_ms
        before = ok[(ok.ts_unix_ms >= t - EVENT_BEFORE_MS) & (ok.ts_unix_ms < t)]
        after = ok[(ok.ts_unix_ms > t + EVENT_SETTLE_MS) & (ok.ts_unix_ms <= t + EVENT_AFTER_MS)]
        last = before.sort_values("ts_unix_ms").groupby("client_ip").backend.last()
        first = after.sort_values("ts_unix_ms").groupby("client_ip").backend.first()
        both = last.index.intersection(first.index)
        moved = (last[both] != first[both])
        # "needless" moves: the client's old backend is still up after the event
        old_still_up = last[both].map(lambda b: up_for_whole(spans, b, t, t + EVENT_AFTER_MS))
        needless = moved & old_still_up

        win = gen[(gen.ts_unix_ms >= t + FAIL_WINDOW_MS[0]) & (gen.ts_unix_ms < t + FAIL_WINDOW_MS[1])]
        conn = win[win.proto != "udp"]
        hit_after = after.cache.eq("hit").mean() if len(after) else np.nan

        rows.append({
            "ts_unix_ms": int(t),
            "backend": e.backend,
            "state": e.state,
            "clients_seen": int(len(both)),
            "remap_fraction": float(moved.mean()) if len(both) else np.nan,
            "needless_remap_fraction": float(needless.mean()) if len(both) else np.nan,
            "resets": int((conn.outcome == "reset").sum()),
            "timeouts": int((win.outcome == "timeout").sum()),
            "errors": int((win.outcome == "error").sum()),
            "hit_rate_after": float(hit_after),
        })
    return rows


def analyze(run_dir):
    gen, events = load_run(run_dir)
    t0 = gen.ts_unix_ms.min()
    t1 = gen.ts_unix_ms.max()
    ids = backend_ids(gen)
    spans = up_intervals(events, ids, t0, t1 + 1)

    steady = gen[gen.ts_unix_ms >= t0 + WARMUP_MS]
    ok = steady[steady.outcome == "ok"]
    lat = ok.latency_ms.to_numpy()

    # per-window fairness over backends that were up for the whole window
    ok_all = gen[gen.outcome == "ok"]
    jains = []
    for start in range(int(t0 + WARMUP_MS), int(t1) - WINDOW_MS + 1, WINDOW_MS):
        end = start + WINDOW_MS
        live = [b for b in ids if up_for_whole(spans, b, start, end)]
        if len(live) < 2:
            continue
        w = ok_all[(ok_all.ts_unix_ms >= start) & (ok_all.ts_unix_ms < end)]
        counts = w.backend.value_counts().reindex(live, fill_value=0)
        jains.append(jain(counts.to_numpy()))

    share = ok.backend.value_counts(normalize=True).reindex(ids, fill_value=0)
    outcomes = steady.outcome.value_counts().to_dict()
    churn = churn_metrics(gen, events, ids, spans)
    downs = [c for c in churn if c["state"] == "down"]
    ups = [c for c in churn if c["state"] == "up"]

    def mean_of(rows, key):
        vals = [r[key] for r in rows if r[key] == r[key]]  # skip NaN
        return float(np.mean(vals)) if vals else None

    cfg_text = (Path(run_dir) / "config.yaml").read_text() if (Path(run_dir) / "config.yaml").exists() else ""

    summary = {
        "run": Path(run_dir).name,
        "requests": int(len(steady)),
        "duration_s": round((t1 - t0) / 1000, 1),
        "ok": int(outcomes.get("ok", 0)),
        "timeout": int(outcomes.get("timeout", 0)),
        "reset": int(outcomes.get("reset", 0)),
        "error": int(outcomes.get("error", 0)),
        "p50_ms": float(np.percentile(lat, 50)),
        "p95_ms": float(np.percentile(lat, 95)),
        "p99_ms": float(np.percentile(lat, 99)),
        "p999_ms": float(np.percentile(lat, 99.9)),
        "mean_ms": float(lat.mean()),
        "hit_rate": float(ok.cache.eq("hit").mean()),
        "jain_mean": float(np.nanmean(jains)) if jains else None,
        "jain_min": float(np.nanmin(jains)) if jains else None,
        "max_share": float(share.max()),
        "share": {b: round(float(v), 4) for b, v in share.items()},
        "churn_events": len(churn),
        "down_events": len(downs),
        "resets_per_down": mean_of(downs, "resets"),
        "failed_per_event": float(np.mean([c["resets"] + c["timeouts"] + c["errors"] for c in churn])) if churn else None,
        "remap_on_down": mean_of(downs, "remap_fraction"),
        "remap_on_up": mean_of(ups, "remap_fraction"),
        "needless_remap_on_down": mean_of(downs, "needless_remap_fraction"),
        "hit_rate_after_event": mean_of(churn, "hit_rate_after"),
        "events": churn,
    }
    for line in cfg_text.splitlines():
        s = line.strip()
        for key in ("policy", "zipf_alpha", "rate_per_region"):
            if s.startswith(key + ":"):
                summary.setdefault("config", {})[key] = s.split(":", 1)[1].split("#")[0].strip()
    return summary


def main():
    for run_dir in sys.argv[1:]:
        s = analyze(run_dir)
        (Path(run_dir) / "summary.json").write_text(json.dumps(s, indent=2))
        print(f"{s['run']}: {s['requests']} req | ok {s['ok']} reset {s['reset']} timeout {s['timeout']} error {s['error']}")
        print(f"  latency p50 {s['p50_ms']:.2f}  p95 {s['p95_ms']:.2f}  p99 {s['p99_ms']:.2f}  p99.9 {s['p999_ms']:.2f} ms")
        print(f"  Jain {s['jain_mean']:.3f} (min {s['jain_min']:.3f})  max share {s['max_share']:.3f}  hit rate {s['hit_rate']:.3f}")
        if s["churn_events"]:
            print(f"  churn: {s['churn_events']} events, resets/down {s['resets_per_down']}, "
                  f"remap on down {s['remap_on_down']}, needless {s['needless_remap_on_down']}")


if __name__ == "__main__":
    main()
