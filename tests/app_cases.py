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
import struct  # noqa: E402
import time  # noqa: E402
import vfs  # noqa: E402

import simpaths  # noqa: E402
import simstate  # noqa: E402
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


async def resume_2048(system):
    """2048: a game left half way is offered again, and gone once it is over or given up."""
    from traboda.apps.games import g2048
    system.claim_media = True
    KEY = "g2048_game"

    async def play(*keys):
        """The game from the hub to the end of these keys, then until it closes. Not keys:
        "app" (another app is asked for), and "?" and "over", which wait for a box."""
        system._home, system._requested_app = False, None
        task = asyncio.create_task(g2048.main(system))
        for k in keys:
            await asyncio.sleep_ms(120)
            if k == "app":
                system.request_app("clock")
            elif k == "?":
                await until(lambda: simtext.shows("Continua") and simtext.shows("Nuova"),
                            "the question")
            elif k == "over":
                await until(lambda: simtext.shows("Game over") or simtext.shows("Hai vinto!"),
                            "the end of the game")
            else:
                key(system, k.rstrip("!"), 900 if k.endswith("!") else 0)
        await asyncio.wait_for_ms(task, 4000)
        return settings.get(KEY)

    moves = ("left", "up", "right", "down")
    assert await play("B!") is None, "a game with no move is kept"
    for leave in (("B!",), ("app",), ("play", "left", "A"), ("play", "app"), ("play", "B!")):
        saved = await play(*(moves + leave))
        assert saved and saved["moves"] >= 1 and len(saved["cells"]) == 16 and not saved["won"], \
            "left by %s: %r" % (leave, saved)
        settings.load()                                     # from the file, as after a restart
        assert settings.get(KEY) == saved, "not written to the file: %r" % settings.get(KEY)
        again = await play("?", "A", "B!")
        assert again == saved, "resumed as %r, want %r" % (again, saved)
        assert await play("?", "B") == saved, "back from the question loses the game"
        assert await play("?", "app") == saved, "another app over the question loses the game"
        assert await play("?", "right", "A", "B!") is None, "Nuova keeps the old game"

    await play(*(moves + ("B!",)))
    assert await play("A", "play", "right", "A", "B!") is None, "Da capo keeps the old game"

    # The last free cell fills with nothing left to merge: over, whatever tile comes.
    settings.set(KEY, {"cells": [0, 3, 4, 5, 6, 7, 8, 9, 3, 4, 5, 6, 7, 8, 9, 3], "score": 500,
                       "moves": 40, "won": False})
    assert await play("A", "left", "over", "right", "A") is None, "a finished game is kept"
    assert settings.score("g2048") >= 500, "the finished game has no score"

    # Two 1024s: the win is asked about once, also after a resume.
    won = {"cells": [10, 10] + [0] * 14, "score": 9000, "moves": 700, "won": False}
    settings.set(KEY, dict(won))
    saved = await play("A", "left", "A", "B!")
    assert saved["won"] and saved["score"] == 11048 and max(saved["cells"]) == 11, saved
    simtext.drawn.clear()
    await play("A", "down", "B!")
    assert not simtext.shows("Continui per un record?"), "the win is announced again"
    settings.set(KEY, dict(won))
    assert await play("A", "left", "right", "A", "over", "right", "A") is None, \
        "a game stopped at 2048 is kept"


