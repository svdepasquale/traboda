"""What the core does by itself, with no app in the way (MicroPython, run by tests/smoke.py).

  micropython tests/core_checks.py TMPDIR

Runs a System on the simulator's fakes, with its files in TMPDIR, and checks that:
- with the LEDs switched off, the boot splash and a notification leave them dark.
"""

import sys

ROOT = (sys.argv[0].rsplit("/", 1)[0] if "/" in sys.argv[0] else ".") + "/.."   # tests/..
sys.path.insert(0, ROOT + "/src")
sys.path.insert(0, ROOT + "/sim/fake")

import asyncio  # noqa: E402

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


async def main(tmp):
    paths.ROOT, paths.SD = tmp, tmp + "/sd"
    system = System()
    for check in (leds_off,):
        await check(system)
        print("core %s ok" % check.__name__)


asyncio.run(main(sys.argv[1]))
