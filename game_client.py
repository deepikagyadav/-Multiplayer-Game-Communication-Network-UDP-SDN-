#!/usr/bin/env python3
"""
UDP Game Client (Project 17)

- Registers with the server (retries, since UDP can lose the REGISTER).
- Sends STATE updates at --rate Hz with sequence numbers + timestamps.
- Receives ACKs (-> RTT) and WORLD snapshots in a background thread.
- At the end prints a summary and writes a per-packet CSV (seq, rtt_ms).
"""
import argparse
import csv
import json
import random
import socket
import threading
import time


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--server", required=True, help="game server IP")
    ap.add_argument("--port", type=int, default=5005)
    ap.add_argument("--name", default="player")
    ap.add_argument("--rate", type=float, default=20.0, help="updates per second")
    ap.add_argument("--duration", type=float, default=30.0, help="seconds")
    ap.add_argument("--out", default=None, help="CSV output (default: <name>_rtt.csv)")
    args = ap.parse_args()
    out = args.out or f"{args.name}_rtt.csv"

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.settimeout(0.5)
    srv = (args.server, args.port)

    # ---- Register (with retries) ----
    pid = None
    for attempt in range(1, 6):
        sock.sendto(json.dumps({"type": "REGISTER", "name": args.name}).encode(), srv)
        try:
            data, _ = sock.recvfrom(2048)
            msg = json.loads(data.decode())
            if msg.get("type") == "REGISTER_ACK":
                pid = msg["pid"]
                break
        except socket.timeout:
            print(f"[{args.name}] register attempt {attempt} timed out, retrying")
    if pid is None:
        print(f"[{args.name}] could not register, giving up")
        return
    print(f"[{args.name}] registered, pid={pid}")

    # ---- Receiver thread ----
    rtts = {}               # seq -> rtt_ms
    world_count = [0]
    done = threading.Event()

    def receiver():
        while not done.is_set():
            try:
                data, _ = sock.recvfrom(4096)
            except socket.timeout:
                continue
            except OSError:
                break
            now = time.time()
            try:
                msg = json.loads(data.decode())
            except ValueError:
                continue
            if msg.get("type") == "ACK":
                rtts[msg["seq"]] = (now - msg["ts"]) * 1000.0
            elif msg.get("type") == "WORLD":
                world_count[0] += 1

    t = threading.Thread(target=receiver, daemon=True)
    t.start()

    # ---- Sender loop (fixed rate, drift-corrected) ----
    interval = 1.0 / args.rate
    x, y, hp = random.uniform(0, 100), random.uniform(0, 100), 100
    seq = 0
    start = time.time()
    next_send = start
    while time.time() - start < args.duration:
        seq += 1
        x += random.uniform(-1, 1)
        y += random.uniform(-1, 1)
        pkt = {"type": "STATE", "pid": pid, "seq": seq, "ts": time.time(),
               "x": round(x, 2), "y": round(y, 2), "hp": hp}
        sock.sendto(json.dumps(pkt).encode(), srv)
        next_send += interval
        sleep = next_send - time.time()
        if sleep > 0:
            time.sleep(sleep)

    time.sleep(1.0)         # let trailing ACKs arrive
    done.set()
    t.join(timeout=1.0)

    # ---- Summary ----
    sent = seq
    acked = len(rtts)
    loss_pct = 100.0 * (sent - acked) / sent if sent else 0.0
    vals = [rtts[s] for s in sorted(rtts)]
    avg = sum(vals) / len(vals) if vals else float("nan")
    mx = max(vals) if vals else float("nan")
    # jitter = mean absolute difference between consecutive RTTs
    jit = (sum(abs(vals[i] - vals[i - 1]) for i in range(1, len(vals))) / (len(vals) - 1)
           if len(vals) > 1 else 0.0)

    with open(out, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["seq", "rtt_ms"])
        for s in sorted(rtts):
            w.writerow([s, f"{rtts[s]:.3f}"])

    print(f"[{args.name}] sent={sent} acked={acked} loss={loss_pct:.1f}% "
          f"avg_rtt={avg:.2f} ms max_rtt={mx:.2f} ms jitter={jit:.2f} ms "
          f"world_msgs={world_count[0]}")
    print(f"[{args.name}] wrote {out}")


if __name__ == "__main__":
    main()
