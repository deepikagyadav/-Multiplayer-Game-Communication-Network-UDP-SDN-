#!/usr/bin/env python3
"""
Unauthorized sender (Project 17 robustness test).

Sends game-looking STATE packets to UDP 5005 WITHOUT ever registering, at a
configurable rate and packet size. Use it to show that:
  - dynamic mode: the controller blocks it (nothing reaches the server)
  - static mode : the flood hijacks the priority queue and hurts real players
"""
import argparse
import json
import socket
import time


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--server", required=True)
    ap.add_argument("--port", type=int, default=5005)
    ap.add_argument("--rate", type=float, default=1500, help="packets per second")
    ap.add_argument("--size", type=int, default=1000, help="approx bytes/packet")
    ap.add_argument("--duration", type=float, default=15)
    args = ap.parse_args()

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    srv = (args.server, args.port)
    interval = 1.0 / args.rate
    start = time.time()
    next_send = start
    n = 0
    while time.time() - start < args.duration:
        n += 1
        pkt = {"type": "STATE", "pid": 99, "seq": n, "ts": time.time(),
               "x": 0, "y": 0, "hp": 100}
        raw = json.dumps(pkt)
        raw += " " * max(0, args.size - len(raw))     # pad to requested size
        sock.sendto(raw.encode(), srv)
        next_send += interval
        sleep = next_send - time.time()
        if sleep > 0:
            time.sleep(sleep)
    mbps = n * args.size * 8 / args.duration / 1e6
    print(f"[attacker] sent {n} packets (~{mbps:.1f} Mbps offered)")


if __name__ == "__main__":
    main()
