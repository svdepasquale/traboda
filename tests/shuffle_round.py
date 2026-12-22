#!/usr/bin/env python3
"""Shuffle and repeat follow the rule in Player's docstring, in every reachable state.

  python3 tests/shuffle_round.py [PLAYER_PY]

For queues of 1 to 4 tracks it explores, breadth first, every state the player reaches
through load (at each track), next by key, a track's end, prev (at once and after 3 s),
play/pause, stop, the Shuffle and Ripeti toggles and the deletion of each queued file,
taking every value random.randrange can return. At each step what the player plays must
be exactly what the rule, written out below in rule(), allows: every track it lets come
next must be able to come, and nothing else. From every state with Shuffle on and Ripeti off it also
lets the tracks end by themselves: each may play once, then the music stops on the last.

Then, with every choice of files that cannot be played, it lets a track end and ticks the
player as the core does: the music must reach a playable track the rule allows, or stop
after a bounded number of tries when none is left; a bad track the user picked must keep its
error and nothing else may start.

It prints one line, or the rule broken and the shortest sequence of steps that breaks it,
and exits 1. CPython only, no dependency; PLAYER_PY defaults to src/traboda/player.py,
which must have remove(); another file without it is checked without deletes.
"""

import os
import random
import sys
import types
from collections import deque

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SIZES = (1, 2, 3, 4)
DRAWS = 3           # random draws per step; a rejection loop that draws more is cut there

PICK = "next picks at random among the tracks still to play this round, never the one playing"
STOP = ("at a track's end with repeat off, once every track has had its turn, the music "
        "stops and the last track stays loaded")
ROUND = ("when every track has had its turn, a key or repeat on starts a new round: "
         "every track but the one just heard can come")
SEQ = ("with shuffle off, next goes through the queue in order, wraps on a key or with "
       "repeat on, and stops at the end otherwise")
ONE = "with one track, shuffle changes nothing"
AGAIN = "prev after 3 s starts the track again and the round does not change"
PREV = "prev goes to the track before in the queue; with shuffle on the track left has played"
LOAD = "load() plays the track asked and starts a new round"
KEEP = "play, pause, stop and the Shuffle and Ripeti toggles keep the round"
REMOVE = ("remove() drops a deleted file and the others keep their turns; removing the "
          "track playing unloads the queue")
RUN_OUT = ("with shuffle on and repeat off, tracks ending by themselves play each track at "
           "most once, then the music stops and the last track stays loaded")
SKIP = ("a track that cannot be played, reached at another's end, is skipped; when no track "
        "of the queue plays, the music stops")
PICKED = "a track the user picked that cannot be played keeps its error, and nothing starts"


class Cut(Exception):
    pass


class Audio:
    """Records what the player asks: play, pause, resume, stop."""

    def __init__(self, state):
        self.playing = state != "off"
        self.paused = state == "paused"
        self.ended = False
        self.error = None
        self.bad = ()           # files that cannot be played
        self.elapsed = 0
        self.log = []

    def play(self, path):
        self.error = "bad file" if path in self.bad else None
        self.playing, self.paused, self.ended = self.error is None, False, False
        self.log.append("play " + path)

    def toggle(self):
        if self.playing:
            self.paused = not self.paused
            self.log.append("pause" if self.paused else "resume")

    def stop(self):
        self.playing = self.paused = False
        self.log.append("stop")

    def state(self):
        return "paused" if self.paused else "on" if self.playing else "off"


def player_class(path):
    """Player from path, with settings stubbed and random.randrange under the test's control."""
    pkg = types.ModuleType("traboda")
    pkg.__path__ = []
    st = types.ModuleType("traboda.settings")
    st.get = {"shuffle": False, "repeat": True}.get
    pkg.settings = st
    sys.modules["traboda"], sys.modules["traboda.settings"] = pkg, st
    mod = types.ModuleType("traboda.player")
    mod.__package__ = "traboda"
    with open(path) as f:
        exec(compile(f.read(), path, "exec"), mod.__dict__)
    rnd = types.SimpleNamespace(randrange=None)
    mod.random = rnd
    return mod.Player, rnd


