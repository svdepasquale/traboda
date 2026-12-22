#!/usr/bin/env python3
# /// script
# requires-python = ">=3.9"
# dependencies = ["pyserial"]
# ///
"""Sends the Mac's CPU, memory, battery and now playing to the badge's Companion app.

  tools/companion.py                  every 2 s until Ctrl-C (open Companion on the badge)
  tools/companion.py --open           also opens the Companion app on the badge
  tools/companion.py --notify TEXT    one notification on the badge, then exit
  tools/companion.py --dry-run        print the lines instead of sending them (no badge, no
                                      pyserial); they also drive the simulator:
                                      tools/companion.py --dry-run --interval 0.5 |
                                      micropython sim/run.py OUT "app:companion,wait:6000,snap:x"
  options: --port PORT, --interval SECONDS

Run it with python3 (pip install pyserial) or `uv run tools/companion.py`. The badge is
found by USB vendor id (tools/badge.py, through pyserial) and its port is opened without
resetting it (tools/dev.py open_serial); unplugged, in standby or in Retro-Go, it is
waited for. The badge clock is set from the Mac on every connection. While this runs,
mpremote, tools/dev.py and tools/music.py cannot use the port. Music and Spotify are
asked what they play only when they are already running (macOS asks once to allow it);
nothing is ever launched. In the app the badge's play, next and prev keys control the one
shown, unless the badge has a track of its own loaded.
"""

import argparse
import json
import os
import re
import socket
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import badge  # noqa: E402
import dev  # noqa: E402

PROC = "/proc"          # Linux's CPU and memory counters; macOS has none
PLAYERS = ("Music", "Spotify")
MEDIA = {               # what the badge may ask for, and the only commands it can cause
    b"@@MEDIA play": "playpause",
    b"@@MEDIA next": "next track",
    b"@@MEDIA prev": "previous track",
}
NOW_PLAYING = """tell application "%s"
  if player state is stopped then return ""
  set t to current track
  return (name of t) & tab & (artist of t) & tab & (player state as text)
end tell"""


def _run(*cmd, timeout=5):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def _clean(s, n=60):
    """Printable, in the Basic Multilingual Plane (the badge's JSON and fonts), short."""
    return "".join(c for c in s if c >= " " and ord(c) <= 0xFFFF).strip()[:n]


def _proc(name):
    try:
        with open(os.path.join(PROC, name)) as f:
            return f.read()
    except OSError:
        return ""


def _cpu_times():
    """Linux: (all, idle) CPU time since the boot; None elsewhere."""
    head = _proc("stat").split("\n", 1)[0].split()
    if len(head) < 9 or head[0] != "cpu":
        return None
    times = [int(v) for v in head[1:9]]         # the guest times after them are in user already
    return sum(times), times[3] + times[4]      # waiting for I/O is idle too


_last_times = None      # what the CPU load is counted from: the reading before


def _linux_load():
    """CPU load in % since the last call, None without /proc."""
    global _last_times
    before = _last_times or _cpu_times()
    if before is None:
        return None
    if _last_times is None:
        time.sleep(0.2)
    now = _last_times = _cpu_times() or before
    total, idle = now[0] - before[0], now[1] - before[1]
    return max(0.0, min(100.0, (total - idle) * 100 / total)) if total > 0 else 0.0


def processes():
    """(CPU load of the whole computer in %, names of the running programs)."""
    load = _linux_load()        # there ps gives each process's average since it started
    total = 0.0
    names = set()
    for line in _run("ps", "-A", "-o", "%cpu=,comm=").splitlines():
        parts = line.split(None, 1)
        if len(parts) < 2:
            continue
        try:
            total += float(parts[0].replace(",", "."))
        except ValueError:
            continue
        names.add(os.path.basename(parts[1].strip()))
    return min(100.0, total / (os.cpu_count() or 1)) if load is None else load, names


def memory():
    """Memory used in %, counted as Activity Monitor does (app + wired + compressed); on
    Linux, what is not available to programs."""
    kb = dict(re.findall(r"^(MemTotal|MemAvailable):\s+(\d+)", _proc("meminfo"), re.M))
    if len(kb) == 2:
        return 100 - int(kb["MemAvailable"]) * 100 / int(kb["MemTotal"])
    out = _run("vm_stat")
    total = _run("sysctl", "-n", "hw.memsize").strip()
    page = re.search(r"page size of (\d+) bytes", out)
    if not page or not total.isdigit():
        return None

    def pages(label):
        m = re.search(r"^%s:\s+(\d+)" % re.escape(label), out, re.M)
        return int(m.group(1)) if m else 0

    anon = pages("Anonymous pages")
    app = anon - pages("Pages purgeable") if anon else pages("Pages active")
    used = app + pages("Pages wired down") + pages("Pages occupied by compressor")
    return max(0.0, min(100.0, used * int(page.group(1)) * 100 / int(total)))


def battery():
    """(percent or None without a battery, charging, on AC power)."""
    out = _run("pmset", "-g", "batt")
    ac = "'AC Power'" in out
    m = re.search(r"(\d+)%;\s*([^;]+);", out)
    if not m:
        return None, False, ac
    return int(m.group(1)), m.group(2).strip() in ("charging", "finishing charge"), ac


