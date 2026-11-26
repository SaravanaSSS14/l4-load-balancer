"""The figures of the report, drawn at the size they are printed.

    python analysis/report_figures.py results figures report/figures

Reads the tables that analyze_all.sh has already written to figures/ (and,
for the gray-failure timeline, the raw runs). Column figures are 3.33 in
wide and full-width ones 7 in, so the 8 pt text below is 8 pt on paper.
Policies use the same short names as the text, and every policy has its own
marker as well as its own colour, so the figures still work in grayscale.
"""

import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from plot_sweep import COLORS  # noqa: E402

import matplotlib  # noqa: E402

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

COLORS = dict({"latency": "#c98500", "sticky2c": "#0ca30c", "maglev": "#1c5cab", "stickylat": "#e34948",
               "p2c": "#6a4fd8"}, **COLORS)
SHORT = {"roundrobin": "RR", "hash": "Hash", "leastloaded": "LL", "p2c": "P2C", "latency": "Lat-P2C",
         "consistent": "CH", "maglev": "Maglev", "bounded": "BCH", "sticky": "SBCH", "sticky2c": "SBCH-2",
         "stickylat": "SBCH-L"}
MARK = {"roundrobin": "o", "hash": "s", "leastloaded": "^", "p2c": "v", "latency": "<", "consistent": "D",
        "maglev": "P", "bounded": ">", "sticky": "*", "sticky2c": "X", "stickylat": "h"}
ORDER = ["roundrobin", "leastloaded", "p2c", "latency", "hash", "consistent", "maglev", "bounded", "sticky",
         "sticky2c", "stickylat"]
COL, FULL = 3.33, 7.0
INK, GRID = "#333333", "#e4e3df"
TIMEOUT_MS = 2000

plt.rcParams.update({
    "font.family": "DejaVu Sans", "font.size": 8, "axes.labelsize": 8, "axes.titlesize": 8,
    "xtick.labelsize": 7.5, "ytick.labelsize": 7.5, "legend.fontsize": 7.5, "legend.frameon": False,
    "axes.spines.top": False, "axes.spines.right": False, "axes.edgecolor": INK, "axes.labelcolor": INK,
    "xtick.color": INK, "ytick.color": INK, "axes.grid": True, "grid.color": GRID, "grid.linewidth": 0.6,
    "axes.axisbelow": True, "savefig.bbox": "tight", "savefig.pad_inches": 0.02, "pdf.fonttype": 42,
    "lines.linewidth": 1.4, "lines.markersize": 4.5,
})


def save(fig, out, name):
    fig.savefig(out / f"{name}.pdf")
    fig.savefig(out / f"{name}.png", dpi=220)
    plt.close(fig)


def tradeoff(figs, out):
    c = pd.read_csv(figs / "sweep_cells.csv")
    c = c[(c.alpha == 1.0) & (c.churn == 0)].set_index("policy")
    fig, ax = plt.subplots(figsize=(COL, 2.55))
    for p in ORDER:
        if p in c.index:
            ax.scatter(c.loc[p, "jain_mean"], c.loc[p, "p99_ms"], marker=MARK[p], s=34, color=COLORS[p],
                       edgecolor="white", linewidth=0.5, label=SHORT[p], zorder=3)
    ax.set_yscale("log")
    ax.set_yticks([5, 10, 20, 50])
    ax.set_yticklabels(["5", "10", "20", "50"])
    ax.yaxis.set_minor_formatter(matplotlib.ticker.NullFormatter())
    ax.set_ylim(5, 80)
    ax.set_xlim(0.88, 1.008)
    ax.set_xlabel("Jain's fairness index (1 = perfectly even)")
    ax.set_ylabel("p99 latency (ms, log)")
    # group labels instead of one label per point: the points of a group sit on top of each other
    groups = [(["roundrobin", "leastloaded", "p2c", "latency"], "client-blind\n~38 % cache hits", (-6, 12), "right"),
              (["bounded"], "BCH, 73 % hits", (-6, -2), "right"),
              (["consistent", "sticky", "sticky2c", "stickylat"], "CH and ours\n100 % hits", (6, 10), "left"),
              (["hash", "maglev"], "Hash, Maglev\n100 % hits", (0, 15), "center")]
    for members, text, off, ha in groups:
        m = [p for p in members if p in c.index]
        if not m:
            continue
        x, y = c.loc[m, "jain_mean"].mean(), np.exp(np.log(c.loc[m, "p99_ms"]).mean())
        ax.annotate(text, (x, y), xytext=off, textcoords="offset points", ha=ha, va="center", fontsize=7,
                    color=INK)
    ax.legend(ncol=6, loc="upper center", bbox_to_anchor=(0.45, -0.24), handletextpad=0.1, columnspacing=0.7,
              markerscale=0.9)
    save(fig, out, "tradeoff")


