"""Tables and figures for the whole sweep.

    python analysis/plot_sweep.py results/sweep figures            # paper-sized figures
    python analysis/plot_sweep.py results/sweep figures --slides   # bigger, for the deck

Reads every <run>/summary.json (run analyze_run.py first; the sweep script
does), writes sweep_runs.csv (one row per run) and sweep_cells.csv (mean and
standard deviation over trials per policy/alpha/churn), and draws:

    p99_by_alpha     tail latency vs skew, no churn
    jain_by_alpha    fairness vs skew, no churn
    tradeoff         balance (Jain) against tail latency, alpha 1.0, no churn
    p99_by_churn     tail latency vs churn rate, alpha 1.0
    remap            clients remapped per backend failure, split into forced and needless
    cdf              latency CDF, alpha 1.0, no churn, trial 1
    timeline         cache hit rate around churn events, hash vs consistent
"""

import argparse
import json
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

POLICIES = ["roundrobin", "hash", "leastloaded", "p2c", "consistent", "bounded", "sticky"]
LABELS = {
    "roundrobin": "Round robin",
    "hash": "Mod-N hash",
    "leastloaded": "Least-loaded",
    "p2c": "P2C",
    "consistent": "Consistent",
    "bounded": "Bounded CH",
    "sticky": "Sticky bounded",
    "sticky2c": "Sticky 2-choice",
    "latency": "Latency P2C",
    "maglev": "Maglev",
    "stickylat": "Sticky latency-aware",
}
# Fixed categorical order, one colour per policy everywhere. Markers and
# hatches carry identity too, so the figures survive grayscale printing.
COLORS = {
    "roundrobin": "#2a78d6",
    "hash": "#eb6834",
    "leastloaded": "#1baf7a",
    "consistent": "#eda100",
    "bounded": "#e87ba4",
    "sticky": "#008300",
    "p2c": "#6250d6",
    "latency": "#c98500",
    "stickylat": "#e34948",
    "sticky2c": "#0ca30c",
    "maglev": "#1c5cab",
}
MARKERS = {"roundrobin": "o", "hash": "s", "leastloaded": "^", "consistent": "D", "bounded": "v", "sticky": "P", "p2c": "X", "latency": "*", "sticky2c": "h", "maglev": "d", "stickylat": "p"}
HATCHES = {"roundrobin": "", "hash": "////", "leastloaded": "....", "consistent": "\\\\\\\\", "bounded": "xx", "sticky": "++", "p2c": "oo", "latency": "--", "sticky2c": "||", "maglev": "\\\\..", "stickylat": "++.."}
CHURN_LABELS = {0: "no churn", 15: "every 15 s", 5: "every 5 s"}

INK = "#0b0b0b"
INK2 = "#52514e"
GRID = "#e4e3df"


def style(slides):
    size = 13 if slides else 7.5
    plt.rcParams.update({
        "font.size": size,
        "axes.titlesize": size,
        "axes.labelsize": size,
        "legend.fontsize": size - 1,
        "xtick.labelsize": size - 1,
        "ytick.labelsize": size - 1,
        "axes.edgecolor": INK2,
        "axes.labelcolor": INK,
        "xtick.color": INK2,
        "ytick.color": INK2,
        "axes.spines.top": False,
        "axes.spines.right": False,
        "axes.grid": True,
        "axes.axisbelow": True,
        "grid.color": GRID,
        "grid.linewidth": 0.6,
        "legend.frameon": False,
        "pdf.fonttype": 42,  # embed TrueType fonts (the paper template asks for embedded fonts)
        "ps.fonttype": 42,
        "savefig.bbox": "tight",
        "savefig.pad_inches": 0.02,
    })


def figsize(slides, wide=False):
    if slides:
        return (11, 5.2) if wide else (8, 4.6)
    return (7.0, 2.3) if wide else (3.35, 2.1)


def load(sweep_dir):
    rows = []
    for f in sorted(Path(sweep_dir).glob("*/summary.json")):
        s = json.loads(f.read_text())
        name = f.parent.name  # a1.0_c5_hash_t2
        a, c, policy, t = name.split("_")
        row = {k: v for k, v in s.items() if not isinstance(v, (dict, list))}
        row.update(alpha=float(a[1:]), churn=int(c[1:]), policy=policy, trial=int(t[1:]), dir=str(f.parent))
        row["failed"] = row["timeout"] + row["reset"] + row["error"]
        rows.append(row)
    return pd.DataFrame(rows)


