# SDN Game Network: Multiplayer Game Communication over UDP + SDN

A Software-Defined Networking (SDN) project where players exchange real-time game state with a
server over UDP sockets, and a Ryu OpenFlow controller manages the Mininet network so that game
traffic gets priority.

> **Course / Team:** Computer Networks Mini Project (Jackfruit), Project 17 | Shubham Padhi, Deepika G, Sidharth Korada

---

## Table of Contents
1. [Overview](#1-overview)
2. [Objectives](#2-objectives)
3. [System Architecture](#3-system-architecture)
4. [Project Structure](#4-project-structure)
5. [Requirements](#5-requirements)
6. [Installation](#6-installation)
7. [How to Run](#7-how-to-run)
8. [Testing and Results](#8-testing-and-results)
9. [Screenshots](#9-screenshots)
10. [Troubleshooting](#10-troubleshooting)
11. [Future Work](#11-future-work)
12. [References](#12-references)

---

## 1. Overview
In an online game, every player sends small state updates to a server many times a second. When
the same network also carries heavy traffic, these packets queue behind it and the game lags.
This project builds a small multiplayer game system (UDP players and a game server) inside Mininet.
A Ryu controller gives game traffic priority on the slow link, lets only registered players use the
game port, blocks unregistered senders, and reacts to congestion while the system is running.

## 2. Objectives
- Implement UDP game-state updates between several players and a server
- Register multiple players and number every update with a sequence number
- Detect lost, duplicate and out-of-order packets
- Measure latency (RTT) and jitter
- Build a Mininet network with Open vSwitch and a Ryu OpenFlow controller
- Prioritise game traffic and react dynamically to congestion
- Test under congestion and with an unauthorised sender, and compare with a baseline

## 3. System Architecture

![Architecture](architecture/architecture.png)

```
 h1 alice   ---+
 h2 bob     ---+
 h3 carol   ---+--- s1 ====== 10 Mbps bottleneck (OVS HTB queues) ====== s2 ---+--- h5 GAME SERVER (UDP 5005)
 h4 bg/atk  ---+                                                              +--- h6 iperf sink

                         Ryu controller (OpenFlow 1.3, TCP 6653)
```

- Hosts h1 to h6 use IP addresses 10.0.0.1 to 10.0.0.6.
- Switch ports: s1 has h1 to h4 on ports 1 to 4 and the bottleneck on port 5. s2 has h5 on port 1, h6 on port 2 and the bottleneck on port 3.
- Host links are 100 Mbps, the server link adds 5 ms delay, and the s1 to s2 link is limited to 10 Mbps.
- The bottleneck has two Open vSwitch HTB queues: queue 1 (game, high priority, 30% guaranteed) and queue 0 (everything else, 10% guaranteed). In baseline mode there is a single queue.

**Components**

| Component | File | Role |
|---|---|---|
| Ryu controller | `controller.py` | Learning switch, game-traffic classification, queue selection, admission control, blocking, congestion monitoring |
| Mininet topology | `topology.py` | Hosts, switches, links and the QoS queues (`--mode priority` or `--mode baseline`) |
| Game server | `game_server.py` | Registers players, tracks sequence numbers, loss and jitter, ACKs every update, broadcasts WORLD snapshots |
| Game client | `game_client.py` | Registers (with retries), sends 20 updates per second, measures RTT, loss and jitter |
| Attacker | `attacker.py` | Unregistered UDP sender for the robustness test |
| Experiments | `run_experiments.py`, `plot_results.py` | Automated runs and graphs |

**Application protocol** (JSON over UDP, port 5005)

| Message | Direction | Content |
|---|---|---|
| `REGISTER` | client to server | player name |
| `REGISTER_ACK` | server to client | player id |
| `STATE` | client to server | player id, sequence number, timestamp, x, y, health |
| `ACK` | server to client | sequence number and echoed timestamp (gives the RTT) |
| `WORLD` | server to players | snapshot of all players, every 100 ms |
| `ERROR` | server to client | reason, for example `NOT_REGISTERED` |

**Controller modes** (chosen with the `GAME_MODE` environment variable)

| Mode | Topology option | Behaviour |
|---|---|---|
| `baseline` | `--mode baseline` | Learning switch only, one queue, no priority |
| `static` | `--mode priority` | All UDP 5005 traffic always uses queue 1 |
| `dynamic` | `--mode priority` | A REGISTER message admits a host. Unregistered senders to port 5005 get a drop rule (30 s). The controller reads the bottleneck port counters every second, moves game flows to queue 1 when utilisation reaches 80%, and back after 3 readings below 50% |

**Flow of operation:** a switch connects and gets a table-miss rule plus priority-5 rules that send
UDP port 5005 packets to the controller. The controller reads the first packets of a flow (in dynamic
mode it parses REGISTER messages), then installs a specific priority-10 flow, with `set_queue:1` when
the flow is promoted and faces the bottleneck port. Unregistered senders get a priority-20 drop rule.

**Flow table**

| Priority | Match | Action |
|---|---|---|
| 0 | Everything | Send to controller |
| 1 | Ingress port, source MAC, destination MAC | Forward to learned port (idle 30 s) |
| 5 | UDP source or destination port 5005 | Send to controller |
| 10 | Specific game flow | `set_queue:1` (when promoted, towards the bottleneck) and output |
| 20 | Unregistered IPv4 source to UDP 5005 | Drop (hard timeout 30 s) |

## 4. Project Structure

```
gamenet/
├── controller.py          # Ryu application (baseline / static / dynamic)
├── topology.py            # Mininet topology and OVS QoS queues
├── game_server.py         # UDP game server
├── game_client.py         # UDP game client (player)
├── attacker.py            # Unregistered sender for the robustness test
├── run_experiments.py     # Automated experiments
├── plot_results.py        # Graphs and tables from the results
├── demo_commands.txt      # Scripted commands for the live demo
├── screenshots/           # Screenshots used in this README
├── requirements.txt
└── README.md
```

## 5. Requirements
- Ubuntu 20.04 / 22.04 / 24.04
- Python 3.9 or 3.10 for Ryu (Ryu does not run on Python 3.12 or newer)
- Ryu 4.34, eventlet 0.30.2
- Mininet, Open vSwitch, iperf

## 6. Installation

```bash
# system packages
sudo apt update
sudo apt install -y mininet openvswitch-switch git tcpdump iperf
sudo systemctl enable --now openvswitch-switch

# Ryu inside a virtual environment
python3.9 -m venv ~/ryuenv
source ~/ryuenv/bin/activate
pip install --upgrade pip
pip install 'setuptools<66' wheel
pip install -r requirements.txt
ryu-manager --version        # expect: ryu-manager 4.34
```

> Ubuntu 23.04+ blocks system-wide `pip install` (PEP 668), hence the virtual environment.

## 7. How to Run

The order matters: clean, then controller, then topology. `sudo mn -c` kills any running `ryu-manager`.

**Terminal 1: controller (inside the venv). Modes: dynamic, static or baseline**
```bash
cd ~/gamenet
sudo mn -c
source ~/ryuenv/bin/activate
GAME_MODE=dynamic ryu-manager --ofp-tcp-listen-port 6653 controller.py
```

**Terminal 2: topology (system Python, with sudo). Use `--mode baseline` for baseline**
```bash
cd ~/gamenet
sudo python3 topology.py --mode priority
```

**Inside the Mininet CLI**
```
mininet> pingall
mininet> h6 iperf -s -u > /dev/null 2>&1 &
mininet> h5 python3 game_server.py > server.log 2>&1 &
mininet> h1 python3 game_client.py --server 10.0.0.5 --name alice --duration 20 &
mininet> h2 python3 game_client.py --server 10.0.0.5 --name bob --duration 20 &
mininet> h3 python3 game_client.py --server 10.0.0.5 --name carol --duration 20 &
mininet> h4 iperf -u -c 10.0.0.6 -b 20M -t 15
mininet> sh pkill -INT -f game_server.py
mininet> sh cat server.log
```

**Unauthorised sender (dynamic mode)**
```
mininet> h4 python3 attacker.py --server 10.0.0.5 --rate 1500 --size 1000 --duration 15
```

**Scripted demo:** `mininet> source demo_commands.txt`

**Rules on the switch (Terminal 3)**
```bash
sudo ovs-ofctl -O OpenFlow13 dump-flows s1 | grep udp
```

**Local socket test (no Mininet)**
```bash
python3 game_server.py
python3 game_client.py --server 127.0.0.1 --name alice --duration 10
```

**Automated comparison (the one used in Demo 2)**
```bash
source ~/ryuenv/bin/activate
sudo python3 run_experiments.py --ryu $(which ryu-manager) --scenario congestion --loads 0 20 --duration 15
python3 plot_results.py results
```
Leave out the options to run the full sweep (loads 0, 5, 10, 15, 20 Mbps and the attack scenario).

## 8. Testing and Results

| Test | Command | Expected | Observed |
|---|---|---|---|
| Connectivity | `pingall` | 0% loss | 0% dropped (30/30) |
| Normal run | three players for 10 s | all packets received | 200 packets per player, 0 lost, server jitter 2.4 to 4 ms |
| QoS queues | `topology.py --mode priority` | queues on both bottleneck ports | applied on s1-eth5 and s2-eth3 |
| Static mode | iperf flood plus players | flows towards the bottleneck use queue 1 | controller log shows queue 1 on those flows |
| Baseline mode | same flood | game traffic suffers | average RTT 82.61 ms at 20 Mbps |
| Dynamic mode | same flood | congestion detected, flows promoted, then demoted | CONGESTION_ON at 94% (8 flows promoted), then CONGESTION_OFF |
| Unauthorised sender | `attacker.py` | blocked | BLOCK for 10.0.0.4, only alice in the server log |
| Flow rules | `dump-flows s1` | game flows with `set_queue:1` | forward flows `set_queue:1,output:5`, reverse flows plain, two punt rules |

**Comparison (3 players, 20 updates per second, 15 s per run, 10 Mbps bottleneck, one run per point)**

| Mode | Load (Mbps) | Avg RTT (ms) | P95 RTT (ms) | Jitter (ms) | Loss (%) |
|---|---|---|---|---|---|
| baseline | 0 | 14.30 | 19.66 | 2.73 | 0.00 |
| static | 0 | 15.29 | 24.00 | 3.46 | 0.00 |
| dynamic | 0 | 14.41 | 21.89 | 2.49 | 0.00 |
| baseline | 20 | 82.61 | 126.33 | 14.72 | 0.00 |
| static | 20 | 12.68 | 16.73 | 1.70 | 0.00 |
| dynamic | 20 | 20.53 | 86.88 | 4.68 | 0.00 |

**Analysis:** with no background traffic the three modes behave the same. Under the 20 Mbps flood the
baseline average RTT rises about six times, while static priority keeps the game traffic unaffected.
Dynamic mode is in between, because the controller needs up to one second to detect congestion and the
runs are short. Packet loss is 0% everywhere because iperf only managed to send about 8 to 9 Mbps in the
VM, just under the 10 Mbps link, so queues added delay but did not overflow. Static priority gives priority
to anything sent to port 5005, while dynamic mode only prioritises registered players and blocks the others.

## 9. Screenshots

| Description | Image |
|---|---|
| Final architecture | ![architecture](screenshots/architecture.png) |
| pingall and normal run with three players | ![normal run](screenshots/normal_run.png) |
| QoS queues applied | ![qos](screenshots/qos_queues.png) |
| Controller in static mode | ![static controller](screenshots/static_controller.png) |
| Static mode, iperf flood | ![static iperf](screenshots/static_iperf.png) |
| Baseline mode, pingall and iperf flood | ![baseline](screenshots/baseline_run.png) |
| Dynamic mode: registrations, congestion on and off | ![dynamic controller](screenshots/dynamic_controller.png) |
| Dynamic mode run with flood and attacker | ![dynamic run](screenshots/dynamic_attack_run.png) |
| Controller blocking the unregistered sender | ![block](screenshots/block_log.png) |
| Flow rules on s1 | ![flows](screenshots/flow_rules.png) |
| Metrics against background load | ![graph](screenshots/congestion_graph.png) |
| Controller reaction to congestion | ![timeline](screenshots/controller_timeline.png) |

## 10. Troubleshooting

| Problem | Fix |
|---|---|
| `externally-managed-environment` on pip | Use the virtual environment (Section 6) |
| `ryu-manager: command not found` | Run `source ~/ryuenv/bin/activate` |
| `No module named 'imp'` | The Ryu environment uses Python 3.12 or newer. Recreate it with Python 3.9 or 3.10 |
| `ovs-vsctl: database connection failed` | `sudo systemctl enable --now openvswitch-switch` |
| `Unable to contact the remote controller` or `pingall` shows all X | Start the controller before the topology |
| `RTNETLINK answers: File exists` | An old Mininet session is left over: `sudo mn -c` |
| `sch_htb: quantum of class ... is big` | Harmless tc warning, ignore it |
| `error: unrecognized arguments` | Type `--name alice` with no space after the two hyphens |

## 11. Future Work
- Link-failure recovery with a redundant path between the switches
- Several runs and more load values per point, and a stronger overload to measure packet loss
- Measuring the attacker in baseline and static mode for a direct comparison
- Expiry of registrations and authentication beyond a plain REGISTER message
- Retransmission for important game events
- OpenFlow meters for rate limiting background traffic

## 12. References
- Ryu SDN Framework: https://ryu-sdn.org
- Mininet: http://mininet.org
- Open vSwitch: https://docs.openvswitch.org
- OpenFlow Switch Specification 1.3
- RFC 3550 (RTP), interarrival jitter calculation
