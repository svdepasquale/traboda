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


async def reaction_scores(system):
    """Riflessi: five times in are a finished game, whatever ends it: the best average and
    the score for the games list are both kept, and a record is still announced."""
    from traboda.apps.games import reaction
    system.claim_media = True

    async def play(times, leave, screen=lambda game: game.finish()):
        """The end of a game with these times, left by leave(); (result, average, score)."""
        settings.set("scores", {})
        settings.set(reaction.BEST_KEY, 0)
        system._home, system._requested_app = False, None
        game = reaction.Reaction(system)
        game.times = list(times)
        task = asyncio.create_task(screen(game))
        await asyncio.sleep_ms(300)
        await leave()
        result = await asyncio.wait_for_ms(task, 4000)
        return result, settings.get(reaction.BEST_KEY), settings.score("reaction")

    async def b_held():
        key(system, "B", 900)

    async def alarm():
        system.request_app("clock")         # as the core does when the countdown ends

    async def alarm_late():
        await asyncio.sleep_ms(900)         # past the gold LEDs, on the summary
        system.request_app("clock")

    async def last_result(game):
        """The fifth time comes in from a round, and its own screen is the one left."""
        async def fifth(ms=game.times.pop()):
            return ms

        game.play_round = fifth
        game.countdown = lambda: asyncio.sleep_ms(0)
        real, reaction.Reaction = reaction.Reaction, lambda _: game
        try:
            return await reaction._game(system, False)
        finally:
            reaction.Reaction = real

    for leave in (b_held, alarm, alarm_late):
        got = await play([200, 210, 190, 200, 195], leave)
        assert got == ("quit", 199, 801), "summary left by %s: %r" % (leave.__name__, got)
        got = await play([200, 210, 190, 200, 195], leave, last_result)
        assert got == ("quit", 199, 801), "fifth result left by %s: %r" % (leave.__name__, got)

    async def to_the_end():
        key(system, "A")                    # ends the gold LEDs
        await asyncio.sleep_ms(300)
        simtext.drawn.clear()               # the summary says it too
        key(system, "A")
        await until(lambda: simtext.shows("NUOVO RECORD!") and simtext.shows("Game over"),
                    "the record in the game-over box")
        key(system, "right")
        await asyncio.sleep_ms(50)
        key(system, "A")

    got = await play([300] * 5, to_the_end)
    assert got == ("quit", 300, 700), "game over: %r" % (got,)


CASES = (pause_box, reaction_scores)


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