def freeze(p):
    items = []
    for k, v in sorted(p.__dict__.items()):
        if k == "audio":
            continue
        if isinstance(v, list):
            v = ("list", tuple(v))
        elif isinstance(v, set):
            v = ("set", frozenset(v))
        items.append((k, v))
    return tuple(items)


def thaw(P, frozen, audio):
    p = P.__new__(P)
    for k, v in frozen:
        if type(v) is tuple:
            v = list(v[1]) if v[0] == "list" else set(v[1])
        setattr(p, k, v)
    p.audio = audio
    return p


def apply(p, a, op, names):
    """One step, as the callers make it (core, the Walkman, Files)."""
    if op.startswith("load@"):
        p.load(names, int(op[5:]))
    elif op == "next":
        p.next()
    elif op == "end":                       # the stream ran out; the core's tick() follows
        a.playing = a.paused = False
        a.ended = True
        p.tick()
    elif op in ("prev", "prev>3s"):
        a.elapsed = 5 if op == "prev>3s" else 0
        p.prev()
    elif op == "play/pause":
        p.play_pause()
    elif op == "stop":
        p.stop()
    elif op.startswith("Shuffle "):
        p.shuffle = op.endswith(" on")
    elif op.startswith("Ripeti "):
        p.repeat = op.endswith(" on")
    elif op.startswith("delete "):
        path = op[7:]
        if p.current == path:               # Files stops the track before deleting its file
            p.stop()
        p.remove(path)


def outcomes(P, rnd, ps, au, op, names):
    """Every outcome of one step over every value randrange can return:
    {(queue, index, shuffle, repeat, audio, log): {player states}}."""
    got = {}
    scripts = [[]]
    while scripts:
        script = scripts.pop()
        draws = []

        def randrange(k, script=script, draws=draws):
            if len(draws) >= DRAWS:
                raise Cut
            if k <= 0:
                raise ValueError("randrange(%d)" % k)
            draws.append(k)
            return script[len(draws) - 1] if len(draws) <= len(script) else 0

        rnd.randrange = randrange
        a = Audio(au)
        p = thaw(P, ps, a)
        try:
            apply(p, a, op, names)
            done = True
        except Cut:
            done = False
        for j in range(len(script), len(draws)):
            for v in range(1, draws[j]):
                scripts.append(script + [0] * (j - len(script)) + [v])
        if done:
            key = (tuple(p.queue), p.index, bool(p.shuffle), bool(p.repeat), a.state(),
                   tuple(a.log))
            got.setdefault(key, set()).add(freeze(p))
    return got


def ops(m, names, deletes):
    q, i, heard, sh, rep, au = m
    for s in range(len(names)):
        yield "load@%d" % s
    yield "Shuffle " + ("off" if sh else "on")
    yield "Ripeti " + ("off" if rep else "on")
    if 0 <= i < len(q):                     # every caller checks loaded
        yield "next"
        if au == "on":
            yield "end"
        yield "prev"
        yield "prev>3s"
        yield "play/pause"
        yield "stop"
    if deletes:
        for t in q:
            yield "delete " + t