def remap(figs, out):
    r = pd.read_csv(figs / "sweep_runs.csv")
    r = r[r.churn > 0]
    th = pd.read_csv(figs / "churn_theory.csv").set_index("policy")
    order = [p for p in ["hash", "roundrobin", "leastloaded", "bounded", "consistent", "maglev", "sticky", "sticky2c",
                         "stickylat"] if p in set(r.policy)]
    forced = [float((r[r.policy == p].remap_on_down - r[r.policy == p].needless_remap_on_down).mean()) for p in order]
    needless = [float(r[r.policy == p].needless_remap_on_down.mean()) for p in order]
    fig, ax = plt.subplots(figsize=(COL, 2.55))
    y = np.arange(len(order))[::-1]
    for i, p in enumerate(order):
        ax.barh(y[i], forced[i], color=COLORS[p], height=0.62, edgecolor="white", linewidth=0.5)
        ax.barh(y[i], needless[i], left=forced[i], color="white", height=0.62, edgecolor=COLORS[p],
                hatch="/////", linewidth=0.8)
        end = forced[i] + needless[i]
        if p in th.index:
            ax.plot([th.loc[p, "predicted"]] * 2, [y[i] - 0.38, y[i] + 0.38], color=INK, lw=1.1)
            end = max(end, th.loc[p, "predicted"])
        ax.text(end + 0.02, y[i], f"{forced[i] + needless[i]:.0%}", va="center", fontsize=7, color=INK)
    ax.set_yticks(y)
    ax.set_yticklabels([SHORT[p] for p in order])
    ax.set_xlim(0, 1.0)
    ax.xaxis.set_major_formatter(matplotlib.ticker.PercentFormatter(1.0, decimals=0))
    ax.set_xlabel("clients remapped per backend failure")
    ax.grid(axis="y", visible=False)
    from matplotlib.patches import Patch
    from matplotlib.lines import Line2D
    ax.legend([Patch(color="#888888"), Patch(facecolor="white", edgecolor="#888888", hatch="/////"),
               Line2D([0], [0], color=INK, lw=1.1)],
              ["had to move (backend failed)", "moved needlessly (backend up)", "predicted from our hash"],
              loc="upper center", bbox_to_anchor=(0.42, -0.2), ncol=2, columnspacing=0.8, handlelength=1.4)
    save(fig, out, "remap")


def gray(results, figs, out):
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from gray_failure import timeline
    g = pd.read_csv(figs / "gray_summary.csv", index_col=0)
    fig, (a, b) = plt.subplots(1, 2, figsize=(FULL, 2.3), gridspec_kw={"width_ratios": [1.25, 1]})
    order = [p for p in ORDER if p in g.index]
    x = np.arange(len(order))
    a.bar(x - 0.2, g.loc[order, "p99_before"], 0.38, color="white", edgecolor=[COLORS[p] for p in order],
          hatch="////", linewidth=0.8, label="before the slowdown")
    a.bar(x + 0.2, g.loc[order, "p99_after"], 0.38, color=[COLORS[p] for p in order], edgecolor="white",
          linewidth=0.5, label="after: backend-3 is 4× slower", yerr=g.loc[order, "p99_after_std"],
          error_kw={"elinewidth": 0.7, "capsize": 1.5, "ecolor": INK})
    a.set_yscale("log")
    a.yaxis.set_minor_formatter(matplotlib.ticker.NullFormatter())
    a.set_yticks([5, 10, 20, 50, 100, 200, 500, 2000])
    a.set_yticklabels(["5", "10", "20", "50", "100", "200", "500", "2 s"])
    a.set_ylim(5, 3000)
    a.set_xticks(x)
    a.set_xticklabels([SHORT[p] for p in order], rotation=40, ha="right")
    a.set_ylabel("p99 latency (ms, log)")
    a.grid(axis="x", visible=False)
    a.legend(loc="lower center", bbox_to_anchor=(0.5, 1.0), ncol=2, columnspacing=1.0)
    if "roundrobin" in order:
        a.annotate("20 % of requests\ntime out", (x[order.index("roundrobin")] + 0.2, 1500), xytext=(9, 0),
                   textcoords="offset points", fontsize=7, color=INK, va="center")
    for p in ["consistent", "hash", "leastloaded", "sticky", "stickylat"]:
        d = results / "ext_gray" / f"{p}_t1"
        if not (d / "gen.csv").exists():
            continue
        s = timeline(d)
        s = s[(s.index >= 1) & (s.index <= s.index.max() - 2)]   # drop the ramp-up and the last, partial seconds
        b.plot(s.index, s.values, color=COLORS[p], marker=MARK[p], markevery=6, label=SHORT[p])
    b.axvline(15, color=INK, ls="--", lw=0.8)
    b.text(15.6, 0.48, "backend-3\nslows down", fontsize=7, color=INK, va="top")
    b.set_ylim(0, 0.5)
    b.yaxis.set_major_formatter(matplotlib.ticker.PercentFormatter(1.0, decimals=0))
    b.set_xlabel("seconds into the run")
    b.set_ylabel("backend-3's share of requests")
    b.legend(loc="upper center", bbox_to_anchor=(0.5, -0.22), ncol=5, columnspacing=0.8, handlelength=1.5)
    fig.tight_layout(w_pad=2.0)
    save(fig, out, "gray_failure")


