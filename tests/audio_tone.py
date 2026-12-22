#!/usr/bin/env python3
"""Every sample of a tone reaches the I2S, even when its DMA is full of a track's audio.

  python3 tests/audio_tone.py [AUDIO_PY]

The I2S is faked: write() takes min(len(buf), free) bytes, as the ESP32 does once asyncio
has marked the I2S, and `free` grows with a virtual clock at the byte rate of the format,
like a DMA played out in real time. Audio is left in the format of a paused 44.1 kHz
stereo track, so its DMA (23,552 bytes, the 24_000 of ibuf) starts full of samples the
stream task had queued: melody(CHIME_WORK) is about 63 KB of PCM, more than the whole DMA,
and every byte of it has to reach the I2S. A second fake takes nothing at all, and the
tone must come back on its own, within ms + 600 ms of the virtual clock. A third fake,
empty, takes a tone in a single write without waiting (a click with no track).

The pitch is measured on the PCM too: every note the Synth can play, at the frequency its
own _freq() asks for, is within 1.5 cents of equal temperament in both formats. CPython only, no
dependency; AUDIO_PY defaults to src/traboda/audio.py.
"""

import ast
import math
import os
import sys
import types

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DMA = 23552                 # 23 x 1024-byte buffers: what ibuf=24_000 holds of 16-bit audio
CHIME_WORK = ((2093, 100), (1568, 100), (1319, 160))
LEVEL = 0.35                # the level clock._play gives a chime


class Clock:
    """Virtual milliseconds: time moves only where the code under test sleeps."""

    def __init__(self):
        self.now = 0

    def reset(self):
        self.now = 0

    def ticks_ms(self):
        return self.now

    def ticks_add(self, t, d):
        return t + d

    def ticks_diff(self, a, b):
        return a - b

    def sleep_ms(self, ms):
        self.now += ms


class FakeI2S:
    """I2S whose DMA holds `dma` bytes played out at the format's byte rate; write takes
    what the DMA has room for and reports that, nothing more."""

    def __init__(self, clock, rate, channels, free):
        self.clock = clock
        self.byte_rate = rate * channels * 2
        self.free = float(free)
        self.at = clock.now
        self.written = 0
        self.calls = 0

    def _room(self):
        self.free = min(DMA, self.free + (self.clock.now - self.at) * self.byte_rate / 1000.0)
        self.at = self.clock.now

    def write(self, buf):
        self._room()
        n = min(len(buf), int(self.free))
        self.free -= n
        self.written += n
        self.calls += 1
        return n


class DeadI2S(FakeI2S):
    """A DMA that never has room: every write is refused."""

    def write(self, buf):
        self.calls += 1
        return 0


class I2C:
    def writeto_mem(self, reg, value):
        pass


def audio_module(path, clock):
    """Audio with board, power and machine stubbed and time replaced by the virtual clock."""
    pkg = types.ModuleType("traboda")
    pkg.__path__ = []
    board = types.ModuleType("traboda.board")
    board.ES8156_ADDR = 0x10
    board.I2S_BCK = board.I2S_WS = board.I2S_DOUT = board.I2S_MCK = 0
    power = types.ModuleType("traboda.power")
    power.speaker = lambda on: None
    machine = types.ModuleType("machine")
    machine.I2S = types.SimpleNamespace(TX=0, RX=1, MONO=0, STEREO=1)
    machine.Pin = lambda n: n
    for name, m in (("traboda", pkg), ("traboda.board", board), ("traboda.power", power),
                    ("machine", machine)):
        sys.modules[name] = m
    mod = types.ModuleType("traboda.audio")
    mod.__package__ = "traboda"
    with open(path) as f:
        exec(compile(f.read(), path, "exec"), mod.__dict__)
    mod.time = clock
    return mod


def opened(mod, clock, rate, channels, free, i2s=None):
    """An Audio already open in `rate`/`channels`, its DMA holding `free` free bytes, or on
    the I2S given."""
    a = mod.Audio(I2C())
    a.i2s = i2s or FakeI2S(clock, rate, channels, free)
    a.rate, a.channels = rate, channels
    return a