def rule(m, op, names):
    """The rule: (statement, [(model state after, audio log)]). Model state: (queue, index,
    tracks the round has moved on from, shuffle, repeat, audio)."""
    q, i, heard, sh, rep, au = m
    n = len(q)
    if op.startswith("load@"):
        s = int(op[5:])
        return LOAD, [((tuple(names), s, frozenset(), sh, rep, "on"), ("play " + names[s],))]
    if op in ("next", "end"):
        auto = op == "end"
        if sh and n > 1:
            done = heard | {i}
            left = [k for k in range(n) if k not in done]
            if left:
                return PICK, [((q, k, done, sh, rep, "on"), ("play " + q[k],)) for k in left]
            if auto and not rep:
                return STOP, [((q, i, done, sh, rep, "off"), ("stop",))]
            return ROUND, [((q, k, frozenset(), sh, rep, "on"), ("play " + q[k],))
                           for k in range(n) if k != i]
        why = ONE if sh else SEQ
        if i + 1 < n:
            k = i + 1
        elif rep or not auto:
            k = 0
        else:                               # a stop is not a move: the round stays
            return why, [((q, i, heard, sh, rep, "off"), ("stop",))]
        return why, [((q, k, heard if sh else frozenset(), sh, rep, "on"), ("play " + q[k],))]
    if op == "prev>3s" and au != "off":
        return AGAIN, [((q, i, heard, sh, rep, "on"), ("play " + q[i],))]
    if op in ("prev", "prev>3s"):
        k = (i - 1) % n
        h = heard | {i} if sh else frozenset()
        return PREV, [((q, k, h, sh, rep, "on"), ("play " + q[k],))]
    if op == "play/pause":
        au2, log = {"off": ("on", "play " + q[i]), "on": ("paused", "pause"),
                    "paused": ("on", "resume")}[au]
        return KEEP, [((q, i, heard, sh, rep, au2), (log,))]
    if op == "stop":
        return KEEP, [((q, i, heard, sh, rep, "off"), ("stop",))]
    if op.startswith("Shuffle "):
        return KEEP, [((q, i, heard, op.endswith(" on"), rep, au), ())]
    if op.startswith("Ripeti "):
        return KEEP, [((q, i, heard, sh, op.endswith(" on"), au), ())]
    t = op[7:]                              # delete
    keep = [k for k in range(n) if q[k] != t]
    gone = 0 <= i < n and q[i] == t
    m2 = (tuple(q[k] for k in keep), keep.index(i) if i in keep else -1,
          frozenset(j for j, k in enumerate(keep) if k in heard), sh, rep,
          "off" if gone else au)
    return REMOVE, [(m2, ("stop",) if gone else ())]


def run_out(P, rnd, ps, m, names):
    """With shuffle on and repeat off, lets tracks end by themselves until the music stops.
    None, or the ends that broke the rule."""
    q, i = m[0], m[1]
    todo = [(ps, (q[i],))]
    while todo:
        ps1, heard = todo.pop()
        got = outcomes(P, rnd, ps1, "on", "end", names)
        if not got:
            return heard, "more than %d random draws" % DRAWS
        for (q2, i2, _, _, au, log), pss in got.items():
            if log == ("stop",) and q2 == q and q2[i2] == heard[-1] and au == "off":
                continue
            if len(log) != 1 or not log[0].startswith("play ") or log[0][5:] in heard:
                return heard, "; ".join(log) or "nothing"
            for ps2 in pss:
                todo.append((ps2, heard + (log[0][5:],)))
    return None


def end(p, a):
    """The track runs to its end, then the core ticks the player until it settles: the tracks
    tried, or None when they do not stop within twice the queue."""
    a.playing, a.ended, a.log = False, True, []
    for _ in range(2 * len(p.queue) + 2):
        n = len(a.log)
        p.tick()
        if len(a.log) == n:
            return [e[5:] for e in a.log if e.startswith("play ")]
    return None


def unplayable(P, rnd):
    """(checks, None) or (checks, failure text) for queues with files that cannot be played."""
    checks = 0
    for n in SIZES:
        names = ["t%d" % k for k in range(n)]
        for mask in range(1, 2 ** n):
            bad = [t for k, t in enumerate(names) if mask >> k & 1]
            for mode in range(4 * n * 6):
                sh, rep, start = bool(mode & 1), bool(mode & 2), mode // 4 % n
                rnd.randrange = random.Random(mode).randrange
                a = Audio("off")
                p = P(a)
                p.shuffle, p.repeat = sh, rep
                what = "%s, bad: %s, shuffle %s, repeat %s, from %s" % (
                    " ".join(names), " ".join(bad), sh, rep, names[start])
                checks += 1
                if mode & 1:                    # bad from the start, or once the music plays
                    a.bad = bad
                p.load(names, start)
                if a.error:
                    p.tick()
                    p.tick()
                    if a.log != ["play " + names[start]] or not a.error:
                        return checks, "%s\n  %s: %s" % (PICKED, what, "; ".join(a.log))
                    continue
                a.bad = bad
                good = [t for t in names if t not in bad]
                for _ in range(1 if not rep else 3 * n):    # with repeat on it goes on for ever
                    if sh:
                        left = good if rep else [t for t in good if t != names[start]]
                    else:                       # the first good one after it, in queue order
                        i = p.index + 1
                        left = [t for t in names[i:] + (names[:i] if rep else []) if t in good][:1]
                    tried = end(p, a)
                    if tried is None or a.playing != bool(left) \
                            or left and p.current not in left:
                        return checks, "%s\n  %s: tried %s, then %s" % (
                            SKIP, what, "without end" if tried is None else " ".join(tried)
                            or "nothing", "plays " + p.current if a.playing else "stopped")
                    if not a.playing:
                        break
                p.next()                        # the user's key: back on, or a bad pick
                a.log = []
                p.tick()
                if a.log:
                    return checks, "%s\n  %s, then next: %s" % (PICKED, what, "; ".join(a.log))
    return checks, None