class RamDisk:
    """A block device in RAM, for a FAT card."""

    def __init__(self, blocks):
        self.data = bytearray(512 * blocks)

    def readblocks(self, n, buf, off=0):
        at = n * 512 + off
        buf[:] = self.data[at:at + len(buf)]

    def writeblocks(self, n, buf, off=0):
        at = n * 512 + off
        self.data[at:at + len(buf)] = buf

    def ioctl(self, op, arg):
        return {4: len(self.data) // 512, 5: 512}.get(op, 0)


async def file_times(system):
    """File > Info: a card keeps the local time of the computer that wrote it, the internal
    memory the badge's UTC clock."""
    from traboda import tz
    from traboda.apps import files
    tz.zone = "Europe/Rome"
    disk = RamDisk(256)
    vfs.VfsFat.mkfs(disk)
    vfs.mount(vfs.VfsFat(disk), "/fatcard")
    os.mkdir("/fatcard/music")
    for name in ("/fatcard/SUMMER.WAV", "/fatcard/music/WINTER.WAV"):
        with open(name, "wb") as f:
            f.write(b"x")
    vfs.umount("/fatcard")
    for entry, month, day in ((b"SUMMER  WAV", 10, 12), (b"WINTER  WAV", 12, 1)):
        at = disk.data.find(entry)
        struct.pack_into("<HH", disk.data, at + 22, 15 << 11 | 30 << 5,
                         (2026 - 1980) << 9 | month << 5 | day)     # 15:30, as FAT stores it
    vfs.mount(vfs.VfsFat(disk), "/fatcard")
    try:
        real, paths.SD = paths.SD, "/fatcard"
        got = files._modified("/fatcard/SUMMER.WAV")
        assert got == "12 ott 2026, 15:30", "on the card, summer: %s" % got
        got = files._modified("/fatcard/music/WINTER.WAV")
        assert got == "1 dic 2026, 15:30", "on the card, winter: %s" % got
    finally:
        paths.SD = real
        vfs.umount("/fatcard")
    os.mkdir(paths.data("sd-copy"))         # not the card, for all its name
    for name in (paths.data("here.txt"), paths.data("sd-copy/here.txt")):
        before = tz.now()
        with open(name, "w") as f:
            f.write("x")
        got, after = files._modified(name), tz.now()
        assert got in ["%d %s %d, %02d:%02d" % (t[2], tz.MONTHS[t[1] - 1], t[0], t[3], t[4])
                       for t in (before, after)], "internal memory: %s, now %s" % (got, after)


async def file_queue(system):
    """File > Riproduci queues the folder's WAVs from the chosen one; a chosen file that does
    not play says so and leaves nothing queued."""
    from traboda.apps import files
    pcm = bytes(4000)
    good = (b"RIFF" + struct.pack("<I", 36 + len(pcm)) + b"WAVEfmt "
            + struct.pack("<IHHIIHH", 16, 1, 1, 22050, 44100, 2, 16)
            + b"data" + struct.pack("<I", len(pcm)) + pcm)
    for name, data in (("a.wav", good), ("B.WAV", good), ("c.wav", b"RIFF"), ("d.txt", b"x")):
        with open(paths.data(name), "wb") as f:
            f.write(data)
    os.mkdir(paths.data("e.wav"))           # a folder: listed first, with "sd"
    os.mkdir(paths.data("one"))
    with open(paths.data("one/only.wav"), "wb") as f:
        f.write(good)
    p = system.player

    async def tap(*names):
        for name in names:
            key(system, name)
            await asyncio.sleep_ms(60)

    task = asyncio.create_task(files.main(system))
    await tap("down", "down", "down", "down", "A")
    await until(lambda: simtext.shows("Riproduci"), "the file's menu")
    await tap("A")
    await until(lambda: p.loaded, "a queue")
    queue = [t.rsplit("/", 1)[1] for t in p.queue]
    assert (queue, p.index) == (["a.wav", "B.WAV", "c.wav"], 1), "queue %s from %d" % (queue, p.index)
    await until(lambda: simtext.shows("♪ B"), "the toast")
    await tap("B", "B")                     # ends the toast, then the menu
    p.next()
    await asyncio.sleep_ms(100)
    assert p.current == paths.data("c.wav"), "next goes to %s" % p.current

    await tap("down", "A")
    await until(lambda: simtext.shows("Riproduci"), "the bad file's menu")
    await tap("A")
    await until(lambda: simtext.shows("Impossibile riprodurre"), "the error")
    assert not p.loaded and not p.queue, "a bad file leaves %s queued" % p.queue
    await tap("A", "B", "up", "up", "up", "up", "A")        # the box, the menu, "one"
    await until(lambda: simtext.shows("only.wav"), "the folder")
    await tap("A", "A")
    await until(lambda: p.loaded, "the only track")
    assert p.queue == [paths.data("one/only.wav")], "alone in its folder: %s" % p.queue
    task.cancel()


async def nfc_quiet(system):
    """A card read by NFC lights the LEDs only with the LEDs on, and beeps only with the
    interface sounds on."""
    from traboda.apps import nfc
    settings.set("led_effect", "off")
    for leds_on in (True, False):
        for clicks in (True, False):
            settings.set("leds_on", leds_on)
            settings.set("clicks", clicks)
            simstate.audio_bytes = 0
            system.leds.off(now=True)
            nfc._beep_flash(system)
            lit = 0
            for _ in range(20):             # past a whole period of the blinking
                system.leds.tick()
                lit = max(lit, sum(1 for c in simstate.leds if any(c)))
                await asyncio.sleep_ms(20)
            want = (22 if leds_on else 0, clicks)
            assert (lit, simstate.audio_bytes > 0) == want, \
                "leds_on %s, clicks %s: %d LEDs, %d bytes of sound" % (leds_on, clicks, lit,
                                                                       simstate.audio_bytes)


async def retro_info(system):
    """Info sistema tells a Retro-Go partition with an image from an erased one, as the
    Retro-Go app does."""
    import esp32
    from traboda import ui
    from traboda.apps import settings as app
    full = ["launcher", "retro-core", "prboom-go"]
    for erased, want in ((full, "non installato"), ((), "installato"),
                         (("launcher",), "non installato"), (("prboom-go",), "manca Doom"),
                         (("retro-core", "prboom-go"), "manca Emulatori, Doom")):
        def readblocks(self, block, buf):
            buf[0] = 0xFF if self.info()[4] in erased else 0xE9
        esp32.Partition.readblocks = readblocks
        try:
            text, color = app._info_fixed(system)["retro"]
        finally:
            del esp32.Partition.readblocks
        assert text == want == gfx.ellipsize(text, 184), "%r erased: %r" % (erased, text)
        assert color == (ui.ORANGE if erased else ui.GREEN), "%r in the wrong colour" % text


async def mac_remote(system):
    """In Companion play, next and prev go to the Mac as three fixed lines, only while it
    sends data with a player in it and the badge has no track of its own."""
    from traboda.apps import companion
    link, lines = system.hostlink, []
    companion.print = lambda *a: lines.append(a)
    hint = "Musica del Mac"

    async def tap(*names):
        for name in names:
            key(system, name)
            await asyncio.sleep_ms(60)

    def mac(age_ms=0, **more):
        simtext.drawn.clear()
        link.stats = dict({"cpu": 12, "host": "esempio"}, **more)
        link.stats_at = time.ticks_add(time.ticks_ms(), -age_ms)

    mac(app="Music", track="Brano", playing=False)
    task = asyncio.create_task(companion.main(system))
    await until(lambda: simtext.shows(hint), "the hint")
    await tap("play", "next", "prev", "up", "A")
    key(system, "next", 900)
    await asyncio.sleep_ms(60)
    want = [("@@MEDIA play",), ("@@MEDIA next",), ("@@MEDIA prev",)]
    assert lines == want, "the keys print %s" % lines

    mac()                                   # nothing in a player
    await until(lambda: simtext.shows("Niente in riproduzione"), "no track")
    await tap("play", "next", "prev")
    assert lines == want and not simtext.shows(hint), "without a player: %s" % lines[3:]

    mac(app="Music", track="Brano", playing=True)
    await until(lambda: simtext.shows(hint), "the hint again")
    system.player.queue, system.player.index = [paths.data("mia.wav")], 0
    simtext.drawn.clear()
    await until(lambda: simtext.shows("Indietro"), "a new footer")
    await tap("next", "prev")
    assert lines == want and not simtext.shows(hint), "with a badge track: %s" % lines[3:]
    system.player.queue, system.player.index = [], -1

    mac(companion.STALE_MS + 1000, app="Music", track="Brano", playing=True)
    await until(lambda: simtext.shows("In attesa del Mac"), "the waiting screen")
    await tap("play", "next", "prev")
    assert lines == want and not simtext.shows(hint), "with the Mac gone: %s" % lines[3:]
    del companion.print
    key(system, "B")
    await asyncio.wait_for_ms(task, 2000)


async def alarm_alone(system):
    """An alarm nobody stops ends by itself: silence, the screen may sleep, the track it
    paused stays paused, the keys are the core's again, and the Timer tab says how long ago
    the time ran out until a key is pressed."""
    from traboda.apps import clock
    from traboda.countdown import IDLE, RING
    clock.RING_MS = 1500
    notes = []
    play = clock._play
    clock._play = lambda sys, what: (notes.append(what), play(sys, what))
    settings.set("sleep_after", 2)
    system.leds.set_effect("off")
    wav = paths.data("mia.wav")
    with open(wav, "wb") as f:
        f.write(b"RIFF" + struct.pack("<I", 36 + 441000) + b"WAVEfmt "
                + struct.pack("<IHHIIHH", 16, 1, 1, 22050, 44100, 2, 16)
                + b"data" + struct.pack("<I", 441000))
        for _ in range(100):
            f.write(bytes(4410))
    p, a, timer = system.player, system.audio, system.timer
    task = asyncio.create_task(system.run())
    await asyncio.sleep_ms(300)
    system.request_app("clock")
    await until(lambda: system.app_name == "clock", "Clock open")
    p.load([wav])
    timer.left = 300
    timer.start(time.ticks_ms())
    await until(lambda: timer.state == RING and notes, "the alarm")
    assert a.paused and system.claim_media, "the alarm rings under the track"
    await until(lambda: timer.state == IDLE, "the end of the alarm", 4000)
    await until(lambda: simtext.shows("Tempo scaduto 0 min fa"), "when the time ran out")
    rung = len(notes)
    assert p.loaded and a.paused, "the track plays on to an empty room"
    assert not system.claim_media, "the transport keys still go to Clock"
    await until(lambda: not system.screen_on, "the screen asleep", 4000)
    assert len(notes) == rung, "%d notes after the end" % (len(notes) - rung)
    assert not any(any(c) for c in simstate.leds), "the LEDs still flash"
    simstate.press(B.UP)                    # wakes the screen, nothing else
    await asyncio.sleep_ms(80)
    simstate.release(B.UP)
    await until(lambda: system.screen_on, "the screen on")
    await asyncio.sleep_ms(400)
    assert not simtext.shows("Pronto"), "the key that woke the screen cleared it"
    key(system, "up")
    await until(lambda: simtext.shows("Pronto"), "a Timer tab like new")
    task.cancel()

    tab = clock._Timer(timer)               # days later, on USB power
    now = tab.over = time.ticks_ms()
    for minute, want in ((0, "0 min"), (1, "1 min"), (119, "119 min"), (120, "2 h"), (12000, "200 h")):
        while tab.over_min < minute:
            now = time.ticks_add(now, 20000)
            tab.count(now)
        assert tab.ago() == "Tempo scaduto %s fa" % want, "%d min: %s" % (minute, tab.ago())


CASES = (pause_box, reaction_scores, resume_2048, file_times, file_queue, nfc_quiet, retro_info,
         mac_remote, alarm_alone)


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