def cells(df):
    metrics = ["p50_ms", "p95_ms", "p99_ms", "p999_ms", "mean_ms", "jain_mean", "jain_min", "max_share",
               "hit_rate", "failed", "failed_per_event", "remap_on_down", "remap_on_up",
               "needless_remap_on_down", "hit_rate_after_event"]
    g = df.groupby(["policy", "alpha", "churn"])[metrics]
    out = g.mean().join(g.std(), suffixes=("", "_std"))
    out["trials"] = df.groupby(["policy", "alpha", "churn"]).size()
    return out.reset_index()


def plain_log_ticks(axis):
    axis.set_major_formatter(matplotlib.ticker.FuncFormatter(lambda v, _: f"{v:g}"))
    axis.set_minor_formatter(matplotlib.ticker.NullFormatter())


def save(fig, out_dir, name):
    fig.savefig(out_dir / f"{name}.pdf")
    fig.savefig(out_dir / f"{name}.png", dpi=200)
    plt.close(fig)


def grouped_bars(ax, groups, data, ylabel, log=False):
    """data[policy] = (means, stds) aligned with groups."""
    present = [p for p in POLICIES if p in data]
    n = len(present)
    width = 0.8 / n
    x = np.arange(len(groups))
    for i, p in enumerate(present):
        means, stds = data[p]
        ax.bar(x + (i - (n - 1) / 2) * width, means, width * 0.92, yerr=stds,
               color=COLORS[p], hatch=HATCHES[p], edgecolor="white", linewidth=0.6,
               error_kw={"elinewidth": 0.8, "ecolor": INK2, "capsize": 1.5},
               label=LABELS[p])
    ax.set_xticks(x, groups)
    ax.set_ylabel(ylabel)
    ax.grid(axis="x", visible=False)
    if log:
        ax.set_yscale("log")


def by(cell, policy, key, col):
    """Mean and std of col for one policy across the values of key."""
    sub = cell[cell.policy == policy].set_index(key).sort_index()
    return sub[col].to_numpy(), sub[col + "_std"].fillna(0).to_numpy()


def plot_vs_alpha(cell, out_dir, slides, col, ylabel, name, log=False, ylim=None):
    c = cell[cell.churn == 0]
    alphas = sorted(c.alpha.unique())
    if not alphas:
        return
    fig, ax = plt.subplots(figsize=figsize(slides))
    data = {p: by(c, p, "alpha", col) for p in POLICIES if (c.policy == p).sum() == len(alphas)}
    grouped_bars(ax, [f"α = {a:g}" for a in alphas], data, ylabel, log)
    if ylim:
        ax.set_ylim(*ylim)
    ax.legend(ncol=3 if not slides else 6, loc="upper center", bbox_to_anchor=(0.5, 1.25 if not slides else 1.12))
    save(fig, out_dir, name)


def plot_vs_churn(cell, out_dir, slides, col, ylabel, name, alpha=1.0, log=False):
    c = cell[cell.alpha == alpha]
    churns = [x for x in (0, 15, 5) if x in set(c.churn)]
    if not churns:
        return
    fig, ax = plt.subplots(figsize=figsize(slides))
    data = {}
    for p in POLICIES:
        sub = c[c.policy == p].set_index("churn")
        if set(churns) <= set(sub.index):
            data[p] = (sub.loc[churns, col].to_numpy(), sub.loc[churns, col + "_std"].fillna(0).to_numpy())
    grouped_bars(ax, [CHURN_LABELS[x] for x in churns], data, ylabel, log)
    ax.legend(ncol=3 if not slides else 6, loc="upper center", bbox_to_anchor=(0.5, 1.25 if not slides else 1.12))
    save(fig, out_dir, name)