def show(key):
    q, i, sh, rep, au, log = key
    return "%s [queue %s, at %d, %s]" % ("; ".join(log) or "nothing", " ".join(q) or "-", i, au)


def explore(P, rnd, n, deletes):
    """(states, checks, None) or (states, checks, failure text)."""
    names = tuple("t%d" % k for k in range(n))
    seen = set()
    todo = deque()
    for sh in (False, True):
        for rep in (False, True):
            p = P(Audio("off"))
            p.shuffle, p.repeat = sh, rep
            node = (freeze(p), ((), -1, frozenset(), sh, rep, "off"))
            seen.add(node)
            todo.append((node, ("Shuffle " + ("on" if sh else "off"),
                                "Ripeti " + ("on" if rep else "off"))))
    checks = 0
    while todo:
        (ps, m), steps = todo.popleft()
        q, i, heard, sh, rep, au = m
        if sh and not rep and au == "on" and 0 <= i < len(q):
            checks += 1
            try:
                bad = run_out(P, rnd, ps, m, names)
            except Exception as e:
                bad = ((), "raised %r" % e)
            if bad:
                return len(seen), checks, "%s\n  steps: %s, then the tracks end: %s, then %s" % (
                    RUN_OUT, ", ".join(steps), " ".join(bad[0]), bad[1])
        for op in ops(m, names, deletes):
            checks += 1
            why, allowed = rule(m, op, names)
            want = {}
            for m2, log in allowed:
                want[(m2[0], m2[1], m2[3], m2[4], m2[5], log)] = m2
            try:
                got = outcomes(P, rnd, ps, au, op, names)
            except Exception as e:
                return len(seen), checks, "%s\n  steps: %s\n  raised %r" % (
                    why, ", ".join(steps + (op,)), e)
            if set(got) != set(want):
                return len(seen), checks, "%s\n  steps: %s\n  allowed: %s\n  got:     %s" % (
                    why, ", ".join(steps + (op,)),
                    " | ".join(show(k) for k in sorted(want)),
                    " | ".join(show(k) for k in sorted(got)) or "no end within %d draws" % DRAWS)
            for key, pss in got.items():
                for ps2 in pss:
                    node = (ps2, want[key])
                    if node not in seen:
                        seen.add(node)
                        todo.append((node, steps + (op,)))
    return len(seen), checks, None


def main():
    path = sys.argv[1] if len(sys.argv) > 1 else os.path.join(ROOT, "src/traboda/player.py")
    P, rnd = player_class(path)
    deletes = hasattr(P, "remove")
    if not deletes and len(sys.argv) == 1:
        print("shuffle_round: FAIL: Player has no remove(), which Files calls on a delete")
        sys.exit(1)
    states = checks = 0
    for n in SIZES:
        s, c, bad = explore(P, rnd, n, deletes)
        states += s
        checks += c
        if bad:
            print("shuffle_round: FAIL with %d track%s: %s" % (n, "s" if n > 1 else "", bad))
            sys.exit(1)
    c, bad = unplayable(P, rnd)
    if bad:
        print("shuffle_round: FAIL with files that cannot be played: %s" % bad)
        sys.exit(1)
    print("shuffle_round: queues of %d-%d tracks, %d states, %d checks%s, %d with files that "
          "cannot be played: ok" % (SIZES[0], SIZES[-1], states, checks,
                                    "" if deletes else " (no remove(): no deletes)", c))


if __name__ == "__main__":
    main()
