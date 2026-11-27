#!/usr/bin/env python3
"""
Automated experiments for Project 17 (Steps 6-8).

For every run this script:
  1. starts Ryu (controller.py) with GAME_MODE = baseline | static | dynamic
  2. builds the Mininet topology and applies the matching OVS QoS config
  3. starts the game server (h5) and 3 players (h1..h3)
  4. starts background congestion (h4 -> h6, iperf UDP) and/or an unauthorized
     attacker (h4 -> h5:5005)
  5. collects latency / jitter / loss and appends one row to results/summary.csv

Scenarios
  congestion : background UDP load swept over --loads, for every mode
  attack     : an unregistered host floods UDP 5005 (--attack-mbps), per mode

Usage (activate the Ryu venv first so `which ryu-manager` resolves):
    sudo python3 run_experiments.py --ryu $(which ryu-manager)
    sudo python3 run_experiments.py --ryu $(which ryu-manager) --scenario congestion --duration 20
"""
import argparse
import csv
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import time
from subprocess import DEVNULL, PIPE, STDOUT

from mininet.log import setLogLevel

from topology import apply_qos, build

HERE = os.path.dirname(os.path.abspath(__file__))
PLAYERS = ["alice", "bob", "carol"]          # on h1, h2, h3
SERVER_IP = "10.0.0.5"
SINK_IP = "10.0.0.6"

CLIENT_RE = re.compile(
    r"sent=(\d+) acked=(\d+) loss=(\S+)% avg_rtt=(\S+) ms "
    r"max_rtt=(\S+) ms jitter=(\S+) ms")
SERVER_RE = re.compile(
    r"(\w+): rx=(\d+) lost=(\d+) \(([\d.]+)%\) ooo=(\d+) dup=(\d+) "
    r"jitter=([\d.]+) ms")

FIELDS = ["scenario", "mode", "bg_mbps", "atk_mbps", "duration", "sent",
          "acked", "loss_pct", "avg_rtt_ms", "p95_rtt_ms", "max_rtt_ms",
          "jitter_ms", "srv_loss_pct", "srv_jitter_ms"]


def mean(xs):
    return sum(xs) / len(xs) if xs else float("nan")


def cleanup():
    subprocess.run("mn -c", shell=True, stdout=DEVNULL, stderr=DEVNULL)


def wait_for_port(port, timeout=25):
    end = time.time() + timeout
    while time.time() < end:
        try:
            socket.create_connection(("127.0.0.1", port), timeout=1).close()
            return True
        except OSError:
            time.sleep(0.5)
    return False


def summarize(outdir, client_outputs, server_text):
    sent = acked = 0
    avgs, maxes, jits, pooled = [], [], [], []
    for name, text in client_outputs.items():
        m = CLIENT_RE.search(text or "")
        if not m:
            print(f"  WARNING: no summary line from client {name}")
            continue
        sent += int(m.group(1))
        acked += int(m.group(2))
        avgs.append(float(m.group(4)))
        maxes.append(float(m.group(5)))
        jits.append(float(m.group(6)))
        path = os.path.join(outdir, f"{name}_rtt.csv")
        if os.path.exists(path):
            with open(path) as f:
                next(f, None)
                for line in f:
                    parts = line.strip().split(",")
                    if len(parts) == 2:
                        pooled.append(float(parts[1]))
    pooled.sort()
    p95 = pooled[int(0.95 * (len(pooled) - 1))] if pooled else float("nan")

    srv = {}
    for m in SERVER_RE.finditer(server_text):      # final-summary lines only
        srv[m.group(1)] = (int(m.group(2)), int(m.group(3)), float(m.group(7)))
    rx = sum(v[0] for v in srv.values())
    lost = sum(v[1] for v in srv.values())
    return {
        "sent": sent, "acked": acked,
        "loss_pct": round(100.0 * (sent - acked) / sent, 2) if sent else float("nan"),
        "avg_rtt_ms": round(mean(avgs), 3),
        "p95_rtt_ms": round(p95, 3),
        "max_rtt_ms": round(max(maxes), 3) if maxes else float("nan"),
        "jitter_ms": round(mean(jits), 3),
        "srv_loss_pct": round(100.0 * lost / (rx + lost), 2) if (rx + lost) else float("nan"),
        "srv_jitter_ms": round(mean([v[2] for v in srv.values()]), 3),
    }


