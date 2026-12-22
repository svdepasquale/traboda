#!/usr/bin/env python3
"""The NFC app keeps the reader's RF field up only while it polls or writes.

  python3 tests/nfc_field.py

Drives src/traboda/apps/nfc.py's main() under CPython, with stub traboda.* modules and
the simulator's fake reader (sim/fake/nfc_fake.py), through scripted key presses. At
every screen the app cannot leave by itself (result screen, menus, keyboard, dialogs,
archive) the reader must be powered down, and it must never be used without
power.rfid(True) and init() since it was last powered down. It also checks that a card
left on the reader is not read again after its result screen or the archive, that one
removed and put back or held through an idle screen sleep is, that a URL write still
writes and verifies, and that an archived tag's message is written to the next tag held to
the reader, once confirmed. CPython only, no dependency.
"""

import asyncio
import os
import shutil
import sys
import tempfile
import types

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "sim", "fake"))

import nfc_fake  # noqa: E402

if not hasattr(asyncio, "sleep_ms"):          # MicroPython's asyncio has sleep_ms
    async def _sleep_ms(ms):
        await asyncio.sleep(0)
    asyncio.sleep_ms = _sleep_ms

HOME, REDRAW = 5, 6                           # core.HOME, core.REDRAW
KEY_A, KEY_B, PRESS, LONG, CLICK = 4, 5, 1, 4, 7
EV_A = CLICK << 4 | KEY_A
EV_B = PRESS << 4 | KEY_B
EV_HOME = HOME << 4 | KEY_B
URL = "https://traboda.example/t"


class _Any:
    """gfx, icons and the drawing half of ui: every call is a no-op."""

    def __getattr__(self, name):
        if name == "wrap":
            return lambda s, *a, **k: [str(s)]
        if name == "ellipsize":
            return lambda s, *a, **k: s
        return lambda *a, **k: 0


def _stub(name, **attrs):
    m = types.ModuleType(name)
    m.__getattr__ = lambda attr: getattr(_Any(), attr)
    for k, v in attrs.items():
        setattr(m, k, v)
    sys.modules[name] = m
    return m


DATA = tempfile.mkdtemp(prefix="nfc_field.")
pkg = _stub("traboda")
pkg.__path__ = []
_stub("traboda.apps").__path__ = []
for _n in ("gfx", "icons"):
    setattr(pkg, _n, _stub("traboda." + _n))
pkg.settings = _stub("traboda.settings", get=lambda key, default=None: True)
pkg.buttons = _stub("traboda.buttons", A=KEY_A, B=KEY_B, PRESS=PRESS, LONG=LONG, CLICK=CLICK,
                    key=lambda ev: ev & 15, kind=lambda ev: ev >> 4)
pkg.paths = _stub("traboda.paths", data=lambda name="": os.path.join(DATA, name))
_stub("traboda.mfrc522", AUTH_A=0x60)


class Item:
    def __init__(self, label, value=None, icon=None, tag=None, **kw):
        self.label, self.value, self.icon, self.tag = label, value, icon, tag


class Fake(nfc_fake.FakeReader):
    """The fake reader, with the numbers of the pages written."""

    def __init__(self, kind):
        super().__init__(kind)
        self.written = []

    def ul_write(self, page, data):
        self.written.append(page)
        return super().ul_write(page, data)


class Run:
    """One scripted session: the script, the reader's power state and what went wrong."""

    def __init__(self, name, kind, script):
        self.name = name
        self.script = list(script)
        self.on = True                # main() powers the reader up before it opens it
        self.ready = False
        self.card = True
        self.reads = 0
        self.toasts = []
        self.errors = []
        self.screen_on = True
        self.fake = Fake(kind)

    def fail(self, msg):
        self.errors.append("%s: %s" % (self.name, msg))

    def step(self, where, timed):
        """The next script step at a wait; a blocking wait must find the field off."""
        if not timed and self.on:
            self.fail("RF field on while the app waits at " + where)
        while self.script and self.script[0][0] in ("card", "reads"):
            act = self.script.pop(0)
            if act[0] == "card":
                self.card = act[1]
            elif self.reads != act[1]:
                self.fail("%d card reads before %s, expected %d" % (self.reads, where, act[1]))
        return self.script.pop(0) if self.script else ("key", EV_HOME)


class Power:
    def __init__(self, run):
        self.run = run

    def rfid(self, on):
        self.run.on = bool(on)
        self.run.ready = self.run.ready and self.run.on


class Reader:
    """The fake reader, with card presence and the power state checked on each command."""

    def __init__(self, run):
        self.run = run

    def init(self):
        self.run.ready = self.run.on
        return self.run.fake.init()

    def __getattr__(self, name):
        real = getattr(self.run.fake, name)
        if name in ("halt", "version"):
            return real

        def call(*a, **k):
            if not self.run.ready:
                self.run.fail("reader.%s() with the reader powered down or not init()ed" % name)
            if name in ("request", "select") and not self.run.card:
                return None
            return real(*a, **k)
        return call


class Audio:
    def __init__(self, run):
        self.run = run

    def melody(self, *a, **k):        # the app beeps once per card it reads
        self.run.reads += 1


