#!/usr/bin/env python3
"""
Mininet topology for Project 17 (v2: QoS queues).

  h1 (alice) \
  h2 (bob)    >-- s1 ==== bottleneck (10 Mbps, OVS HTB) ==== s2 --- h5 (game server)
  h3 (carol) /     |                                          |
  h4 (bg src) -----+                                          +--- h6 (bg sink)

Port numbers (the controller relies on them):
  s1: h1..h4 = ports 1..4, bottleneck = port 5
  s2: h5 = port 1, h6 = port 2, bottleneck = port 3

QoS modes (must match the controller's GAME_MODE):
  priority : bottleneck has 2 HTB queues. Queue 1 (game) has strict priority
             over queue 0 (best effort).
  baseline : bottleneck has a single 10 Mbps queue, no prioritization.

Run:
    sudo python3 topology.py --mode priority
    sudo python3 topology.py --mode baseline
"""
import argparse
import subprocess

from mininet.cli import CLI
from mininet.link import Link, TCLink
from mininet.log import info, setLogLevel
from mininet.net import Mininet
from mininet.node import OVSKernelSwitch, RemoteController


def sh(cmd):
    subprocess.run(cmd, shell=True, check=True)


def apply_qos(link, mode, rate_mbps):
    """Configure OVS HTB queues on both ends of the bottleneck link."""
    rate = int(rate_mbps * 1_000_000)
    # remove any QoS/queue rows left over from a previous run
    sh("ovs-vsctl --all destroy QoS -- --all destroy Queue")
    for intf in (link.intf1, link.intf2):
        port = intf.name
        if mode == "priority":
            cmd = (
                f"ovs-vsctl -- set port {port} qos=@q "
                f"-- --id=@q create qos type=linux-htb "
                f"other-config:max-rate={rate} queues:0=@q0 queues:1=@q1 "
                # queue 0: best effort (low priority)
                f"-- --id=@q0 create queue other-config:min-rate={int(rate * 0.1)} "
                f"other-config:max-rate={rate} other-config:priority=1 "
                # queue 1: game traffic (high priority, guaranteed share)
                f"-- --id=@q1 create queue other-config:min-rate={int(rate * 0.3)} "
                f"other-config:max-rate={rate} other-config:priority=0"
            )
        else:  # baseline: one queue, same total rate
            cmd = (
                f"ovs-vsctl -- set port {port} qos=@q "
                f"-- --id=@q create qos type=linux-htb "
                f"other-config:max-rate={rate} queues:0=@q0 "
                f"-- --id=@q0 create queue other-config:max-rate={rate}"
            )
        sh(cmd)
        info(f"*** QoS ({mode}) applied on {port}\n")


def build(ctrl_ip="127.0.0.1", ctrl_port=6653):
    net = Mininet(controller=None, switch=OVSKernelSwitch,
                  link=TCLink, autoSetMacs=True)
    net.addController("c0", controller=RemoteController,
                      ip=ctrl_ip, port=ctrl_port)

    s1 = net.addSwitch("s1", protocols="OpenFlow13")
    s2 = net.addSwitch("s2", protocols="OpenFlow13")

    h1 = net.addHost("h1", ip="10.0.0.1/24")   # player alice
    h2 = net.addHost("h2", ip="10.0.0.2/24")   # player bob
    h3 = net.addHost("h3", ip="10.0.0.3/24")   # player carol
    h4 = net.addHost("h4", ip="10.0.0.4/24")   # background traffic source
    h5 = net.addHost("h5", ip="10.0.0.5/24")   # game server
    h6 = net.addHost("h6", ip="10.0.0.6/24")   # background traffic sink

    # ORDER MATTERS: it fixes the port numbers listed in the docstring.
    for h in (h1, h2, h3, h4):
        net.addLink(h, s1, bw=100)                       # s1 ports 1..4
    net.addLink(h5, s2, bw=100, delay="5ms")             # s2 port 1 (5 ms to server)
    net.addLink(h6, s2, bw=100)                          # s2 port 2
    # Bottleneck: plain Link (no tc), so OVS HTB owns the interface.
    bottleneck = net.addLink(s1, s2, cls=Link)           # s1 port 5, s2 port 3
    return net, bottleneck


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--bw", type=float, default=10, help="bottleneck Mbps")
    ap.add_argument("--mode", choices=["priority", "baseline"], default="priority")
    args = ap.parse_args()

    setLogLevel("info")
    net, bottleneck = build()
    net.start()
    apply_qos(bottleneck, args.mode, args.bw)
    print(f"\n*** Mode: {args.mode}. Bottleneck ports: "
          f"{bottleneck.intf1.name} <-> {bottleneck.intf2.name}")
    print("*** Try: pingall")
    CLI(net)
    net.stop()
    sh("ovs-vsctl --all destroy QoS -- --all destroy Queue")
