#!/usr/bin/env python3
"""tools/companion.py: the figures it sends, and the keys it takes from the badge.

  python3 tests/companion_tool.py

On Linux the CPU load must be what the machine did since the last reading, from /proc/stat,
and the RAM what /proc/meminfo calls neither free nor reclaimable; without /proc (macOS)
they still come from ps and vm_stat.

From the badge only three exact lines count, however they are cut up or mixed with other
output: each is one fixed command to the player last reported, which is asked only if it is
running, and fresh figures follow at once. Without a player, or left over from before the
session, they do nothing. The commands, /proc and the port are stand-ins. CPython only, no
dependency.
"""

import os
import shutil
import sys
import tempfile
import types

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))

import companion  # noqa: E402

PS = "  1.5 /sbin/init\n 40.0 /usr/bin/server\n  0,5 /Applications/Music.app/Contents/MacOS/Music\n"
COMMANDS = {
    "ps": PS,
    "vm_stat": "Mach Virtual Memory Statistics: (page size of 16384 bytes)\n"
               "Anonymous pages:                         200000.\n"
               "Pages purgeable:                          10000.\n"
               "Pages wired down:                         50000.\n"
               "Pages occupied by compressor:             22144.\n",
    "sysctl": "8589934592\n",
}


def check(got, want, what):
    if got != want:
        sys.exit("companion_tool: FAIL: %s: %r, not %r" % (what, got, want))


def linux(proc):
    def stat(*times):
        with open(os.path.join(proc, "stat"), "w") as f:
            f.write("cpu  %s\ncpu0 1 1 1 1 1 1 1 1 1 1\nintr 5\n" % " ".join(map(str, times)))

    waits = []

    def sleep(seconds):                 # the machine works while the tool waits
        waits.append(seconds)
        stat(1100, 50, 300, 8150, 400, 0, 0, 0, 70, 0)

    companion.time.sleep = sleep
    stat(1000, 50, 300, 8000, 350, 0, 0, 0, 0, 0)       # 100 busy, 150 idle, 50 waiting for I/O
    cpu, names = companion.processes()
    check(round(cpu, 1), 33.3, "the first load")
    check(len(waits) == 1 and waits[0] <= 0.5, True, "one short wait for it")
    check(names, {"init", "server", "Music"}, "the running programs")
    stat(1190, 50, 300, 8160, 400, 0, 0, 0, 90, 0)
    check(round(companion.processes()[0], 1), 90.0, "the load since the reading before")
    stat(1190, 50, 300, 8270, 395, 0, 0, 0, 90, 0)      # iowait can go back
    check(round(companion.processes()[0], 1), 0.0, "the load of an idle machine")
    stat(1200, 50, 300, 8270, 380, 0, 0, 0, 90, 0)
    check(0 <= companion.processes()[0] <= 100, True, "a load within 0 and 100")
    check(len(waits), 1, "waits, the later loads needing none")
    with open(os.path.join(proc, "meminfo"), "w") as f:
        f.write("MemTotal:       16000000 kB\nMemFree:          500000 kB\n"
                "MemAvailable:   12000000 kB\nBuffers:          100000 kB\n")
    check(companion.memory(), 25.0, "the RAM")


def macos():
    companion.time.sleep = lambda seconds: sys.exit("companion_tool: FAIL: a wait without /proc")
    cpu, names = companion.processes()
    check(round(cpu * (os.cpu_count() or 1), 1), 42.0, "the load ps adds up to")
    check("Music" in names, True, "Music among the running programs")
    check(companion.memory(), 50.0, "the RAM vm_stat adds up to")


class Port:
    """A serial port: what each poll of in_waiting finds arrived, then the badge is gone."""

    def __init__(self, before, polls):
        self.pending, self.polls = before, list(polls)
        self.sent = []

    @property
    def in_waiting(self):
        if not self.polls:
            raise OSError("gone")
        self.pending += self.polls.pop(0)
        return len(self.pending)

    def read(self, n):
        out, self.pending = self.pending[:n], self.pending[n:]
        return out

    def reset_input_buffer(self):
        self.pending = b""

    def write(self, data):
        self.sent.append(data.split(b" ")[1])
        if len(self.sent) > 20:         # nobody reads
            raise OSError("gone")


def keys(player, polls, before=b""):
    """A session whose badge prints polls: (the commands run, the lines sent)."""
    ran = []
    clock = [0.0]

    def run(*cmd, **k):
        if cmd[0] == "osascript":
            if "to " in cmd[2] and "player state" not in cmd[2]:
                ran.append(cmd[1:])
                return ""
            return "Brano\tGruppo\tplaying\n"
        return "1.0 /Applications/%s\n" % player if cmd[0] == "ps" else ""

    def sleep(seconds):
        clock[0] += seconds

    port = Port(before, polls)
    real = companion._run, companion.time, companion.dev
    companion.print = lambda *a: None
    companion._run = run
    companion.time = types.SimpleNamespace(sleep=sleep, monotonic=lambda: clock[0],
                                           time=lambda: 0, strftime=lambda f: "10:24")
    companion.dev = types.SimpleNamespace(open_serial=lambda name: port, close_serial=lambda p: None)
    try:
        companion.session("port", types.SimpleNamespace(interval=2.0, open=False), "esempio")
    except OSError:
        pass
    finally:
        companion._run, companion.time, companion.dev = real
    return ran, port.sent


def script(player, command):
    return ("-e", 'if application "%s" is running then tell application "%s" to %s'
            % (player, player, command))


def media():
    for word, command in (("play", "playpause"), ("next", "next track"), ("prev", "previous track")):
        for player in ("Music", "Spotify"):
            ran, sent = keys(player, [b"", b"@@MEDIA %s\r\n" % word.encode(), b""])
            check(ran, [script(player, command)], "the key %s with %s running" % (word, player))
            check(sent, [b"time", b"stats", b"stats"], "sent around the key " + word)
    ran, _ = keys("Music", [b"@@OK\r\n@@ME", b"DIA ne", b"xt\r", b"\n@@MEDIA prev\n>>> "])
    check(ran, [script("Music", "next track"), script("Music", "previous track")],
          "lines cut up and mixed with others")
    noise = (b"@@MEDIA", b"@@MEDIA stop", b"@@MEDIA play next", b"@@MEDIA  play", b"@@media play",
             b" @@MEDIA play", b"x@@MEDIA play", b'@@MEDIA play" to quit', b"@@TRB play", b"\xff\x00",
             b"y" * 5000 + b"@@MEDIA play", b"playpause")
    ran, _ = keys("Music", [ln + b"\r\n" for ln in noise] + [b"y" * 5000, b"@@MEDIA play\n"])
    check(ran, [], "lines that are not one of the three")
    for player in ("Finder", "music", "Music Helper"):
        ran, _ = keys(player, [b"@@MEDIA play\r\n"])
        check(ran, [], "a key with only %s running" % player)
    ran, _ = keys("Music", [b"", b""], before=b"@@MEDIA play\r\n")
    check(ran, [], "a key from before the session")


def main():
    tmp = tempfile.mkdtemp(prefix="companion_tool.")
    sleep = companion.time.sleep
    companion._run = lambda *cmd, **k: COMMANDS.get(cmd[0], "")
    try:
        companion.PROC = os.path.join(tmp, "none")
        macos()
        companion.PROC = tmp
        linux(tmp)
    finally:
        companion.time.sleep = sleep
        shutil.rmtree(tmp, ignore_errors=True)
    media()
    print("companion_tool: ok")


if __name__ == "__main__":
    main()
