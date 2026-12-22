"""Runs Traboda OS headless on the MicroPython unix port and takes screenshots.

usage: micropython sim/run.py OUTDIR "STEPS"
STEPS, comma separated:
  app:NAME          open an app (as if picked in the launcher)
  wait:MS           let the OS run
  key:NAME          tap a key (up down left right A B play prev next) -> PRESS, RELEASE, CLICK
  hold:NAME         hold a key past the long-press time (A held = back)
  down:NAME/up:NAME press / release a key through the simulated expander (real scan path)
  snap:LABEL        save OUTDIR/LABEL.raw (framebuffer) and LABEL.leds
  battery:VOLTS     set the simulated battery voltage
  sd:1              pretend an SD card is mounted (the sandbox has a /sd folder)
  env:KEY=VALUE     set an environment variable (e.g. env:TRABODA_NFC_FAKE=ntag215)
  net:STATE         wait up to 5 s for the Wi-Fi state (traboda.net.status: off scanning
                    connecting connected failed), or net:connected=NAME for the network
                    joined too; still not there, the run ends with a traceback (smoke fails)
  wifikey:NAME=KEY  give the fake network NAME a new key (NAME= open; NAME=- out of reach)
  wifisave:NAME=KEY save a network as the most recent one and have the Wi-Fi service try the
                    saved ones now (it starts within a second, and not while the Wi-Fi app
                    is open)
  screen:off        turn the screen off, as the idle timeout does
  toast:TEXT        show a notification, as the host link's toast command does
  setting:KEY=JSON  set a setting (no commas in JSON); apps read most of them as they open
  expect:WHAT=VALUE wait up to 5 s for app=NAME (the app open), timer=STATE (the countdown:
                    idle run pause ring), screen=on|off, leds=on|off (any lit), toast=TEXT
                    (the notification on the lit screen, empty for none),
                    setting.KEY=VALUE or text=PART (in a string on the screen, no commas);
                    then fails as net: does
STEPS may be "@file": steps read from a file, one per line or comma separated.
Then: python3 sim/topng.py OUTDIR  ->  OUTDIR/LABEL.png (2x, with the LED strip)
"""

import sys

ROOT = sys.argv[0].rsplit("/", 2)[0] if "/" in sys.argv[0] else "."
if ROOT.endswith("/sim") or ROOT == "sim":
    ROOT = ROOT[:-3].rstrip("/") or "."
sys.path.insert(0, ROOT + "/src")
sys.path.insert(0, ROOT + "/sim/fake")

import os  # noqa: E402

import simpaths  # noqa: E402
import simstate  # noqa: E402
import simtext  # noqa: E402

simpaths.FIXTURES = ROOT + "/sim/fixtures"
OUT = sys.argv[1]
STEPS = sys.argv[2] if len(sys.argv) > 2 else "wait:500,snap:home"
if STEPS.startswith("@"):           # steps from a file: the unix port dies on argv >= 256 chars
    with open(STEPS[1:]) as f:
        STEPS = ",".join(ln.strip() for ln in f.read().split("\n") if ln.strip())


def mkdirs(path):
    parts = path.split("/")
    for i in range(1, len(parts) + 1):
        p = "/".join(parts[:i])
        if p:
            try:
                os.mkdir(p)
            except OSError:
                pass


mkdirs(OUT)
SANDBOX = OUT + "/fs"
mkdirs(SANDBOX + "/sd/music")

from traboda import net, paths  # noqa: E402

paths.ROOT = SANDBOX
paths.SD = SANDBOX + "/sd"
net.JOIN_MS = 2000      # the fake answers in 0.6 s: a failed join need not take 15


