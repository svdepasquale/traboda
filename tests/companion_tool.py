#!/usr/bin/env python3
"""tools/companion.py: the figures it sends.

  python3 tests/companion_tool.py

On Linux the CPU load must be what the machine did since the last reading, from /proc/stat,
and the RAM what /proc/meminfo calls neither free nor reclaimable; without /proc (macOS)
they still come from ps and vm_stat. The commands and /proc are stand-ins. CPython only, no
dependency.
"""

import os
import shutil
import sys
import tempfile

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
    print("companion_tool: ok")


if __name__ == "__main__":
    main()
