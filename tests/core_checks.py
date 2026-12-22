"""What the core does by itself, with no app in the way (MicroPython, run by tests/smoke.py).

  micropython tests/core_checks.py TMPDIR

Runs a System on the simulator's fakes, with its files in TMPDIR, and checks that:
- with the LEDs switched off, the boot splash and a notification leave them dark;
- the music goes on past a WAV it cannot play, and keeps the error of one the user picked;
- mount_sd() finds the files of a card put back or swapped with the badge on, says so when it
  is gone, and stops a track paused on the old card, which the Walkman's deck plays again;
- an app or a game that was closed is unloaded: neither sys.modules nor its package keeps it;
- "Standby automatico" waits for the whole time with nothing going on, and a low battery is
  said once per discharge.
"""

import sys

ROOT = (sys.argv[0].rsplit("/", 1)[0] if "/" in sys.argv[0] else ".") + "/.."   # tests/..
sys.path.insert(0, ROOT + "/src")
sys.path.insert(0, ROOT + "/sim/fake")

import asyncio  # noqa: E402
import gc  # noqa: E402
import os  # noqa: E402
import struct  # noqa: E402

import machine  # noqa: E402
import simstate  # noqa: E402

import traboda  # noqa: E402
import traboda.apps  # noqa: E402
import traboda.core  # noqa: E402
from traboda import buttons, paths, settings  # noqa: E402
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


