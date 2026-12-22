"""Sound through the ES8156 DAC: headphone jack always, speaker amp when enabled.

The codec is configured over I2C with Espressif's ES8156 sequence (the one the badge's own
firmwares use) after the I2S clocks run, MCLK included. Playback streams 16-bit PCM WAV
through machine.I2S with asyncio, so the UI keeps running; the player fills `levels` for
the LED VU meter.
"""

import asyncio
import struct
import time
from machine import I2S, Pin

from . import board, power

_INIT = ((0x02, 0x04), (0x20, 0x2A), (0x21, 0x3C), (0x22, 0x00), (0x24, 0x07), (0x23, 0x00),
         (0x0A, 0x01), (0x0B, 0x01), (0x11, 0x00), (0x14, 0xB3), (0x0D, 0x14), (0x18, 0x00),
         (0x08, 0x3F), (0x00, 0x02), (0x00, 0x03), (0x25, 0x20))
_STOP = ((0x14, 0x00), (0x19, 0x02), (0x21, 0x1F), (0x22, 0x02), (0x25, 0x21), (0x25, 0xA1),
         (0x18, 0x01), (0x09, 0x02), (0x09, 0x01), (0x08, 0x00))
_UI_RATE = 22050


def parse_wav(f):
    """Reads a RIFF/WAVE header. Returns (rate, channels, bits, data_bytes); f is left at
    the first sample."""
    head = f.read(12)
    if len(head) < 12 or head[:4] != b"RIFF" or head[8:12] != b"WAVE":
        raise ValueError("not a WAV file")
    rate = channels = bits = None
    while True:
        chunk = f.read(8)
        if len(chunk) < 8:
            raise ValueError("WAV without data")
        cid, size = chunk[:4], struct.unpack("<I", chunk[4:])[0]
        if cid == b"fmt ":
            fmt = f.read(size)
            tag, channels, rate = struct.unpack_from("<HHI", fmt)
            bits = struct.unpack_from("<H", fmt, 14)[0]
            if tag not in (1, 0xFFFE):
                raise ValueError("compressed WAV (only PCM)")
        elif cid == b"data":
            if rate is None:
                raise ValueError("WAV data before fmt")
            return rate, channels, bits, size
        else:
            f.seek(size + (size & 1), 1)


