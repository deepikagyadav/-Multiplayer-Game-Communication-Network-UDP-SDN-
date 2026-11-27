#!/usr/bin/env python3
"""
Turns results/summary.csv into the graphs and tables for the report.

    python3 plot_results.py            # reads ./results
    python3 plot_results.py results

Outputs (in results/plots/ and results/summary.md):
  congestion_<metric>.png   metric vs background load, one line per mode
  congestion_all.png        2x2 combined figure
  attack_bars.png           unauthorized-sender scenario, per mode
  dynamic_timeline.png      bottleneck utilization + controller events
  summary.md                markdown tables to paste in the report
"""
import csv
import os
import sys

try:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
except ImportError:
    sys.exit("matplotlib missing: pip install matplotlib "
             "(or: sudo apt install python3-matplotlib)")

RES = sys.argv[1] if len(sys.argv) > 1 else "results"
PLOTS = os.path.join(RES, "plots")
os.makedirs(PLOTS, exist_ok=True)

MODES = ["baseline", "static", "dynamic"]
LABEL = {"baseline": "Baseline (no SDN priority)",
         "static": "Static priority",
         "dynamic": "Dynamic SDN"}
STYLE = {"baseline": ("tab:red", "o"), "static": ("tab:orange", "s"),
         "dynamic": ("tab:green", "^")}
METRICS = [("avg_rtt_ms", "Average RTT (ms)"),
           ("p95_rtt_ms", "95th percentile RTT (ms)"),
           ("jitter_ms", "Jitter (ms)"),
           ("loss_pct", "Packet loss (%)")]
NUMERIC = ["bg_mbps", "atk_mbps", "duration", "sent", "acked", "loss_pct",
           "avg_rtt_ms", "p95_rtt_ms", "max_rtt_ms", "jitter_ms",
           "srv_loss_pct", "srv_jitter_ms"]


def load_rows():
    latest = {}                       # keep the most recent row per experiment
    with open(os.path.join(RES, "summary.csv")) as f:
        for r in csv.DictReader(f):
            latest[(r["scenario"], r["mode"], r["bg_mbps"], r["atk_mbps"])] = r
    rows = []
    for r in latest.values():
        for k in NUMERIC:
            r[k] = float(r[k])
        rows.append(r)
    return rows


def plot_metric(ax, rows, key, label):
    for mode in MODES:
        pts = sorted((r["bg_mbps"], r[key]) for r in rows if r["mode"] == mode)
        if pts:
            color, marker = STYLE[mode]
            ax.plot([p[0] for p in pts], [p[1] for p in pts], color=color,
                    marker=marker, label=LABEL[mode])
    ax.set_xlabel("Background UDP load (Mbps)  [bottleneck = 10 Mbps]")
    ax.set_ylabel(label)
    ax.grid(True, alpha=0.3)


def congestion_plots(rows):
    cong = [r for r in rows if r["scenario"] == "congestion"]
    if not cong:
        return
    for key, label in METRICS:
        fig, ax = plt.subplots(figsize=(6, 4))
        plot_metric(ax, cong, key, label)
        ax.set_title(label + " vs background load")
        ax.legend()
        fig.tight_layout()
        fig.savefig(os.path.join(PLOTS, f"congestion_{key}.png"), dpi=150)
        plt.close(fig)
    fig, axes = plt.subplots(2, 2, figsize=(11, 8))
    for ax, (key, label) in zip(axes.flat, METRICS):
        plot_metric(ax, cong, key, label)
        ax.set_title(label)
    axes[0][0].legend()
    fig.tight_layout()
    fig.savefig(os.path.join(PLOTS, "congestion_all.png"), dpi=150)
    plt.close(fig)


def attack_plot(rows):
    atk = [r for r in rows if r["scenario"] == "attack"]
    if not atk:
        return
    fig, axes = plt.subplots(1, 4, figsize=(14, 3.8))
    for ax, (key, label) in zip(axes, METRICS):
        vals, cols, names = [], [], []
        for mode in MODES:
            for r in atk:
                if r["mode"] == mode:
                    vals.append(r[key])
                    cols.append(STYLE[mode][0])
                    names.append(mode)
        ax.bar(names, vals, color=cols)
        ax.set_title(label)
        ax.grid(True, axis="y", alpha=0.3)
    fig.suptitle("Unauthorized sender flooding UDP 5005")
    fig.tight_layout()
    fig.savefig(os.path.join(PLOTS, "attack_bars.png"), dpi=150)
    plt.close(fig)