def plot_tradeoff(df, out_dir, slides, alpha=1.0):
    d = df[(df.alpha == alpha) & (df.churn == 0)]
    if d.empty:
        return
    fig, ax = plt.subplots(figsize=figsize(slides))
    for p in POLICIES:
        s = d[d.policy == p]
        if s.empty:
            continue
        ax.errorbar(s.jain_mean.mean(), s.p99_ms.mean(), xerr=s.jain_mean.std(), yerr=s.p99_ms.std(),
                    fmt=MARKERS[p], color=COLORS[p], ms=8 if slides else 5, mec="white", mew=0.8,
                    elinewidth=0.8, ecolor=INK2, label=LABELS[p])
        ax.annotate(f"{LABELS[p]}\nhit {s.hit_rate.mean():.0%}", (s.jain_mean.mean(), s.p99_ms.mean()),
                    xytext=(6, 2), textcoords="offset points", color=INK, fontsize=plt.rcParams["font.size"] - 1.5)
    ax.set_yscale("log")
    plain_log_ticks(ax.yaxis)
    ax.set_xlabel("Jain's fairness index (1 = perfectly even)")
    ax.set_ylabel("p99 latency (ms, log)")
    ax.set_title(f"Balance vs tail latency (α = {alpha:g}, no churn)", loc="left", color=INK)
    save(fig, out_dir, "tradeoff")


def plot_remap(df, out_dir, slides):
    d = df[df.churn > 0]
    if d.empty:
        return
    present = [p for p in POLICIES if p in set(d.policy)]
    forced = [(d[d.policy == p].remap_on_down - d[d.policy == p].needless_remap_on_down).mean() for p in present]
    needless = [d[d.policy == p].needless_remap_on_down.mean() for p in present]
    fig, ax = plt.subplots(figsize=figsize(slides))
    x = np.arange(len(present))
    ax.bar(x, forced, 0.6, color=[COLORS[p] for p in present], edgecolor="white", linewidth=0.6,
           label="had to move (their backend failed)")
    ax.bar(x, needless, 0.6, bottom=forced, color="white", edgecolor=[COLORS[p] for p in present],
           hatch="////", linewidth=1.0, label="moved needlessly (backend still up)")
    for i, (f, n) in enumerate(zip(forced, needless)):
        ax.text(i, f + n + 0.02, f"{f + n:.0%}", ha="center", va="bottom", color=INK,
                fontsize=plt.rcParams["font.size"] - 1)
    ax.set_xticks(x, [LABELS[p] for p in present])
    ax.set_ylim(0, 1.05)
    ax.yaxis.set_major_formatter(matplotlib.ticker.PercentFormatter(1.0))
    ax.set_ylabel("clients remapped per failure")
    ax.grid(axis="x", visible=False)
    ax.legend(loc="upper center", bbox_to_anchor=(0.5, 1.28 if not slides else 1.15), ncol=1 if not slides else 2)
    save(fig, out_dir, "remap")


def plot_cdf(df, out_dir, slides, alpha=1.0):
    d = df[(df.alpha == alpha) & (df.churn == 0) & (df.trial == 1)]
    if d.empty:
        return
    fig, ax = plt.subplots(figsize=figsize(slides))
    for p in POLICIES:
        s = d[d.policy == p]
        if s.empty:
            continue
        gen = pd.read_csv(Path(s.iloc[0].dir) / "gen.csv", usecols=["ts_unix_ms", "latency_ms", "outcome"])
        gen = gen[(gen.outcome == "ok") & (gen.ts_unix_ms >= gen.ts_unix_ms.min() + 2000)]
        lat = np.sort(gen.latency_ms.to_numpy())
        y = np.arange(1, len(lat) + 1) / len(lat)
        ax.plot(lat, y, color=COLORS[p], lw=1.6 if slides else 1.1, label=LABELS[p])
        i = int(0.99 * (len(lat) - 1))
        ax.plot(lat[i], y[i], MARKERS[p], color=COLORS[p], ms=7 if slides else 4, mec="white", mew=0.6)
    ax.set_xscale("log")
    plain_log_ticks(ax.xaxis)
    ax.axhline(0.99, color=INK2, lw=0.6, ls=":")
    ax.text(ax.get_xlim()[0] * 1.1, 0.985, "p99", va="top", color=INK2, fontsize=plt.rcParams["font.size"] - 1.5)
    ax.set_xlabel("latency (ms, log)")
    ax.set_ylabel("fraction of requests")
    ax.legend(loc="lower right")
    save(fig, out_dir, "cdf")