class Audio:
    def __init__(self, i2c):
        self.i2c = i2c
        self.i2s = None
        self.rate = 0
        self.channels = 0
        self.volume = 60
        self.speaker_enabled = True
        self.levels = (0.0, 0.0)
        # player state
        self.track = None          # path being played
        self.playing = False
        self.paused = False
        self.position = 0          # bytes of PCM sent
        self.length = 0            # bytes of PCM in the track
        self.byte_rate = 1
        self.error = None
        self.ended = False         # set when a track ran to its end by itself
        self._task = None
        self._file = None          # the track being streamed
        self._stop = False
        self._seek_to = None
        self._b1 = bytearray(1)
        self._tones = {}           # (freq, ms, level, rate, channels) -> PCM
        self._last_use = time.ticks_ms()

    # -- codec -----------------------------------------------------------------------------

    def _reg(self, reg, value):
        self._b1[0] = value
        self.i2c.writeto_mem(board.ES8156_ADDR, reg, self._b1)

    def _open(self, rate, channels):
        if self.i2s and rate == self.rate and channels == self.channels:
            return
        if self.i2s:
            self.i2s.deinit()
        self.i2s = I2S(0, sck=Pin(board.I2S_BCK), ws=Pin(board.I2S_WS), sd=Pin(board.I2S_DOUT),
                       mck=Pin(board.I2S_MCK), mode=I2S.TX, bits=16,
                       format=I2S.STEREO if channels == 2 else I2S.MONO,
                       rate=rate, ibuf=24_000)
        self.rate = rate
        self.channels = channels
        time.sleep_ms(2)
        for reg, value in _INIT:
            self._reg(reg, value)
        self.set_volume(self.volume)
        power.speaker(self.speaker_enabled)

    def close(self):
        if self.i2s:
            for reg, value in _STOP:
                self._reg(reg, value)
            power.speaker(False)
            self.i2s.deinit()
            self.i2s = None
            self.rate = 0

    def set_volume(self, percent):
        """0-100 %: -45 dB .. +3 dB on the codec's 0.5 dB volume register, 0 mutes."""
        self.volume = max(0, min(100, percent))
        if self.i2s:
            reg = 0 if self.volume == 0 else 0xBF + int((-45 + 48 * self.volume / 100) * 2)
            self._reg(0x14, max(0, min(255, reg)))

    def set_speaker(self, on):
        self.speaker_enabled = on
        if self.i2s:
            power.speaker(on)

    # -- effects ---------------------------------------------------------------------------

    def tone(self, freq, ms, level=0.3):
        """A short square tone; freq is in Hz, a float for a note in tune. It blocks for about
        its duration, longer while the I2S drains the samples a paused track had queued in
        its DMA, and at ms + 600 ms it gives up on the bytes still refused. It plays in the
        format of a paused track rather than re-opening the I2S under it; while a track
        plays it is skipped (there is no mixer)."""
        if self.playing and not self.paused:
            return
        if self.i2s is None:
            self._open(_UI_RATE, 1)
        pcm = memoryview(self._tone_pcm(freq, ms, level))
        off = 0
        # write() hands over only what the DMA has room for (the stream task of a paused
        # track leaves it full of samples, and asyncio marks the I2S so it never blocks),
        # so keep writing while the DMA drains, bounded so a DMA that takes nothing
        # cannot hold the UI.
        deadline = time.ticks_add(time.ticks_ms(), ms + 600)
        while off < len(pcm):
            n = self.i2s.write(pcm[off:]) or 0
            off += n
            if off < len(pcm):
                if time.ticks_diff(time.ticks_ms(), deadline) >= 0:
                    break
                if n == 0:
                    time.sleep_ms(5)
        self._last_use = time.ticks_ms()

    def _tone_pcm(self, freq, ms, level):
        key = (freq, ms, level, self.rate, self.channels)
        pcm = self._tones.get(key)
        if pcm is not None:
            return pcm
        rate = self.rate
        frame = 2 * self.channels
        n = max(1, rate * ms // 1000)
        # a period of whole samples would put a high note up to 73 cents off: repeat a block
        # of the few periods that together come closest to whole samples
        freq = max(1, freq)
        best = None
        for periods in range(1, 17):
            size = max(2 * periods, round(periods * rate / freq))
            off = abs(size * freq / (periods * rate) - 1)
            if best is None or off < best:
                best, k, block = off, periods, size
            if best < 0.0005:           # under 1 cent
                break
        amp = int(32767 * level)
        hi = struct.pack("<h", amp) * self.channels
        lo = struct.pack("<h", -amp) * self.channels
        edges = [i * block // (2 * k) for i in range(2 * k + 1)]
        wave = b"".join([(lo if i % 2 else hi) * (edges[i + 1] - edges[i]) for i in range(2 * k)])
        pcm = bytearray((wave * (n // block + 1))[:n * frame])   # repeated in C
        fade = min(n // 2, rate // 200)
        for i in range(fade):                                    # 5 ms ramps, both ends
            for j in (i, n - 1 - i):
                for c in range(self.channels):
                    o = j * frame + 2 * c
                    v = struct.unpack_from("<h", pcm, o)[0]
                    struct.pack_into("<h", pcm, o, v * i // fade)
        if len(self._tones) > 48:
            self._tones.clear()
        self._tones[key] = pcm
        return pcm

    def idle_check(self):
        """Powers the codec, amplifier and boost down after 2 s without sound (30 s while a
        track is paused); playback re-opens them. Called by the status task."""
        if self.i2s is None:
            return
        idle = time.ticks_diff(time.ticks_ms(), self._last_use)
        if (not self.playing and idle > 2000) or (self.paused and idle > 30000):
            self.close()

    def click(self):
        self.tone(2400, 6, 0.12)

    def melody(self, notes, level=0.3):
        """notes: [(freq_hz or 0 for a rest, ms), ...]"""
        for freq, ms in notes:
            if freq:
                self.tone(freq, ms, level)
            else:
                time.sleep_ms(ms)

    # -- player ----------------------------------------------------------------------------

    def play(self, path):
        self.stop()
        self.track = path
        self.error = None
        self.ended = False
        self._stop = False
        self._task = asyncio.create_task(self._run(path))

    def toggle(self):
        if self.playing:
            self.paused = not self.paused
            self._last_use = time.ticks_ms()

    def stop(self):
        if self._task:
            self._stop = True
            self._task.cancel()
            self._task = None
        if self._file:              # now, not when the task unwinds: the caller may be about
            self._file.close()      # to unmount the card it is on
            self._file = None
        self.playing = False
        self.paused = False
        self.levels = (0.0, 0.0)

    @property
    def elapsed(self):
        return self.position / self.byte_rate

    @property
    def duration(self):
        return self.length / self.byte_rate

    def seek(self, seconds):
        self._seek_to = max(0, int(seconds * self.byte_rate)) & ~3

    async def _run(self, path):
        me = asyncio.current_task()
        f = None
        try:
            f = self._file = open(path, "rb")
            rate, channels, bits, size = parse_wav(f)
            if bits != 16:
                raise ValueError("%d-bit WAV (only 16-bit)" % bits)
            data_start = f.tell()
            self._open(rate, channels)
            self.byte_rate = rate * channels * 2
            self.length = size
            self.position = 0
            self.playing = True
            self._seek_to = None
            i2s = self.i2s
            out = asyncio.StreamWriter(i2s)
            buf = bytearray(4096)
            mv = memoryview(buf)
            frame = channels * 2
            while not self._stop:
                if self.paused:
                    self.levels = (0.0, 0.0)
                    await asyncio.sleep_ms(40)
                    continue
                if self.i2s is not i2s:          # closed while paused, or re-opened
                    self._open(rate, channels)
                    i2s = self.i2s
                    out = asyncio.StreamWriter(i2s)
                self._last_use = time.ticks_ms()
                if self._seek_to is not None:
                    f.seek(data_start + min(self._seek_to, size))
                    self.position = min(self._seek_to, size)
                    self._seek_to = None
                n = min(f.readinto(buf), size - self.position)   # stop at the data chunk's end
                n -= n % frame
                if n <= 0:
                    self.ended = True
                    break
                self.position += n
                self.levels = _peaks(buf, n, channels)
                out.out_buf = mv[:n]
                await out.drain()
        except asyncio.CancelledError:
            pass
        except Exception as e:  # noqa: BLE001 - surfaced in the player UI
            self.error = str(e)
        finally:
            if f:
                f.close()
            if self._task is me:                 # a cancelled old stream leaves the new one be
                self.playing = False
                self.levels = (0.0, 0.0)
                self._task = self._file = None


def _peaks(buf, n, channels):
    """Rough per-channel peak (0..1) from 24 samples spread over the block."""
    step = max(4, (n // 24) & ~3)
    left = right = 0
    unpack = struct.unpack_from
    for i in range(0, n - 3, step):
        if channels == 2:
            l, r = unpack("<hh", buf, i)
        else:
            l = r = unpack("<h", buf, i)[0]
        if l < 0:
            l = -l
        if r < 0:
            r = -r
        if l > left:
            left = l
        if r > right:
            right = r
    return left / 32768, right / 32768