def synth_notes():
    """(name, Hz the Synth asks for, true Hz) for each of its notes: octaves 2 to 5, up to
    the Re above the top Do. Only _freq() is taken from the app, which needs a screen."""
    path = os.path.join(ROOT, "src/traboda/apps/synth.py")
    with open(path, encoding="utf-8") as f:
        tree = ast.parse(f.read())
    tree.body = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_freq"]
    scope = {}
    exec(compile(tree, path, "exec"), scope)
    for octave in range(2, 6):
        for semi in range(15):
            yield ("semitone %d of octave %d" % (semi, octave), scope["_freq"](semi, octave),
                   440 * 2 ** ((12 * (octave + 1) + semi - 69) / 12))


def pitch(pcm, rate, channels):
    """The frequency of a square wave, from its first to its last rising edge."""
    left = memoryview(pcm).cast("h")[::channels]
    edges = [i for i in range(1, len(left)) if left[i - 1] <= 0 < left[i]]
    return (len(edges) - 1) * rate / (edges[-1] - edges[0])


def main():
    path = sys.argv[1] if len(sys.argv) > 1 else os.path.join(ROOT, "src/traboda/audio.py")
    clock = Clock()
    mod = audio_module(path, clock)              # Audio runs on the virtual clock

    # A chime over a paused track: the DMA is full of the track's samples when it starts.
    clock.reset()
    a = opened(mod, clock, 44100, 2, 0)
    a.paused = True                                  # play_pause only flips this
    a.melody(CHIME_WORK, LEVEL)
    want = sum(len(a._tone_pcm(f, ms, LEVEL)) for f, ms in CHIME_WORK)
    got, waited = a.i2s.written, clock.now
    audio_ms = want * 1000 // (44100 * 2 * 2)          # the chime's own length
    if got != want:
        print("audio_tone: FAIL: %d of %d chime bytes reached a DMA that was full, in %d ms"
              % (got, want, waited))
        sys.exit(1)
    if waited > audio_ms + 60:                         # the notes' length, plus the 5 ms waits
        print("audio_tone: FAIL: the chime waited %d ms for %d bytes (%d ms of audio)"
              % (waited, want, audio_ms))
        sys.exit(1)

    # A DMA that takes nothing must not hold the UI: the tone gives up on its deadline.
    clock.reset()
    a = opened(mod, clock, 44100, 2, 0, DeadI2S(clock, 44100, 2, 0))
    a.tone(2093, 100, LEVEL)
    if a.i2s.written or not a.i2s.calls:
        print("audio_tone: FAIL: a refused tone wrote %d bytes" % a.i2s.written)
        sys.exit(1)
    blocked = clock.now
    if blocked > 100 + 600 + 5:
        print("audio_tone: FAIL: a tone over a blocked DMA ran %d ms, past its 700 ms" % blocked)
        sys.exit(1)

    # An empty DMA takes a whole note in one write, without any waiting.
    clock.reset()
    a = opened(mod, clock, 22050, 1, DMA)
    a.click()
    if a.i2s.written != len(a._tone_pcm(2400, 6, 0.12)) or a.i2s.calls != 1 or clock.now:
        print("audio_tone: FAIL: a click over an empty DMA: %d bytes in %d calls, %d ms"
              % (a.i2s.written, a.i2s.calls, clock.now))
        sys.exit(1)

    # Under a playing track there is no mixer: the tone is skipped.
    clock.reset()
    a = opened(mod, clock, 44100, 2, DMA)
    a.playing = True
    a.melody(CHIME_WORK, LEVEL)
    if a.i2s.written or clock.now:
        print("audio_tone: FAIL: a chime under a playing track wrote %d bytes" % a.i2s.written)
        sys.exit(1)

    worst = 0
    for rate, channels in ((22050, 1), (44100, 2)):
        a = opened(mod, clock, rate, channels, DMA)
        for name, asked, true in synth_notes():
            got_hz = pitch(a._tone_pcm(asked, 1000, LEVEL), rate, channels)
            cents = 1200 * math.log2(got_hz / true)
            if abs(cents) > abs(worst):
                worst = cents
            if abs(cents) > 1.5:
                print("audio_tone: FAIL: %s at %d Hz is %.1f Hz instead of %.1f (%+.0f cents)"
                      % (name, rate, got_hz, true, cents))
                sys.exit(1)

    print("audio_tone: %d of %d chime bytes through a full DMA in %d ms, a blocked DMA gives "
          "up in %d ms, a click in one write to an empty DMA, no tone under a playing track, "
          "the Synth's notes in tune (worst %+.1f cents): ok"
          % (got, want, waited, blocked, worst))


if __name__ == "__main__":
    main()