def plot_timeline(df, out_dir, slides, alpha=1.0, churn=5, bin_ms=250):
    d = df[(df.alpha == alpha) & (df.churn == churn) & (df.trial == 1)]
    picks = [p for p in ("hash", "consistent", "sticky") if p in set(d.policy)]
    if not picks:
        return
    fig, ax = plt.subplots(figsize=figsize(slides, wide=True))
    events = None
    for p in picks:
        run = Path(d[d.policy == p].iloc[0].dir)
        gen = pd.read_csv(run / "gen.csv", usecols=["ts_unix_ms", "outcome", "cache"])
        t0 = gen.ts_unix_ms.min()
        ok = gen[gen.outcome == "ok"].copy()
        ok["bin"] = ((ok.ts_unix_ms - t0) // bin_ms) * bin_ms / 1000
        hit = ok.groupby("bin").cache.apply(lambda c: (c == "hit").mean())
        ax.plot(hit.index, hit.to_numpy(), color=COLORS[p], lw=1.6 if slides else 1.0, label=LABELS[p])
        if events is None and (run / "lb_events.csv").exists():
            ev = pd.read_csv(run / "lb_events.csv")
            events = [((e.ts_unix_ms - t0) / 1000, e.state, e.backend) for e in ev.itertuples()]
    for t, state, b in events or []:
        ax.axvline(t, color=INK2, lw=0.6, ls="--" if state == "down" else ":")
        ax.text(t, 1.005, f"{b.replace('backend-', 'b')} {state}", rotation=90, va="bottom", ha="center",
                color=INK2, fontsize=plt.rcParams["font.size"] - 2.5)
    ax.yaxis.set_major_formatter(matplotlib.ticker.PercentFormatter(1.0))
    ax.set_ylim(top=1.0)
    ax.set_xlabel(f"time into run (s), {bin_ms} ms bins")
    ax.set_ylabel("cache hit rate")
    ax.legend(loc="lower left", ncol=len(picks))
    save(fig, out_dir, "timeline")


def markdown_table(cell, alpha, churn):
    c = cell[(cell.alpha == alpha) & (cell.churn == churn)].set_index("policy")
    lines = ["| Policy | p50 | p95 | p99 | Jain | Max share | Hit rate | Failed/run | Remap/fail | Needless |",
             "|---|---|---|---|---|---|---|---|---|---|"]
    for p in POLICIES:
        if p not in c.index:
            continue
        r = c.loc[p]

        def pm(col, fmt):
            s = r[col + "_std"] if col + "_std" in r else np.nan
            return f"{r[col]:{fmt}}" + (f" ± {s:{fmt}}" if s == s and r.trials > 1 else "")

        remap = "–" if churn == 0 else f"{r.remap_on_down:.0%}"
        needless = "–" if churn == 0 else f"{r.needless_remap_on_down:.0%}"
        lines.append(f"| {LABELS[p]} | {pm('p50_ms', '.2f')} | {pm('p95_ms', '.2f')} | {pm('p99_ms', '.1f')} | "
                     f"{pm('jain_mean', '.3f')} | {r.max_share:.1%} | {r.hit_rate:.1%} | {r.failed:.1f} | "
                     f"{remap} | {needless} |")
    return "\n".join(lines)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("sweep_dir")
    ap.add_argument("out_dir")
    ap.add_argument("--slides", action="store_true", help="bigger fonts and figures for slides")
    args = ap.parse_args()

    out = Path(args.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    style(args.slides)

    df = load(args.sweep_dir)
    if df.empty:
        raise SystemExit("no summary.json files found")
    cell = cells(df)
    df.drop(columns=["dir"]).to_csv(out / "sweep_runs.csv", index=False)
    cell.to_csv(out / "sweep_cells.csv", index=False)

    plot_vs_alpha(cell, out, args.slides, "p99_ms", "p99 latency (ms)", "p99_by_alpha")
    plot_vs_alpha(cell, out, args.slides, "jain_mean", "Jain's fairness index", "jain_by_alpha", ylim=(0.7, 1.01))
    plot_vs_alpha(cell, out, args.slides, "hit_rate", "cache hit rate", "hit_by_alpha", ylim=(0, 1.05))
    plot_vs_churn(cell, out, args.slides, "p99_ms", "p99 latency (ms)", "p99_by_churn")
    plot_tradeoff(df, out, args.slides)
    plot_remap(df, out, args.slides)
    plot_cdf(df, out, args.slides)
    plot_timeline(df, out, args.slides)

    with open(out / "tables.md", "w") as f:
        f.write(f"{len(df)} runs\n")
        for a in sorted(cell.alpha.unique()):
            for c in (0, 15, 5):
                if ((cell.alpha == a) & (cell.churn == c)).any():
                    f.write(f"\n### alpha {a:g}, churn {CHURN_LABELS[c]}\n\n{markdown_table(cell, a, c)}\n")
    print(f"{len(df)} runs -> {out}")


if __name__ == "__main__":
    main()
