#!/usr/bin/env python3
"""
Ryu controller for Project 17 -- Step 5: dynamic SDN logic.

GAME_MODE env var:
  baseline : plain learning switch, no prioritization.
  static   : every UDP-5005 flow always goes into QoS queue 1 (Step 4 behaviour).
             (also accepted: "priority")
  dynamic  : (default) the controller reacts to events at runtime:
     1. REGISTRATION-DRIVEN ADMISSION: the controller inspects the first game
        packets (punted to it). A host that sends a REGISTER message is added to
        the player table. Only registered hosts may use UDP 5005.
     2. UNAUTHORIZED SENDER BLOCKING: an unregistered host sending to UDP 5005
        gets a drop rule installed (expires after BLOCK_SECS, then re-evaluated).
     3. CONGESTION-DRIVEN PRIORITIZATION: the controller polls the bottleneck
        port's byte counters every POLL_SECS. When utilization >= 80% it
        declares congestion and promotes all game flows into queue 1; when
        utilization stays < 50% for 3 polls it demotes them again (hysteresis).

Outputs (in the directory where ryu-manager runs):
  controller_events.csv : time, event, detail (REGISTER, BLOCK, CONGESTION_ON/OFF)
  link_util.csv         : time, mbps, utilization, congested (for graphs)

Run:
    GAME_MODE=dynamic  ryu-manager controller.py
    GAME_MODE=static   ryu-manager controller.py
    GAME_MODE=baseline ryu-manager controller.py
"""
import csv
import json
import os
import time

from ryu.base import app_manager
from ryu.controller import ofp_event
from ryu.controller.handler import (CONFIG_DISPATCHER, DEAD_DISPATCHER,
                                    MAIN_DISPATCHER, set_ev_cls)
from ryu.lib import hub
from ryu.lib.packet import ether_types, ethernet, ipv4, packet, udp
from ryu.ofproto import ofproto_v1_3

GAME_PORT = 5005
GAME_QUEUE = 1
MODE = os.environ.get("GAME_MODE", "dynamic").lower()
if MODE == "priority":
    MODE = "static"
if MODE not in ("baseline", "static", "dynamic"):
    MODE = "dynamic"

LINK_MBPS = float(os.environ.get("LINK_MBPS", "10"))   # bottleneck capacity
POLL_SECS = float(os.environ.get("POLL_SECS", "1"))
CONGEST_ON = 0.80       # utilization that triggers congestion
CONGEST_OFF = 0.50      # utilization below which we start to calm down
CLEAR_POLLS = 3         # consecutive calm polls before demoting
BLOCK_SECS = 30         # lifetime of a block rule
# dpid -> port that faces the bottleneck link (see topology.py)
BOTTLENECK_PORT = {1: 5, 2: 3}