def now_playing(running):
    """Music or Spotify, playing first, then paused; only the ones already running."""
    paused = None
    for app in PLAYERS:
        if app not in running:
            continue
        parts = _run("osascript", "-e", NOW_PLAYING % app, timeout=3).rstrip("\n").split("\t")
        if len(parts) != 3 or not parts[0]:
            continue
        info = {"track": _clean(parts[0]), "artist": _clean(parts[1]), "app": app,
                "playing": parts[2] == "playing"}
        if info["playing"]:
            return info
        paused = paused or info
    return paused


def control(app, command):
    """Has a player of PLAYERS do a command of MEDIA; one that has quit is not started."""
    _run("osascript", "-e", 'if application "%s" is running then tell application "%s" to %s'
         % (app, app, command), timeout=3)


def host_name():
    return _clean(_run("scutil", "--get", "ComputerName")) or socket.gethostname().split(".")[0]


def stats(host):
    cpu, running = processes()
    ram = memory()
    batt, charging, ac = battery()
    out = {"cpu": round(cpu, 1), "ram": None if ram is None else round(ram, 1), "batt": batt,
           "charging": charging, "ac": ac, "host": host, "time": time.strftime("%H:%M")}
    out.update(now_playing(running) or {})
    return out


def payload(data):
    return "stats " + json.dumps(data, separators=(",", ":"))


# -- the badge -----------------------------------------------------------------------------

def write(port, line):
    port.write(("\r\n@@TRB " + line + "\r\n").encode())


class Keys:
    """The transport keys pressed in the Companion app, out of all that the badge prints."""

    def __init__(self, port):
        self.port = port
        self.part = b""                   # a line whose end has not arrived yet

    def read(self):
        """The commands of MEDIA asked for since the last call."""
        n = self.port.in_waiting
        if not n:
            return []
        lines = (self.part + self.port.read(n)).split(b"\n")
        self.part = lines.pop()[-64:]     # still longer than any line of MEDIA when cut
        lines = [ln[:-1] if ln.endswith(b"\r") else ln for ln in lines]
        return [MEDIA[ln] for ln in lines if ln in MEDIA]


def wait_for_badge(explicit):
    if explicit:
        return explicit
    told = False
    while True:
        found = badge.list_badges()
        if len(found) == 1:
            return found[0][0]
        if len(found) > 1:
            sys.exit("more than one Espressif device attached, pick one with --port")
        if not told:
            print("waiting for the badge (switched on, data USB-C cable)...")
            told = True
        time.sleep(2)


def feed(send, args, host, wait):
    """The clock, the app with --open, then the stats every interval, forever; wait(seconds,
    player) passes the time in between."""
    send("time %d" % int(time.time()))
    if args.open:
        send("app companion")
    while True:
        t0 = time.monotonic()
        data = stats(host)
        send(payload(data))
        wait(max(0.1, args.interval - (time.monotonic() - t0)), data.get("app"))


def session(port_name, args, host):
    """Sends until the port fails (OSError) or Ctrl-C."""
    port = dev.open_serial(port_name)
    try:
        port.write_timeout = 2            # a badge that stops reading counts as gone
        print("sending to the badge on %s every %g s (Ctrl-C to stop)" % (port_name, args.interval))

        port.reset_input_buffer()         # keys pressed before this session
        keys = Keys(port)

        def wait(seconds, player):
            """Reads the badge meanwhile; ends early once a key has changed what plays."""
            end = time.monotonic() + seconds
            while time.monotonic() < end:
                commands = keys.read()
                if commands and player:
                    for command in commands:
                        control(player, command)
                    return
                time.sleep(0.05)
        feed(lambda line: write(port, line), args, host, wait)
    finally:
        try:
            dev.close_serial(port)
        except OSError:                   # unplugged: the lines cannot move, the fd must go
            port.close()


def dry_run(args):
    """Prints what a session or --notify would send."""
    def send(line):
        print("@@TRB " + line, flush=True)
    try:
        if args.notify is not None:
            send("toast " + _clean(args.notify, 120))
        else:
            feed(send, args, host_name(), lambda seconds, player: time.sleep(seconds))
    except BrokenPipeError:               # the reader (the simulator, head) is gone
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())


def main():
    ap = argparse.ArgumentParser(description="Mac stats for the badge's Companion app.")
    ap.add_argument("--port", default=os.environ.get("BADGE_PORT"))
    ap.add_argument("--interval", type=float, default=2.0, metavar="SECONDS")
    ap.add_argument("--open", action="store_true", help="open the Companion app on the badge")
    ap.add_argument("--notify", metavar="TEXT", help="send one notification and exit")
    ap.add_argument("--dry-run", action="store_true",
                    help="print the lines instead of sending them (no badge needed)")
    args = ap.parse_args()
    if args.interval <= 0:
        ap.error("--interval must be more than 0")
    if args.notify is not None and not _clean(args.notify):
        ap.error("--notify needs some text")
    try:
        if args.dry_run:
            dry_run(args)
            return
        try:
            import serial  # noqa: F401
        except ImportError:
            sys.exit("pyserial is missing: pip install pyserial, or uv run tools/companion.py")
        if args.notify is not None:
            port = dev.open_serial(badge.find_port(args.port))
            try:
                write(port, "toast " + _clean(args.notify, 120))
                time.sleep(0.2)
            finally:
                dev.close_serial(port)
            return
        host = host_name()
        while True:
            try:
                session(wait_for_badge(args.port), args, host)
            except OSError as e:          # pyserial's SerialException is an OSError
                print("badge lost (%s), waiting..." % e)
                time.sleep(2)
    except KeyboardInterrupt:
        print()


if __name__ == "__main__":
    main()