def run_once(scenario, mode, bg, atk, args):
    name = f"{scenario}_{mode}_{bg:g}_{atk:g}"
    outdir = os.path.abspath(os.path.join(args.out, name))
    os.makedirs(outdir, exist_ok=True)
    print(f"\n=== {name} ===", flush=True)

    cleanup()
    qos_mode = "baseline" if mode == "baseline" else "priority"
    env = dict(os.environ, GAME_MODE=mode, LINK_MBPS=str(args.bw))
    ryu_log = open(os.path.join(outdir, "ryu.log"), "w")
    ctrl = subprocess.Popen(
        [args.ryu, "--ofp-tcp-listen-port", "6653",
         os.path.join(HERE, "controller.py")],
        cwd=outdir, env=env, stdout=ryu_log, stderr=STDOUT,
        preexec_fn=os.setsid)

    net, srv, procs, row = None, None, [], None
    try:
        if not wait_for_port(6653):
            raise RuntimeError("Ryu did not start (see ryu.log in the run folder)")
        net, bottleneck = build()
        net.start()
        apply_qos(bottleneck, qos_mode, args.bw)
        time.sleep(3)                                   # switches connect
        h = {i: net.get(f"h{i}") for i in range(1, 7)}

        # warm-up: ARP + MAC learning so flows can be installed immediately
        for i in (1, 2, 3, 4):
            h[i].cmd(f"ping -c 2 -W 1 -i 0.3 {SERVER_IP}")
        h[4].cmd(f"ping -c 2 -W 1 -i 0.3 {SINK_IP}")

        procs.append(h[6].popen(["iperf", "-s", "-u"],
                                stdout=DEVNULL, stderr=DEVNULL))
        srv_log = os.path.join(outdir, "server.log")
        srv = h[5].popen(
            ["python3", os.path.join(HERE, "game_server.py"),
             "--out", os.path.join(outdir, "server_log.csv")],
            stdout=open(srv_log, "w"), stderr=STDOUT)
        time.sleep(1)

        clients = {}
        for i, pname in enumerate(PLAYERS, start=1):
            clients[pname] = h[i].popen(
                ["python3", os.path.join(HERE, "game_client.py"),
                 "--server", SERVER_IP, "--name", pname,
                 "--duration", str(args.duration),
                 "--out", os.path.join(outdir, f"{pname}_rtt.csv")],
                stdout=PIPE, stderr=STDOUT, universal_newlines=True)
        time.sleep(2)                                   # let players register

        flood = max(args.duration - 3, 5)
        if bg > 0:
            procs.append(h[4].popen(
                ["iperf", "-u", "-c", SINK_IP, "-b", f"{bg:g}M", "-t", str(flood)],
                stdout=DEVNULL, stderr=DEVNULL))
        if atk > 0:
            pps = atk * 1e6 / 8 / 1000                  # 1000-byte packets
            procs.append(h[4].popen(
                ["python3", os.path.join(HERE, "attacker.py"),
                 "--server", SERVER_IP, "--rate", f"{pps:.0f}",
                 "--size", "1000", "--duration", str(flood)],
                stdout=DEVNULL, stderr=DEVNULL))

        outputs = {n: p.communicate()[0] for n, p in clients.items()}
        srv.send_signal(signal.SIGINT)                  # server writes its summary
        try:
            srv.wait(timeout=5)
        except subprocess.TimeoutExpired:
            srv.kill()
        with open(srv_log) as f:
            server_text = f.read()

        row = {"scenario": scenario, "mode": mode, "bg_mbps": bg,
               "atk_mbps": atk, "duration": args.duration}
        row.update(summarize(outdir, outputs, server_text))
        print("  loss={loss_pct}%  avg_rtt={avg_rtt_ms} ms  p95={p95_rtt_ms} ms  "
              "jitter={jitter_ms} ms".format(**row), flush=True)
    finally:
        for p in procs:
            try:
                p.terminate()
            except Exception:
                pass
        if srv is not None and srv.poll() is None:
            srv.kill()
        if net is not None:
            net.stop()
        try:
            os.killpg(os.getpgid(ctrl.pid), signal.SIGTERM)
            ctrl.wait(timeout=5)
        except Exception:
            pass
        ryu_log.close()
    return row


def fix_ownership(path):
    """Results are written as root (sudo); hand them back to the real user."""
    uid, gid = os.environ.get("SUDO_UID"), os.environ.get("SUDO_GID")
    if uid and gid:
        subprocess.run(["chown", "-R", f"{uid}:{gid}", path])


def append_row(path, row):
    new = not os.path.exists(path)
    with open(path, "a", newline="") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        if new:
            w.writeheader()
        w.writerow(row)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--ryu", default=shutil.which("ryu-manager") or "ryu-manager",
                    help="path to ryu-manager (use: --ryu $(which ryu-manager))")
    ap.add_argument("--scenario", choices=["congestion", "attack", "all"],
                    default="all")
    ap.add_argument("--modes", nargs="+", default=["baseline", "static", "dynamic"])
    ap.add_argument("--loads", nargs="+", type=float, default=[0, 5, 10, 15, 20],
                    help="background UDP loads in Mbps")
    ap.add_argument("--attack-mbps", type=float, default=15)
    ap.add_argument("--duration", type=int, default=30, help="seconds per run")
    ap.add_argument("--bw", type=float, default=10, help="bottleneck Mbps")
    ap.add_argument("--out", default="results")
    args = ap.parse_args()

    if os.geteuid() != 0:
        sys.exit("Run with sudo (Mininet needs root).")
    setLogLevel("warning")
    os.makedirs(args.out, exist_ok=True)
    summary = os.path.join(args.out, "summary.csv")

    jobs = []
    if args.scenario in ("congestion", "all"):
        jobs += [("congestion", m, load, 0.0)
                 for load in args.loads for m in args.modes]
    if args.scenario in ("attack", "all"):
        jobs += [("attack", m, 0.0, args.attack_mbps) for m in args.modes]
    print(f"{len(jobs)} runs, roughly {len(jobs) * (args.duration + 25) // 60} minutes")

    try:
        for scenario, mode, bg, atk in jobs:
            row = run_once(scenario, mode, bg, atk, args)
            if row:
                append_row(summary, row)
    finally:
        cleanup()
        fix_ownership(args.out)
    print(f"\nDone. Results: {summary}\nNext: python3 plot_results.py {args.out}")


if __name__ == "__main__":
    main()