def load(figs, out):
    g = pd.read_csv(figs / "load_sweep.csv")
    g = g[g.rate_per_region <= 1200]
    fig, ax = plt.subplots(figsize=(COL, 2.9))
    for p in ORDER:
        s = g[g.policy == p].sort_values("rate_per_region")
        if len(s):
            ax.plot(s.rate_per_region * 4, s.p99_ms, color=COLORS[p], marker=MARK[p], label=SHORT[p], lw=1.2)
    ax.axhline(100, color=INK, ls="--", lw=0.8)
    ax.text(1250, 115, "100 ms objective", fontsize=7, color=INK)
    ax.set_yscale("log")
    ax.yaxis.set_minor_formatter(matplotlib.ticker.NullFormatter())
    ax.set_yticks([10, 100, 1000, 2000])
    ax.set_yticklabels(["10", "100", "1000", "2 s"])
    ax.set_ylim(5, 3000)
    ax.set_xticks([1200, 1800, 2400, 3600, 4800])
    ax.set_xticklabels(["1.2k", "1.8k", "2.4k", "3.6k", "4.8k"])
    ax.set_xlabel("offered load (requests/s)")
    ax.set_ylabel("p99 latency (ms, log; failures = 2 s)")
    ax.legend(ncol=4, loc="upper center", bbox_to_anchor=(0.45, -0.2), columnspacing=0.7, handlelength=1.6)
    save(fig, out, "load_sweep")


def queue(figs, out):
    q = pd.read_csv(figs / "queue_model.csv")
    q = q[(q.wq_meas_ms > 0) & (q.wq_pred_ms > 0)]
    fig, ax = plt.subplots(figsize=(COL, 2.75))
    for p in [x for x in ORDER if x in set(q.policy)]:
        s = q[q.policy == p]
        ax.scatter(s.wq_meas_ms, s.wq_pred_ms, s=9, marker=MARK[p], color=COLORS[p], alpha=0.8, linewidth=0,
                   label=SHORT[p])
    lo, hi = 0.005, 30
    ax.plot([lo, hi], [lo, hi], color=INK, ls="--", lw=0.8)
    ax.text(1.5, 0.6, "dashed: model = measured", fontsize=7, color=INK)
    ax.set_xscale("log")
    ax.set_yscale("log")
    ax.set_xlim(lo, hi)
    ax.set_ylim(lo, hi)
    ax.set_xlabel("measured mean queue wait per backend (ms)")
    ax.set_ylabel("model prediction (ms)")
    ax.legend(ncol=4, loc="upper center", bbox_to_anchor=(0.45, -0.2), columnspacing=0.6, handletextpad=0.2,
              markerscale=1.6)
    save(fig, out, "queue_model")


def main():
    results, figs, out = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])
    out.mkdir(parents=True, exist_ok=True)
    tradeoff(figs, out)
    remap(figs, out)
    gray(results, figs, out)
    load(figs, out)
    queue(figs, out)
    print(f"report figures in {out}/")


if __name__ == "__main__":
    main()