class GameSDN(app_manager.RyuApp):
    OFP_VERSIONS = [ofproto_v1_3.OFP_VERSION]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.mac_to_port = {}    # dpid -> {mac: port}
        self.datapaths = {}      # dpid -> datapath
        self.players = {}        # ip -> name (registered players)
        self.game_flows = {}     # key -> spec of installed game flows
        self.congested = False
        self.calm_polls = 0
        self.prev = None         # (time, tx_bytes) of the previous poll

        self.ev_f = open("controller_events.csv", "w", newline="")
        self.ev_w = csv.writer(self.ev_f)
        self.ev_w.writerow(["time", "event", "detail"])
        self.util_f = open("link_util.csv", "w", newline="")
        self.util_w = csv.writer(self.util_f)
        self.util_w.writerow(["time", "mbps", "utilization", "congested"])

        self.logger.info("GAME_MODE = %s", MODE)
        if MODE == "dynamic":
            hub.spawn(self._monitor)

    # ------------------------------------------------------------------
    # helpers
    # ------------------------------------------------------------------
    def event(self, kind, detail):
        self.ev_w.writerow([f"{time.time():.3f}", kind, detail])
        self.ev_f.flush()
        self.logger.info("[%s] %s", kind, detail)

    def add_flow(self, dp, priority, match, actions, idle=0, hard=0):
        ofp, parser = dp.ofproto, dp.ofproto_parser
        inst = [parser.OFPInstructionActions(ofp.OFPIT_APPLY_ACTIONS, actions)]
        dp.send_msg(parser.OFPFlowMod(datapath=dp, priority=priority,
                                      match=match, instructions=inst,
                                      idle_timeout=idle, hard_timeout=hard))

    def install_game_flow(self, dp, spec):
        """(Re)install a game flow; the queue depends on mode and congestion."""
        parser = dp.ofproto_parser
        queued = (MODE == "static") or (MODE == "dynamic" and self.congested)
        queued = queued and spec["out_port"] == BOTTLENECK_PORT.get(dp.id)
        actions = []
        if queued:
            actions.append(parser.OFPActionSetQueue(GAME_QUEUE))
        actions.append(parser.OFPActionOutput(spec["out_port"]))
        match = parser.OFPMatch(in_port=spec["in_port"], eth_type=0x0800,
                                eth_src=spec["src"], eth_dst=spec["dst"],
                                ip_proto=17, **spec["field"])
        # same match + priority => replaces the existing entry's actions
        self.add_flow(dp, 10, match, actions)
        return actions, queued

    def reapply_game_flows(self):
        for spec in self.game_flows.values():
            dp = self.datapaths.get(spec["dpid"])
            if dp is not None:
                self.install_game_flow(dp, spec)

    @staticmethod
    def parse_msg(payload):
        try:
            m = json.loads(payload.decode())
            return m.get("type"), m.get("name", "?")
        except Exception:
            return None, None

    def register(self, ip_src, name):
        if ip_src not in self.players:
            self.players[ip_src] = name
            self.event("REGISTER", f"{name} ({ip_src}) admitted; "
                                   f"players={len(self.players)}")

    def block(self, dp, ip_src):
        parser = dp.ofproto_parser
        match = parser.OFPMatch(eth_type=0x0800, ipv4_src=ip_src,
                                ip_proto=17, udp_dst=GAME_PORT)
        self.add_flow(dp, 20, match, [], hard=BLOCK_SECS)   # no actions = drop
        self.event("BLOCK", f"unregistered sender {ip_src} dropped on "
                            f"s{dp.id} for {BLOCK_SECS}s")

    # ------------------------------------------------------------------
    # congestion monitoring (dynamic mode)
    # ------------------------------------------------------------------
    @set_ev_cls(ofp_event.EventOFPStateChange, [MAIN_DISPATCHER, DEAD_DISPATCHER])
    def on_state_change(self, ev):
        dp = ev.datapath
        if ev.state == MAIN_DISPATCHER:
            self.datapaths[dp.id] = dp
        elif ev.state == DEAD_DISPATCHER:
            self.datapaths.pop(dp.id, None)

    def _monitor(self):
        while True:
            dp = self.datapaths.get(1)      # s1's bottleneck port carries the load
            if dp is not None:
                req = dp.ofproto_parser.OFPPortStatsRequest(
                    dp, 0, dp.ofproto.OFPP_ANY)
                dp.send_msg(req)
            hub.sleep(POLL_SECS)

    @set_ev_cls(ofp_event.EventOFPPortStatsReply, MAIN_DISPATCHER)
    def on_port_stats(self, ev):
        dp = ev.msg.datapath
        if dp.id != 1:
            return
        for st in ev.msg.body:
            if st.port_no != BOTTLENECK_PORT[1]:
                continue
            now = time.time()
            if self.prev is not None:
                dt = now - self.prev[0]
                bps = (st.tx_bytes - self.prev[1]) * 8.0 / dt
                util = bps / (LINK_MBPS * 1e6)
                self.util_w.writerow([f"{now:.3f}", f"{bps / 1e6:.3f}",
                                      f"{util:.3f}", int(self.congested)])
                self.util_f.flush()
                self.update_congestion(util)
            self.prev = (now, st.tx_bytes)

    def update_congestion(self, util):
        if not self.congested:
            if util >= CONGEST_ON:
                self.congested = True
                self.calm_polls = 0
                self.event("CONGESTION_ON",
                           f"bottleneck util {util:.0%}: promoting "
                           f"{len(self.game_flows)} game flows to queue {GAME_QUEUE}")
                self.reapply_game_flows()
        else:
            if util < CONGEST_OFF:
                self.calm_polls += 1
                if self.calm_polls >= CLEAR_POLLS:
                    self.congested = False
                    self.event("CONGESTION_OFF",
                               f"bottleneck util {util:.0%}: demoting game flows")
                    self.reapply_game_flows()
            else:
                self.calm_polls = 0

    # ------------------------------------------------------------------
    # switch connects
    # ------------------------------------------------------------------
    @set_ev_cls(ofp_event.EventOFPSwitchFeatures, CONFIG_DISPATCHER)
    def on_switch_features(self, ev):
        dp = ev.msg.datapath
        ofp, parser = dp.ofproto, dp.ofproto_parser
        to_ctrl = [parser.OFPActionOutput(ofp.OFPP_CONTROLLER,
                                          ofp.OFPCML_NO_BUFFER)]
        self.add_flow(dp, 0, parser.OFPMatch(), to_ctrl)      # table-miss
        if MODE != "baseline":
            # punt game packets so the controller can classify them
            for field in ("udp_dst", "udp_src"):
                match = parser.OFPMatch(eth_type=0x0800, ip_proto=17,
                                        **{field: GAME_PORT})
                self.add_flow(dp, 5, match, to_ctrl)
        self.logger.info("switch s%s connected", dp.id)

    # ------------------------------------------------------------------
    # packet-in
    # ------------------------------------------------------------------
    @set_ev_cls(ofp_event.EventOFPPacketIn, MAIN_DISPATCHER)
    def on_packet_in(self, ev):
        msg = ev.msg
        dp = msg.datapath
        ofp, parser = dp.ofproto, dp.ofproto_parser
        in_port = msg.match["in_port"]

        pkt = packet.Packet(msg.data)
        eth = pkt.get_protocols(ethernet.ethernet)[0]
        if eth.ethertype == ether_types.ETH_TYPE_LLDP:
            return

        ip = pkt.get_protocol(ipv4.ipv4)
        u = pkt.get_protocol(udp.udp)
        is_game = bool(MODE != "baseline" and ip and u
                       and GAME_PORT in (u.src_port, u.dst_port))

        dst, src = eth.dst, eth.src
        table = self.mac_to_port.setdefault(dp.id, {})
        table[src] = in_port
        out_port = table.get(dst, ofp.OFPP_FLOOD)
        actions = [parser.OFPActionOutput(out_port)]

        if is_game:
            # ---- dynamic admission control (client -> server direction) ----
            if MODE == "dynamic" and u.dst_port == GAME_PORT:
                payload = b""
                for p in pkt.protocols:
                    if isinstance(p, (bytes, bytearray)):
                        payload = bytes(p)
                mtype, name = self.parse_msg(payload)
                if mtype == "REGISTER":
                    self.register(ip.src, name)
                elif ip.src not in self.players:
                    self.block(dp, ip.src)
                    return                      # drop this packet

            if out_port != ofp.OFPP_FLOOD:
                fname = "udp_dst" if u.dst_port == GAME_PORT else "udp_src"
                spec = {"dpid": dp.id, "in_port": in_port, "src": src,
                        "dst": dst, "out_port": out_port,
                        "field": {fname: GAME_PORT}}
                self.game_flows[(dp.id, in_port, src, dst, fname)] = spec
                actions, queued = self.install_game_flow(dp, spec)
                self.logger.info("GAME flow s%s %s->%s %s %s", dp.id, ip.src,
                                 ip.dst, fname,
                                 "queue 1" if queued else "plain")
        elif out_port != ofp.OFPP_FLOOD:
            match = parser.OFPMatch(in_port=in_port, eth_dst=dst, eth_src=src)
            self.add_flow(dp, 1, match, actions, idle=30)

        data = msg.data if msg.buffer_id == ofp.OFP_NO_BUFFER else None
        dp.send_msg(parser.OFPPacketOut(datapath=dp, buffer_id=msg.buffer_id,
                                        in_port=in_port, actions=actions,
                                        data=data))
