"""What single screens do that a scenario cannot show (MicroPython, run by tests/smoke.py).

  micropython tests/app_cases.py TMPDIR [CASE...]

Each case gets a System of its own on the simulator's fakes, with the default settings and an
empty filesystem, and drives one piece of an app: keys go in, and what comes back, is saved,
is drawn or lights up is checked. A case that fails prints a traceback and the run exits 1.
"""

import sys

ROOT = (sys.argv[0].rsplit("/", 1)[0] if "/" in sys.argv[0] else ".") + "/.."   # tests/..
sys.path.insert(0, ROOT + "/src")
sys.path.insert(0, ROOT + "/sim/fake")

import asyncio  # noqa: E402
import os  # noqa: E402

import simpaths  # noqa: E402
import simtext  # noqa: E402

from traboda import buttons as B  # noqa: E402
from traboda import gfx, paths, settings  # noqa: E402
from traboda.core import System  # noqa: E402

simpaths.FIXTURES = ROOT + "/sim/fixtures"
simtext.attach(gfx)


# -- driving a screen ------------------------------------------------------------------------

def key(system, name, hold_ms=0):
    system.inject_key(B.NAMES.index(name), hold_ms)


async def until(ok, what, ms=5000):
    for _ in range(ms // 10):
        if ok():
            return
        await asyncio.sleep_ms(10)
    raise AssertionError("not within %d ms: %s; on screen: %s" % (ms, what, list(simtext.drawn)))


async def answer(system, screen, *names):
    """Runs screen (a coroutine), taps the keys one after another, returns its result."""
    task = asyncio.create_task(screen)
    for name in names:
        await asyncio.sleep_ms(40)
        key(system, name)
    try:
        return await asyncio.wait_for_ms(task, 3000)
    except asyncio.TimeoutError:
        raise AssertionError("still open after %s" % (names,))


# -- cases -----------------------------------------------------------------------------------

async def pause_box(system):
    """The box every game pauses with: play again resumes, whatever is selected."""
    from traboda.apps.games import common
    system.claim_media = True               # as the games hub does
    for names, want in ((("A",), "resume"), (("play",), "resume"), (("right", "play"), "resume"),
                        (("left", "play"), "resume"), (("B",), "resume"),
                        (("right", "A"), "restart"), (("left", "A"), "quit")):
        got = await answer(system, common.pause_menu(system, "Prova"), *names)
        assert got == want, "pause box, %s: %r, want %r" % (names, got, want)


CASES = (pause_box,)


def mkdirs(path):
    parts = path.split("/")
    for i in range(1, len(parts) + 1):
        try:
            os.mkdir("/".join(parts[:i]) or "/")
        except OSError:
            pass


async def main(tmp, names):
    for case in CASES:
        name = case.__name__
        if names and name not in names:
            continue
        paths.ROOT = tmp + "/" + name
        paths.SD = paths.ROOT + "/sd"
        mkdirs(paths.SD)
        await case(System())
        print("app case %s ok" % name)


asyncio.run(main(sys.argv[1], sys.argv[2:]))