def timeline_plot(rows):
    cong = [r for r in rows if r["scenario"] == "congestion"
            and r["mode"] == "dynamic" and r["bg_mbps"] > 0]
    if not cong:
        return
    best = max(cong, key=lambda r: r["bg_mbps"])
    d = os.path.join(RES, f"congestion_dynamic_{best['bg_mbps']:g}_0")
    util_path = os.path.join(d, "link_util.csv")
    ev_path = os.path.join(d, "controller_events.csv")
    if not os.path.exists(util_path):
        return
    t, util = [], []
    with open(util_path) as f:
        for r in csv.DictReader(f):
            t.append(float(r["time"]))
            util.append(100 * float(r["utilization"]))
    if not t:
        return
    t0 = t[0]
    fig, ax = plt.subplots(figsize=(9, 4))
    ax.plot([x - t0 for x in t], util, color="tab:blue", label="bottleneck utilization")
    ax.axhline(80, color="gray", ls=":", label="congestion ON threshold (80%)")
    ax.axhline(50, color="gray", ls="--", label="congestion OFF threshold (50%)")
    if os.path.exists(ev_path):
        with open(ev_path) as f:
            for r in csv.DictReader(f):
                x = float(r["time"]) - t0
                if r["event"] == "CONGESTION_ON":
                    ax.axvline(x, color="red", label="CONGESTION_ON")
                elif r["event"] == "CONGESTION_OFF":
                    ax.axvline(x, color="green", label="CONGESTION_OFF")
    h, l = ax.get_legend_handles_labels()
    uniq = dict(zip(l, h))
    ax.legend(uniq.values(), uniq.keys(), fontsize=8)
    ax.set_xlabel("Time (s)")
    ax.set_ylabel("Utilization (%)")
    ax.set_title(f"Dynamic controller reaction ({best['bg_mbps']:g} Mbps background load)")
    ax.grid(True, alpha=0.3)
    fig.tight_layout()
    fig.savefig(os.path.join(PLOTS, "dynamic_timeline.png"), dpi=150)
    plt.close(fig)


def tables(rows):
    out = []
    hdr = "| Mode | Load (Mbps) | Avg RTT (ms) | P95 RTT (ms) | Jitter (ms) | Loss (%) |\n|---|---|---|---|---|---|"
    cong = sorted((r for r in rows if r["scenario"] == "congestion"),
                  key=lambda r: (r["bg_mbps"], MODES.index(r["mode"])))
    if cong:
        out += ["### Congestion sweep", hdr]
        for r in cong:
            out.append(f"| {r['mode']} | {r['bg_mbps']:g} | {r['avg_rtt_ms']:.2f} | "
                       f"{r['p95_rtt_ms']:.2f} | {r['jitter_ms']:.2f} | {r['loss_pct']:.2f} |")
    atk = sorted((r for r in rows if r["scenario"] == "attack"),
                 key=lambda r: MODES.index(r["mode"]))
    if atk:
        out += ["", "### Unauthorized sender (attack)",
                hdr.replace("Load (Mbps)", "Attack (Mbps)")]
        for r in atk:
            out.append(f"| {r['mode']} | {r['atk_mbps']:g} | {r['avg_rtt_ms']:.2f} | "
                       f"{r['p95_rtt_ms']:.2f} | {r['jitter_ms']:.2f} | {r['loss_pct']:.2f} |")
    text = "\n".join(out) + "\n"
    with open(os.path.join(RES, "summary.md"), "w") as f:
        f.write(text)
    print(text)


if __name__ == "__main__":
    data = load_rows()
    congestion_plots(data)
    attack_plot(data)
    timeline_plot(data)
    tables(data)
    print(f"Plots saved in {PLOTS}/")
