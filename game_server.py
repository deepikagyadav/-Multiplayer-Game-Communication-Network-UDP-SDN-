#!/usr/bin/env python3
"""
UDP Game Server (Project 17)

- Players REGISTER, then send STATE updates with per-player sequence numbers.
- Server detects lost / out-of-order packets, computes RFC 3550-style jitter.
- Server ACKs every STATE (echoing the client timestamp so the client gets RTT).
- Server broadcasts WORLD snapshots to all players every --tick seconds.
- On Ctrl+C, writes a per-packet CSV log and prints a per-player summary.

Packet format: JSON over UDP (one datagram = one message).
"""
import argparse
import csv
import json
import signal
import socket
import time

PLAYER_TIMEOUT = 10.0   # seconds of silence before a player is dropped
REPORT_EVERY = 5.0      # periodic console report


def new_player(pid, name):
    return {
        "pid": pid, "name": name,
        "x": 0.0, "y": 0.0, "hp": 100,
        "last_seq": 0,          # highest seq seen
        "received": 0, "lost": 0, "ooo": 0, "dup": 0,
        "jitter": 0.0,          # seconds, RFC 3550 estimator
        "prev_transit": None,
        "last_seen": time.time(),
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--port", type=int, default=5005)
    ap.add_argument("--tick", type=float, default=0.1,
                    help="WORLD broadcast interval (s)")
    ap.add_argument("--out", default="server_log.csv")
    args = ap.parse_args()

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind((args.host, args.port))
    sock.settimeout(0.02)
    print(f"[server] listening on UDP {args.host}:{args.port}")

    players = {}        # addr -> player dict
    next_pid = 1
    log = []            # rows: pid, seq, send_ts, recv_ts, oneway_ms
    running = True
    tick = 0

    def stop(*_):
        nonlocal running
        running = False

    signal.signal(signal.SIGINT, stop)
    signal.signal(signal.SIGTERM, stop)

    def send(obj, addr):
        sock.sendto(json.dumps(obj).encode(), addr)

    last_bcast = last_report = time.time()

    while running:
        try:
            data, addr = sock.recvfrom(2048)
            recv_ts = time.time()
            try:
                msg = json.loads(data.decode())
                mtype = msg["type"]
            except (ValueError, KeyError, UnicodeDecodeError):
                continue  # malformed datagram, ignore

            if mtype == "REGISTER":
                if addr not in players:
                    players[addr] = new_player(next_pid, msg.get("name", f"p{next_pid}"))
                    print(f"[server] REGISTER {players[addr]['name']} "
                          f"from {addr[0]}:{addr[1]} -> pid {next_pid}")
                    next_pid += 1
                # always ack (client may retry if the ack was lost)
                send({"type": "REGISTER_ACK", "pid": players[addr]["pid"]}, addr)

            elif mtype == "STATE":
                p = players.get(addr)
                if p is None:
                    send({"type": "ERROR", "reason": "NOT_REGISTERED"}, addr)
                    continue
                seq = int(msg["seq"])
                send_ts = float(msg["ts"])
                p["last_seen"] = recv_ts

                if seq > p["last_seq"]:
                    gap = seq - p["last_seq"] - 1
                    p["lost"] += gap                    # provisional loss
                    p["last_seq"] = seq
                    p["received"] += 1
                    p["x"], p["y"], p["hp"] = msg.get("x", 0), msg.get("y", 0), msg.get("hp", 100)
                    # RFC 3550 jitter (same host clock in Mininet, so transit is valid)
                    transit = recv_ts - send_ts
                    if p["prev_transit"] is not None:
                        d = abs(transit - p["prev_transit"])
                        p["jitter"] += (d - p["jitter"]) / 16.0
                    p["prev_transit"] = transit
                elif seq == p["last_seq"]:
                    p["dup"] += 1
                else:
                    # late packet: it was counted lost earlier, un-count it
                    p["ooo"] += 1
                    p["received"] += 1
                    if p["lost"] > 0:
                        p["lost"] -= 1

                log.append((p["pid"], seq, send_ts, recv_ts,
                            (recv_ts - send_ts) * 1000.0))
                send({"type": "ACK", "seq": seq, "ts": send_ts}, addr)

        except socket.timeout:
            pass

        now = time.time()

        # Broadcast world snapshot
        if now - last_bcast >= args.tick and players:
            tick += 1
            snap = {"type": "WORLD", "tick": tick, "players": [
                {"pid": p["pid"], "name": p["name"], "x": p["x"], "y": p["y"],
                 "hp": p["hp"], "seq": p["last_seq"]} for p in players.values()]}
            for a in list(players):
                send(snap, a)
            last_bcast = now

        # Drop silent players
        for a in [a for a, p in players.items() if now - p["last_seen"] > PLAYER_TIMEOUT]:
            print(f"[server] timeout: dropping {players[a]['name']}")
            del players[a]

        # Periodic report
        if now - last_report >= REPORT_EVERY:
            for p in players.values():
                tot = p["received"] + p["lost"]
                pct = 100.0 * p["lost"] / tot if tot else 0.0
                print(f"[server] {p['name']}: rx={p['received']} lost={p['lost']} "
                      f"({pct:.1f}%) ooo={p['ooo']} jitter={p['jitter']*1000:.2f} ms")
            last_report = now

    # Shutdown: write CSV + summary
    with open(args.out, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["pid", "seq", "send_ts", "recv_ts", "oneway_ms"])
        w.writerows(log)
    print(f"\n[server] wrote {len(log)} rows to {args.out}")
    print("[server] final summary:")
    for p in players.values():
        tot = p["received"] + p["lost"]
        pct = 100.0 * p["lost"] / tot if tot else 0.0
        print(f"  {p['name']}: rx={p['received']} lost={p['lost']} ({pct:.1f}%) "
              f"ooo={p['ooo']} dup={p['dup']} jitter={p['jitter']*1000:.2f} ms")


if __name__ == "__main__":
    main()