def make_wav(path, seconds=3, rate=22050):
    import struct
    n = rate * seconds
    with open(path, "wb") as f:
        f.write(b"RIFF" + struct.pack("<I", 36 + n * 2) + b"WAVEfmt ")
        f.write(struct.pack("<IHHIIHH", 16, 1, 1, rate, rate * 2, 2, 16))
        f.write(b"data" + struct.pack("<I", n * 2))
        chunk = bytearray(2 * 441)
        for i in range(441):
            struct.pack_into("<h", chunk, 2 * i, 8000 if (i // 25) % 2 else -8000)
        for _ in range(n // 441):
            f.write(chunk)


for name in ("Daft_Punk-Around_the_World.wav", "Ennio_Morricone-Il_Buono.wav", "Chiptune_Demo.wav"):
    p = SANDBOX + "/sd/music/" + name
    try:
        os.stat(p)
    except OSError:
        make_wav(p)

import asyncio  # noqa: E402
import time  # noqa: E402

from traboda import buttons, countdown, gfx  # noqa: E402
from traboda.core import System  # noqa: E402

simtext.attach(gfx)


def snap(system, label):
    with open(OUT + "/" + label + ".raw", "wb") as f:
        f.write(system.display.buf)
    with open(OUT + "/" + label + ".leds", "w") as f:
        f.write(repr([tuple(c) for c in simstate.leds]))
    print("snap", label)


async def until(ok, why, ms=5000):
    """Lets the OS run until ok() holds; past ms the run ends with why() as the traceback."""
    t0 = time.ticks_ms()
    while not ok():
        if time.ticks_diff(time.ticks_ms(), t0) > ms:
            raise AssertionError(why())
        await asyncio.sleep_ms(20)


class Card:
    """What mount_sd() asks of a mounted card: that it still answers."""

    def readblocks(self, n, buf):
        return 0


async def scenario(system):
    await asyncio.sleep_ms(300)
    for step in STEPS.split(","):
        step = step.strip()
        if not step:
            continue
        cmd, _, arg = step.partition(":")
        if cmd == "wait":
            await asyncio.sleep_ms(int(arg))
        elif cmd == "app":
            system.request_app(arg)
            await asyncio.sleep_ms(400)
        elif cmd == "key":
            system.inject_key(buttons.NAMES.index(arg))
            await asyncio.sleep_ms(120)
        elif cmd == "hold":
            system.inject_key(buttons.NAMES.index(arg), 900)
            await asyncio.sleep_ms(150)
        elif cmd == "down":
            simstate.press(buttons.NAMES.index(arg))
            await asyncio.sleep_ms(30)
        elif cmd == "up":
            simstate.release(buttons.NAMES.index(arg))
            await asyncio.sleep_ms(30)
        elif cmd == "snap":
            await asyncio.sleep_ms(80)
            snap(system, arg)
        elif cmd == "battery":
            simstate.battery_volts = float(arg)
        elif cmd == "sd":
            system.sd_mounted = arg != "0"
            system._sd = Card()
        elif cmd == "env":
            key, _, value = arg.partition("=")
            os.putenv(key, value)
        elif cmd == "net":
            want, _, name = arg.partition("=")
            await until(lambda: net.status == want and (not name or net.ssid == name),
                        lambda: "net: want %s, got %s %s" % (arg, net.status, net.ssid))
        elif cmd == "setting":
            import json
            from traboda import settings
            key, _, value = arg.partition("=")
            settings.set(key, json.loads(value))
        elif cmd == "screen":
            if arg != "off":
                raise ValueError("screen:off only: a key wakes it")
            system.screen_off()
        elif cmd == "toast":
            system.notify(arg)
        elif cmd == "expect":
            from traboda import settings
            what, _, want = arg.partition("=")
            kind, _, key = what.partition(".")
            got = {"app": lambda: system.app_name,
                   "timer": lambda: countdown.NAMES[system.timer.state],
                   "screen": lambda: "on" if system.screen_on else "off",
                   "leds": lambda: "on" if any(any(c) for c in simstate.leds) else "off",
                   "toast": lambda: system._toast[0] if system._toast and system.screen_on
                   else "",
                   "setting": lambda: str(settings.get(key)),
                   "text": lambda: want if simtext.shows(want) else list(simtext.drawn)}[kind]
            await until(lambda: got() == want, lambda: "expect: want %s, got %s" % (arg, got()))
        elif cmd == "wifikey":
            import network
            name, _, key = arg.partition("=")
            network.KEYS[name] = None if key == "-" else key
        elif cmd == "wifisave":
            name, _, key = arg.partition("=")
            net.remember(name, key)
            system.kick_wifi()
        else:
            raise ValueError("unknown step %r" % step)
    if system.errors:
        print("errors:", system.errors)


async def main():
    system = System()
    task = asyncio.create_task(system.run())
    await scenario(system)
    task.cancel()


asyncio.run(main())