class System:
    HOME = HOME
    REDRAW = REDRAW
    leds = None

    def __init__(self, run):
        self.run = run
        self.power = Power(run)
        self.audio = Audio(run)

    @property
    def screen_on(self):
        return self.run.screen_on

    def show(self, *a, **k):
        pass

    async def sleep_ms(self, ms, interruptible=False):
        return None

    def is_back(self, ev):
        k, kind = ev & 15, ev >> 4
        return kind == HOME or (k == KEY_B and kind == PRESS) or (k == KEY_A and kind == LONG)

    async def event(self, timeout_ms=None):
        run = self.run
        run.screen_on = True
        act = run.step("sys.event(timeout_ms=%r)" % timeout_ms, timeout_ms is not None)
        if act[0] == "key":
            return act[1]
        if act[0] == "doze" and timeout_ms is not None:
            run.screen_on = False     # the core put the screen to sleep during this wait
            return None
        if act[0] != "tick" or timeout_ms is None:
            run.fail("the script expected %r at a %s wait" % (act, timeout_ms))
            return EV_HOME
        return None


RUN = [None]


async def _menu(sys_, title, items, *a, **k):
    act = RUN[0].step("ui.menu(%r)" % title, False)
    for it in items:
        if act[1] in (it.tag, "*first"):
            return it
    return None


async def _keyboard(sys_, title, text="", *a, **k):
    return RUN[0].step("ui.keyboard(%r)" % title, False)[1]


async def _dialog(sys_, title, message, options=("OK",), *a, **k):
    return RUN[0].step("ui.dialog(%r)" % title, False)[1]


async def _toast(sys_, msg, *a, **k):
    RUN[0].toasts.append(msg)


pkg.ui = _stub("traboda.ui", Item=Item, menu=_menu, keyboard=_keyboard, dialog=_dialog,
               toast=_toast)

import importlib.util  # noqa: E402

_spec = importlib.util.spec_from_file_location(
    "traboda.apps.nfc", os.path.join(ROOT, "src", "traboda", "apps", "nfc.py"))
nfc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(nfc)

TICKS = [("tick",)] * 4
CASES = (
    ("result screen, then back", "ntag215",
     [("key", EV_B)] + TICKS + [("reads", 1), ("card", False)] + TICKS
     + [("card", True), ("tick",), ("reads", 2)]),
    ("Classic result screen", "mclassic", [("key", EV_B)] + TICKS + [("reads", 1)]),
    ("card held through an idle sleep", "ntag215",
     [("key", EV_B)] + TICKS + [("reads", 1), ("doze",), ("tick",), ("reads", 2)]),
    ("write a URL", "ntag215",
     [("key", EV_A), ("menu", "url"), ("keyboard", URL), ("dialog", 0), ("key", EV_B)]
     + TICKS + [("reads", 1)]),
    ("write with the card gone", "ntag215",
     [("key", EV_A), ("menu", "url"), ("keyboard", URL), ("card", False), ("dialog", 0),
      ("dialog", None), ("card", True), ("key", EV_B)] + TICKS + [("reads", 1)]),
    ("archive", "ntag215",
     [("key", EV_A), ("menu", "save"), ("key", EV_B)] + TICKS
     + [("key", EV_A), ("menu", "*first"), ("key", EV_B), ("menu", None)] + TICKS
     + [("reads", 1)]),
    ("write an archived tag", "ntag215",
     [("key", EV_A), ("menu", "save"), ("key", EV_B)] + TICKS
     + [("key", EV_A), ("menu", "*first"), ("key", EV_A), ("card", False), ("menu", "write")]
     + TICKS + [("reads", 1), ("card", True), ("tick",), ("dialog", 0), ("reads", 2),
                ("key", EV_B), ("menu", None)] + TICKS + [("reads", 2)]),
    ("an archived tag, not confirmed", "ntag215",
     [("key", EV_A), ("menu", "arch"), ("menu", "*first"), ("key", EV_A), ("menu", "write"),
      ("dialog", 1), ("key", EV_A), ("card", False), ("menu", "write")] + TICKS
     + [("key", EV_B), ("key", EV_B), ("menu", None), ("reads", 2)]),
)


def main():
    errors = []
    for name, kind, script in CASES:
        run = Run(name, kind, script)
        RUN[0] = run
        reader = Reader(run)
        reader.init()
        nfc.READER_FACTORY = lambda sys_, r=reader: r
        asyncio.run(nfc.main(System(run)))
        if run.script:
            run.fail("the app left before the script ended, at %r" % (run.script[0],))
        if run.on:
            run.fail("the app ended with the reader powered up")
        if name == "write a URL":
            written = b"".join(run.fake.pages.get(p, b"") for p in range(4, 40))
            if URL[8:].encode() not in written or not run.toasts:
                run.fail("the URL was not written and verified")
        elif name == "write an archived tag" and (4 not in run.fake.written or not run.toasts):
            run.fail("the message was not written and verified")
        elif name == "an archived tag, not confirmed" and run.fake.written:
            run.fail("written without a yes")
        errors += run.errors
    shutil.rmtree(DATA, ignore_errors=True)
    for e in errors:
        print("nfc_field: FAIL: " + e)
    if errors:
        sys.exit(1)
    print("nfc_field: %d sessions: ok" % len(CASES))


if __name__ == "__main__":
    main()
