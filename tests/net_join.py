#!/usr/bin/env python3
"""Joining a network ends as connected or failed, also when the radio refuses connect(), and
a scan or a switched-off auto-connect ends the join under way.

  python3 tests/net_join.py [NET_PY]

On the ESP32 port WLAN.connect() raises OSError when the radio refuses the new config,
e.g. "Wifi Internal State Error" while MicroPython is still reconnecting after a dropped
link. With a fake station interface that does the same it checks that:
- a refused connect() leaves the status "failed", and the error still reaches the caller;
- auto_connect goes on to the next saved network after a refused one;
- a join started while that reconnect runs stops it first, and connects.

The radio also refuses to scan while it joins, and the port answers that with an empty list.
So it checks that:
- a scan during an auto-connect lists the networks, ends the auto-connect at once and notes
  that it did; auto_connect's own scan does not end the auto-connect itself;
- give_up() (auto-connect switched off) ends it too, on the network in range as well, and so
  does disable(), which must leave the radio off; auto-connect off stops it between networks.

It prints one line, or the cases that fail, and exits 1. CPython only, no dependency;
NET_PY defaults to src/traboda/net.py.
"""

import asyncio
import os
import sys
import types

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
JOIN_MS = 600       # a reachable network joins this long after connect()


class WLAN:
    """A station interface on a fake clock. nets maps an SSID to "ok" (joins), "down"
    (never joins) or "refuse" (connect() raises); reconnecting models the retries
    MicroPython runs after a dropped link, which make connect() raise until disconnect()."""

    def __init__(self, clock, nets, reconnecting=False):
        self.clock = clock
        self.nets = nets
        self.reconnecting = reconnecting
        self.on = reconnecting
        self.target = None
        self.since = 0
        self.busy = 0           # a disconnect still under way refuses scans until then
        self.log = []

    def active(self, v=None):
        if v is None:
            return self.on
        self.on = bool(v)
        if not v:
            self.target = None

    def connect(self, ssid, key=None):
        self.log.append("connect " + ssid)
        if self.reconnecting or self.nets.get(ssid) == "refuse":
            raise OSError("Wifi Internal State Error")
        self.target, self.since = ssid, self.clock[0]

    def scan(self):
        self.log.append("scan")
        if self.reconnecting or self.target and not self.isconnected() \
                or self.clock[0] < self.busy:
            return []
        return [(n.encode(), b"", 6, -50, 3, False) for n in self.nets]

    def disconnect(self):
        self.log.append("disconnect")
        if not self.on:
            raise OSError("Wifi Not Started")
        if self.target or self.reconnecting:
            self.busy = self.clock[0] + 50
        self.target = None
        self.reconnecting = False

    def isconnected(self):
        return self.nets.get(self.target) == "ok" and self.clock[0] - self.since >= JOIN_MS


def load(path, nets, saved=(), reconnecting=False):
    """net from path, with settings stubbed, a fake clock and the radio already built."""
    pkg = types.ModuleType("traboda")
    pkg.__path__ = []
    st = types.ModuleType("traboda.settings")
    st.data = {"wifi": [[n, "password1"] for n in saved]}
    st.get = st.data.get
    pkg.settings = st
    sys.modules["traboda"], sys.modules["traboda.settings"] = pkg, st
    mod = types.ModuleType("traboda.net")
    mod.__package__ = "traboda"
    with open(path) as f:
        exec(compile(f.read(), path, "exec"), mod.__dict__)
    clock = [0]

    async def sleep_ms(ms):
        clock[0] += ms
        await asyncio.sleep(0)

    mod.time = types.SimpleNamespace(ticks_ms=lambda: clock[0], ticks_diff=lambda a, b: a - b,
                                     sleep_ms=lambda ms: clock.__setitem__(0, clock[0] + ms))
    mod.asyncio = types.SimpleNamespace(sleep_ms=sleep_ms)
    mod.wlan = WLAN(clock, nets, reconnecting)
    return mod


async def outcome(coro):
    try:
        return await asyncio.wait_for(coro, 5)
    except TimeoutError:        # before OSError: TimeoutError is one of its subclasses
        return "hung"
    except OSError as e:
        return "raised " + str(e)


async def during(net, act, at=300):
    """What auto_connect() returns when act() comes `at` ms into it, and what act() returned."""
    task = asyncio.create_task(outcome(net.auto_connect(use_scan=False)))
    while net.wlan.clock[0] < at:
        await asyncio.sleep(0)
    got = act()
    return await task, got