class SDCard:
    """machine.SDCard as the esp32 port has it: the card is initialised once per object, one
    that has lost power since answers with an error, and a second object is refused until
    the first is deinitialised. A card is a bytearray of 512-byte blocks."""
    slot = None             # the card in the socket
    ready = None            # the card initialised and never without power since
    host = False

    def __init__(self, **k):
        if SDCard.host:
            raise OSError("ESP_ERR_INVALID_STATE")
        gc.collect()                # at the worst moment for whoever still uses the old card
        SDCard.host = True
        self.init = False

    def deinit(self):
        SDCard.host = False

    def _ensure(self):
        if not self.init and SDCard.slot is not None:
            SDCard.ready = SDCard.slot
            self.init = True
        return self.init

    def readblocks(self, n, buf):
        if not self._ensure():
            return False
        if SDCard.ready is None:
            return -5
        buf[:] = SDCard.ready[n * 512:n * 512 + len(buf)]
        return 0

    def writeblocks(self, n, buf):
        SDCard.ready[n * 512:n * 512 + len(buf)] = buf
        return 0

    def ioctl(self, op, arg):
        if op in (1, 4, 5) and not self._ensure():
            return -1
        return {4: len(SDCard.slot) // 512 if SDCard.slot else 0, 5: 512}.get(op, 0)


def insert(card):
    SDCard.slot, SDCard.ready = card, None


async def sd_swap(system):
    def card(name):
        insert(bytearray(512 * 512))
        sd = SDCard()
        os.VfsFat.mkfs(sd)
        os.mount(sd, "/sd")
        wav("/sd/" + name, 16, 80000)
        os.umount("/sd")
        sd.deinit()
        return SDCard.slot

    power = system.power
    real = machine.SDCard, power.sd_present, paths.SD
    machine.SDCard, power.sd_present = SDCard, lambda: SDCard.slot is not None
    first, second = card("uno.wav"), card("due.wav")
    paths.SD = "/sd"
    p, a = system.player, system.audio
    faults = []                             # tasks that failed with nobody waiting for them
    loop = asyncio.get_event_loop()
    loop.set_exception_handler(lambda loop, context: faults.append(context["exception"]))
    for what, there, want in (("inserted", first, ["uno.wav"]),
                              ("still there", None, ["uno.wav"]),
                              ("taken out and put back", first, ["uno.wav"]),
                              ("swapped", second, ["due.wav"]),
                              ("taken out", False, None),
                              ("not formatted", bytearray(8 * 512), None),
                              ("inserted again", first, ["uno.wav"])):
        if what == "swapped":
            p.load(["/sd/uno.wav"])
            await asyncio.sleep_ms(100)
            p.play_pause()
            assert a.playing and a.paused, "the card's track: error %s" % a.error
        if there is not None:
            insert(there or None)
        try:
            got = os.listdir("/sd") if system.mount_sd() else None
            for name in got or ():          # a listing can come from what FAT has buffered
                with open("/sd/" + name, "rb") as f:
                    f.read()
        except OSError as e:
            got = e
        assert got == want and system.sd_mounted == bool(want), \
            "card %s: %r, want %r (errors: %s)" % (what, got, want, system.errors)
        assert not a.playing, "card %s: the old card's track goes on" % what
        await asyncio.sleep_ms(20)
        assert not faults, "card %s: %r in a task" % (what, faults)

    assert system.errors == ["sd: [Errno 19] ENODEV"], system.errors    # the unformatted card's
    system.errors.clear()

    # with a queue loaded the Walkman opens on its deck, not on the list read from the card
    p.load(["/sd/uno.wav"])
    await asyncio.sleep_ms(100)
    p.play_pause()
    assert a.playing and a.paused, "the card's track: error %s" % a.error
    insert(first)
    task = asyncio.create_task(system.run_app("music"))
    await asyncio.sleep_ms(300)
    system.inject_key(buttons.A)
    await asyncio.sleep_ms(300)
    assert a.playing and not a.paused, "card put back, Walkman opened, A: error %s" % a.error
    system.request_app("home")
    await task
    system._requested_app = None
    assert not faults, "the Walkman on a card put back: %r in a task" % faults
    p.load([])
    loop.set_exception_handler(None)
    machine.SDCard, power.sd_present, paths.SD = real


async def unload(system):
    async def opened(name):
        """Opens the app (in the hub, also its first game) and leaves for home."""
        task = asyncio.create_task(system.run_app(name))
        await asyncio.sleep_ms(200)
        if name == "games":
            game = "traboda.apps.games.snake"
            hub = sys.modules["traboda.apps.games"]
            system.inject_key(buttons.A)
            await asyncio.sleep_ms(1500)
            assert game in sys.modules, "no game was opened"
            system.inject_key(buttons.PLAY)             # the pause menu, then Esci
            await asyncio.sleep_ms(300)
            system.inject_key(buttons.LEFT)
            system.inject_key(buttons.A)
            for _ in range(100):
                if game not in sys.modules:
                    break
                await asyncio.sleep_ms(20)
            assert game not in sys.modules, "the game was not closed"
            assert not hasattr(hub, "snake"), "the hub still holds the game that was closed"
        system.request_app("home")
        await task
        system._requested_app = None

    for name in ("files", "games", "files", "games"):   # opened again, it is loaded again
        await opened(name)
        assert "traboda.apps." + name not in sys.modules
        assert not hasattr(traboda.apps, name), "traboda.apps still holds " + name
    await opened("games.snake")                         # a game opened by its own name
    assert not hasattr(sys.modules["traboda.apps.games"], "snake"), "the hub still holds the game"
    assert not system.errors, system.errors


class FastForward:
    """asyncio for the core, with its pauses added up instead of waited for."""
    ms = 0

    @staticmethod
    async def sleep_ms(ms):
        FastForward.ms += ms
        await asyncio.sleep_ms(0)


async def forgotten(system):
    went, said = [], []

    async def idle(seconds):
        """That long in the status task's time: did it go to standby, what did it notify."""
        went.clear()
        said.clear()
        end = FastForward.ms + seconds * 1000
        while FastForward.ms < end:
            await asyncio.sleep_ms(0)
        return bool(went), len(said)

    real = system.power.standby
    system.power.standby = lambda *a: went.append(a)
    system.notify = lambda text, *a: said.append(text)
    traboda.core.asyncio = FastForward
    simstate.usb = False
    system.audio.close()
    status = asyncio.create_task(system._status_task())

    assert await idle(3600) == (False, 0), "off by default: went to standby"
    settings.set("standby_after", 900)
    settings.set("nickname", "Ada", False)      # not saved yet, as from the quick panel
    system.buttons.last_activity += 1           # a key
    assert await idle(890) == (False, 0), "went to standby early"
    assert await idle(20) == (True, 0), "forgotten on battery: still on after 15 min"
    settings.load()
    assert settings.get("nickname") == "Ada", "standby lost a setting"

    def usb(on):
        simstate.usb = on

    def sound(on):
        system.audio.playing = on
        system.audio._open(8000, 1) if on else system.audio.close()

    def timer(on):
        system.timer.start(0) if on else system.timer.reset()

    def app(on):
        system.app_name = "ble" if on else None

    for busy in (usb, sound, timer, app):
        busy(True)
        assert await idle(1000) == (False, 0), "standby with %s" % busy.__name__
        busy(False)
        assert await idle(880) == (False, 0), "standby soon after %s" % busy.__name__
        assert await idle(40) == (True, 0), "no standby after %s" % busy.__name__

    # an app open: it is asked to leave first, as by HOME, and gets a few seconds for it
    system.app_name = "games"
    system.buttons.last_activity += 1
    assert await idle(890) == (False, 0) and not system.leaving(), "asked to leave early"
    assert await idle(13) == (False, 0) and system.leaving(), "not asked to leave before standby"
    system.app_name, system._home = "home", False
    assert await idle(2) == (True, 0), "no standby once the app has left"
    system.app_name = "games"
    system.buttons.last_activity += 1
    assert await idle(920) == (True, 0), "an app that does not leave held standby off"
    system.app_name, system._home = None, False
    settings.set("standby_after", 0)

    # volts, on USB, notices: once on the way down, again only after a charge
    for volts, plugged, want in ((3.80, False, 0), (3.55, False, 1), (3.54, False, 0),
                                 (3.61, False, 0), (3.55, False, 0), (3.55, True, 0),
                                 (3.55, False, 1), (3.70, False, 0), (3.55, False, 1)):
        simstate.battery_volts, simstate.usb = volts, plugged
        got = await idle(65)
        assert got == (False, want), "battery at %s V, USB %s: %s" % (volts, plugged, said)

    status.cancel()
    traboda.core.asyncio = asyncio
    system.power.standby = real
    del system.notify


async def main(tmp):
    paths.ROOT, paths.SD = tmp, tmp + "/sd"
    system = System()
    for check in (leds_off, bad_track, sd_swap, unload, forgotten):
        await check(system)
        print("core %s ok" % check.__name__)


asyncio.run(main(sys.argv[1]))
