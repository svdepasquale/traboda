#!/usr/bin/env python3
"""The countdown the core keeps for Clock follows its docstring, also across a ticks wrap.

  python3 tests/countdown.py [COUNTDOWN_PY]

It runs fixed cases, then 20000 random sequences of start, pause, reset, set_total, expire
and time passing, from start times on both sides of the ticks_ms wrap (MicroPython's
ticks count modulo 2**30). After every step the state and the time left must match a
model kept in plain milliseconds, which never wraps, and expire() must be True exactly
on the step where a running countdown reaches zero, whoever calls it.

It prints one line, or the cases that fail, and exits 1. CPython only, no dependency;
COUNTDOWN_PY defaults to src/traboda/countdown.py.
"""

import os
import random
import sys
import types

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PERIOD = 1 << 30            # MicroPython's ticks period on the ESP32 and the unix port


def ticks_add(t, d):
    return (t + d) % PERIOD


def ticks_diff(a, b):
    return (a - b + PERIOD // 2) % PERIOD - PERIOD // 2


def load(path):
    mod = types.ModuleType("countdown")
    with open(path) as f:
        exec(compile(f.read(), path, "exec"), mod.__dict__)
    mod.time = types.SimpleNamespace(ticks_add=ticks_add, ticks_diff=ticks_diff)
    return mod


class Model:
    """What the docstring promises, on a clock that never wraps."""

    def __init__(self, m, total_s):
        self.m = m
        self.state = m.IDLE
        self.total = max(m.MIN_S, min(m.MAX_S, total_s))
        self.left = self.total * 1000
        self.end = 0

    def remaining(self, t):
        return max(0, self.end - t) if self.state == self.m.RUN else self.left


def fixed(m):
    bad = []
    c = m.Countdown(1)
    if (c.state, c.total, c.left) != (m.IDLE, m.MIN_S, m.MIN_S * 1000):
        bad.append("Countdown(1): %r, want idle at the %d s minimum"
                   % ((c.state, c.total), m.MIN_S))
    c = m.Countdown(10 ** 6)
    if c.total != m.MAX_S:
        bad.append("Countdown(10**6): total %d, want %d" % (c.total, m.MAX_S))
    c = m.Countdown(5)
    c.start(100)
    if c.expire(5099) or c.state != m.RUN:
        bad.append("rang 1 ms early")
    if not c.expire(5100) or c.state != m.RING or c.remaining(5100) != 0:
        bad.append("did not ring at zero")
    if c.expire(5100) or c.expire(9000):
        bad.append("expire() True again after it rang: the core and Clock would both act")
    if not c.pending():
        bad.append("pending() False while it rings")
    c.start(9000)
    c.pause(9000)
    c.set_total(60)
    if c.state != m.RING or c.total != 5:
        bad.append("start, pause or set_total changed a ringing countdown")
    c.reset()
    if (c.state, c.left, c.pending()) != (m.IDLE, 5000, False):
        bad.append("reset: %r, want idle with the full duration" % ((c.state, c.left),))
    return bad


def random_runs(m, runs=20000, seed=1):
    rnd = random.Random(seed)
    for run in range(runs):
        t = rnd.choice((0, PERIOD - rnd.randrange(1, 400000), rnd.randrange(PERIOD)))
        abs_t = 10 ** 9                      # the model's clock, far from any wrap
        total = rnd.choice((1, 5, 7, 60, 300, 6000))
        c, ref = m.Countdown(total), Model(m, total)
        steps = []
        for _ in range(rnd.randrange(1, 25)):
            op = rnd.choice(("start", "pause", "reset", "set", "expire", "wait", "wait", "wait"))
            if op == "wait":
                d = rnd.choice((1, 999, 1000, 4999, 5000, 60000, rnd.randrange(400000)))
                t, abs_t = ticks_add(t, d), abs_t + d
                steps.append("wait %d" % d)
                continue
            if op == "set":
                s = rnd.choice((0, 5, 61, 6000))
                c.set_total(s)
                if ref.state == m.IDLE:
                    ref.total = max(m.MIN_S, min(m.MAX_S, s))
                    ref.left = ref.total * 1000
                steps.append("set_total %d" % s)
            elif op == "start":
                c.start(t)
                if ref.state in (m.IDLE, m.PAUSE):
                    ref.end, ref.state = abs_t + ref.left, m.RUN
                steps.append("start")
            elif op == "pause":
                c.pause(t)
                if ref.state == m.RUN:
                    ref.left, ref.state = ref.remaining(abs_t), m.PAUSE
                steps.append("pause")
            elif op == "reset":
                c.reset()
                ref.state, ref.left = m.IDLE, ref.total * 1000
                steps.append("reset")
            else:
                got = c.expire(t)
                want = ref.state == m.RUN and ref.end <= abs_t
                if want:
                    ref.state, ref.left = m.RING, 0
                steps.append("expire")
                if got != want:
                    return "run %d: expire() %r, want %r after %s" % (run, got, want, steps)
            if (c.state, c.total, c.remaining(t)) != (ref.state, ref.total, ref.remaining(abs_t)):
                return ("run %d from ticks %d: %s, remaining %d, want %s, %d after %s"
                        % (run, t, m.NAMES[c.state], c.remaining(t), m.NAMES[ref.state],
                           ref.remaining(abs_t), steps))
            if c.pending() != (ref.state != m.IDLE):
                return "run %d: pending() %r in %s" % (run, c.pending(), m.NAMES[c.state])
    return None


def main():
    path = sys.argv[1] if len(sys.argv) > 1 else os.path.join(ROOT, "src/traboda/countdown.py")
    m = load(path)
    bad = fixed(m)
    err = random_runs(m)
    if err:
        bad.append(err)
    if bad:
        print("countdown: %d case(s) fail" % len(bad))
        for b in bad:
            print("  - " + b)
        sys.exit(1)
    print("countdown: fixed cases and 20000 random runs across the ticks wrap: ok")


if __name__ == "__main__":
    main()