async def cases(path):
    bad = []

    net = load(path, {"Casa": "refuse"})
    got = await outcome(net.connect("Casa", "password1"))
    if not str(got).startswith("raised") or net.status != "failed":
        bad.append("connect() refused by the radio: %r, status %r (want the error, 'failed')"
                   % (got, net.status))

    net = load(path, {"Casa": "refuse", "Ufficio": "ok"}, saved=["Casa", "Ufficio"])
    got = await outcome(net.auto_connect(use_scan=False))
    if got is not True or net.ssid != "Ufficio" or net.status != "connected":
        bad.append("auto_connect after a refused network: %r, status %r, ssid %r "
                   "(want True on Ufficio)" % (got, net.status, net.ssid))

    net = load(path, {"Casa": "refuse", "Ufficio": "refuse"}, saved=["Casa", "Ufficio"])
    got = await outcome(net.auto_connect(use_scan=False))
    tried = [e for e in net.wlan.log if e.startswith("connect")]
    if got is not False or net.status != "failed" or len(tried) != 2:
        bad.append("auto_connect, every network refused: %r, status %r, %s "
                   "(want False, 'failed', both tried)" % (got, net.status, tried))

    net = load(path, {"Casa": "down", "Ufficio": "ok"}, reconnecting=True)
    got = await outcome(net.connect("Ufficio", "password1"))
    if got is not True or net.status != "connected":
        bad.append("join during a reconnect after a dropped link: %r, status %r "
                   "(want True: the reconnect is stopped first)" % (got, net.status))

    net = load(path, {"Casa": "down"})
    got = await outcome(net.connect("Casa", "password1"))
    if got is not False or net.status != "failed":
        bad.append("join that times out: %r, status %r (want False, 'failed')"
                   % (got, net.status))

    far = {"Casa": "down", "Ufficio": "down", "Bar": "ok"}
    net = load(path, far, saved=["Casa", "Ufficio"])
    joined, seen = await during(net, net.scan)
    if [e[0] for e in seen] != list(far):
        bad.append("scan while joining: %r (want %s)" % (seen, list(far)))
    if joined is not False or net.status != "failed" or "connect Ufficio" in net.wlan.log:
        bad.append("auto_connect cut by a scan: %r, status %r, %s (want False, 'failed', the "
                   "next network left alone)" % (joined, net.status, net.wlan.log))
    if not net.interrupted:
        bad.append("a scan that cut an auto-connect did not note it")

    net = load(path, far)
    if not net.scan() or net.interrupted:
        bad.append("scan with nothing to cut: interrupted %r (want False)" % net.interrupted)

    net = load(path, {"Casa": "ok"}, reconnecting=True)
    net.status = "connected"                    # the link dropped, the port tries again
    if not net.scan() or not net.interrupted or net.status != "failed":
        bad.append("scan during a reconnect: status %r, interrupted %r (want the networks, "
                   "'failed', True)" % (net.status, net.interrupted))

    net = load(path, {"Casa": "ok"}, saved=["Casa"])
    got = await outcome(net.auto_connect())
    if got is not True or net.status != "connected" or net.interrupted:
        bad.append("auto_connect after its own scan: %r, status %r, interrupted %r (want True)"
                   % (got, net.status, net.interrupted))

    net = load(path, {"Casa": "ok", "Bar": "ok"}, saved=["Casa", "Bar"])
    joined, _ = await during(net, net.give_up)
    if joined is not False or net.connected() or net.status != "failed":
        bad.append("give_up() during a join in range: %r, connected %r, status %r (want False, "
                   "not connected, 'failed')" % (joined, net.connected(), net.status))

    net = load(path, far, saved=["Casa", "Bar"])
    joined, _ = await during(net, net.disable)
    if joined is not False or net.wlan.on or net.status != "off":
        bad.append("disable() during an auto_connect: %r, radio on %r, status %r (want False, "
                   "off, 'off')" % (joined, net.wlan.on, net.status))

    net = load(path, far, saved=["Casa", "Bar"])
    joined, _ = await during(net, lambda: net.settings.data.update(wifi_auto=False))
    if joined is not False or net.connected() or net.status != "failed":
        bad.append("auto-connect switched off between networks: %r, status %r (want False, "
                   "'failed')" % (joined, net.status))
    return bad


def main():
    path = sys.argv[1] if len(sys.argv) > 1 else os.path.join(ROOT, "src/traboda/net.py")
    bad = asyncio.run(cases(path))
    if bad:
        print("net_join: FAIL: " + "; ".join(bad))
        sys.exit(1)
    print("net_join: refused, reconnecting and timed-out joins, joins cut by a scan or given up: ok")


if __name__ == "__main__":
    main()
