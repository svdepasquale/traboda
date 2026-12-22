"""What the core does by itself, with no app in the way (MicroPython, run by tests/smoke.py).

  micropython tests/core_checks.py TMPDIR

Runs a System on the simulator's fakes, with its files in TMPDIR, and checks that:
- with the LEDs switched off, the boot splash and a notification leave them dark;
- the music goes on past a WAV it cannot play, and keeps the error of one the user picked.
"""

import sys

ROOT = (sys.argv[0].rsplit("/", 1)[0] if "/" in sys.argv[0] else ".") + "/.."   # tests/..
sys.path.insert(0, ROOT + "/src")
sys.path.insert(0, ROOT + "/sim/fake")

import asyncio  # noqa: E402
import struct  # noqa: E402

import simstate  # noqa: E402

import traboda  # noqa: E402
from traboda import paths, settings  # noqa: E402
from traboda.core import System  # noqa: E402


def lit():
    return sum(1 for c in simstate.leds if any(c))


async def leds_off(system):
    for on in (True, False):
        settings.set("leds_on", on, False)
        system.leds.off(now=True)
        traboda._splash(system)
        splash = lit()
        system.leds.off(now=True)
        system.notify("Ciao")
        flash = 0
        for _ in range(20):                 # the flash blinks: look over a whole period
            system.leds.tick()
            flash = max(flash, lit())
            await asyncio.sleep_ms(20)
        assert bool(splash) == bool(flash) == on, \
            "LEDs %s: the splash lit %d, a notification %d" % ("on" if on else "off", splash, flash)


def wav(path, bits, frames=800, rate=8000):
    size = bits // 8
    with open(path, "wb") as f:
        f.write(b"RIFF" + struct.pack("<I", 36 + frames * size) + b"WAVEfmt ")
        f.write(struct.pack("<IHHIIHH", 16, 1, 1, rate, rate * size, size, bits))
        f.write(b"data" + struct.pack("<I", frames * size) + bytes(frames * size))


async def ticks(system, n):
    for _ in range(n):
        system.player.tick()
        await asyncio.sleep_ms(20)


async def bad_track(system):
    p, a = system.player, system.audio
    tracks = [paths.ROOT + "/" + n for n in ("a.wav", "b.wav", "c.wav")]
    for path, bits in zip(tracks, (16, 24, 16)):
        wav(path, bits, 80000 if path == tracks[2] else 800)
    p.shuffle, p.repeat = False, True
    p.load(tracks, 0)
    await ticks(system, 25)
    assert p.current == tracks[2] and a.playing, \
        "after a 24-bit WAV: at %s, playing %s, error %s" % (p.current, a.playing, a.error)
    p.load(tracks, 1)
    await ticks(system, 25)
    assert p.current == tracks[1] and not a.playing and a.error, \
        "a 24-bit WAV picked: at %s, playing %s, error %s" % (p.current, a.playing, a.error)
    p.load([])


async def main(tmp):
    paths.ROOT, paths.SD = tmp, tmp + "/sd"
    system = System()
    for check in (leds_off, bad_track):
        await check(system)
        print("core %s ok" % check.__name__)


asyncio.run(main(sys.argv[1]))
