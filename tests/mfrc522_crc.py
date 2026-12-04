#!/usr/bin/env python3
"""READ and GET_VERSION replies count only when their CRC_A matches.

  python3 tests/mfrc522_crc.py [MFRC522_PY]

Drives the reader driver over a register-level fake MFRC522 (FIFO, CalcCRC, Transceive with
a scripted card) and checks that read_block / get_version return the data of a reply whose
CRC_A matches and None for one with two flipped bits in a byte (parity cannot see it), a
damaged or byte-swapped CRC, or no CRC at all. The simulator swaps the whole driver for a
fake reader, so this is the only offline run of the driver's own receive path.

It prints one line, or the cases that fail, and exits 1. CPython only, no dependency;
MFRC522_PY defaults to src/traboda/mfrc522.py.
"""

import os
import sys
import time
import types

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

_COMMAND, _COMIRQ, _DIVIRQ, _FIFODATA, _FIFOLEVEL = 0x01, 0x04, 0x05, 0x09, 0x0A
_BITFRAMING, _CRCRESULT_H, _CRCRESULT_L = 0x0D, 0x21, 0x22


def crc_a(data):
    """ISO/IEC 14443-3 CRC_A, low byte first."""
    c = 0x6363
    for b in data:
        b ^= c & 0xFF
        b = (b ^ (b << 4)) & 0xFF
        c = (c >> 8) ^ (b << 8) ^ (b << 3) ^ (b >> 4)
    return bytes((c & 0xFF, c >> 8))


class Chip:
    """Registers behind the SPI bus; `card(frame)` answers a frame (CRC stripped) or None."""

    def __init__(self):
        self.reg = {}
        self.fifo = bytearray()
        self.addr = None
        self.card = None
        self.bad_tx = []

    def cs(self, v):
        self.addr = None

    def init(self, baudrate=None, **kw):
        pass

    def write(self, buf):
        buf = bytes(buf)
        if self.addr is None:
            self.addr, buf = buf[0], buf[1:]
        if not self.addr & 0x80:
            for b in buf:
                self.wreg((self.addr >> 1) & 0x3F, b)

    def read(self, n, fill=0):
        reg = (self.addr >> 1) & 0x3F
        if reg == _FIFODATA:
            return bytes(self.fifo.pop(0) if self.fifo else 0 for _ in range(n))
        if reg == _FIFOLEVEL:
            return bytes((len(self.fifo),))
        return bytes((self.reg.get(reg, 0),))

    def wreg(self, reg, v):
        if reg == _FIFODATA:
            self.fifo.append(v)
        elif reg == _FIFOLEVEL:
            if v & 0x80:
                self.fifo = bytearray()
        elif reg in (_COMIRQ, _DIVIRQ):
            self.reg[reg] = self.reg.get(reg, 0) & ~v
        elif reg == _COMMAND and v == 0x03:                  # CalcCRC over the FIFO
            c = crc_a(self.fifo)
            self.reg[_CRCRESULT_L], self.reg[_CRCRESULT_H] = c[0], c[1]
            self.reg[_DIVIRQ] = 0x04
        elif reg == _BITFRAMING and v & 0x80:                # StartSend
            frame = bytes(self.fifo)
            if len(frame) < 3 or crc_a(frame[:-2]) != frame[-2:]:
                self.bad_tx.append(frame.hex())
            reply = self.card(frame[:-2])
            if reply is None:
                self.fifo = bytearray()
                self.reg[_COMIRQ] = 0x01                     # TimerIRq
            else:
                self.fifo = bytearray(reply)
                self.reg[_COMIRQ] = 0x30                     # RxIRq | IdleIRq
        else:
            self.reg[reg] = v


def reader(path):
    """MFRC522 from path over a fresh Chip, with machine and the MicroPython time calls stubbed."""
    chip = Chip()

    class Pin:
        OUT = 1

        def __init__(self, *a, **kw):
            pass

        def __call__(self, v):
            chip.cs(v)

    sys.modules["machine"] = types.SimpleNamespace(Pin=Pin)
    sys.modules["time"] = types.SimpleNamespace(
        ticks_ms=lambda: int(time.monotonic() * 1000),
        ticks_diff=lambda a, b: a - b,
        sleep_ms=lambda ms: None)
    mod = types.ModuleType("mfrc522")
    try:
        with open(path) as f:
            exec(compile(f.read(), path, "exec"), mod.__dict__)
    finally:
        sys.modules["time"] = time
    return mod.MFRC522(chip, 44, hi=40_000_000), chip


def flip(b, i, mask):
    b = bytearray(b)
    b[i] ^= mask
    return bytes(b)


BLOCK = bytes(range(0x40, 0x50))
VER = bytes((0x00, 0x04, 0x04, 0x02, 0x01, 0x00, 0x11, 0x03))   # NTAG215

CASES = [
    # (label, method, args, frame the card answers, reply, expected result)
    ("READ, valid CRC", "read_block", (4,), b"\x30\x04", BLOCK + crc_a(BLOCK), BLOCK),
    ("READ, two flipped bits in a byte", "read_block", (4,), b"\x30\x04",
     flip(BLOCK + crc_a(BLOCK), 5, 0x03), None),
    ("READ, damaged CRC", "read_block", (4,), b"\x30\x04", BLOCK + flip(crc_a(BLOCK), 1, 0x60), None),
    ("READ, CRC byte-swapped", "read_block", (4,), b"\x30\x04", BLOCK + crc_a(BLOCK)[::-1], None),
    ("READ, no CRC", "read_block", (4,), b"\x30\x04", BLOCK, None),
    ("READ, no reply", "read_block", (4,), b"\x30\x04", None, None),
    ("GET_VERSION, valid CRC", "get_version", (), b"\x60", VER + crc_a(VER), VER),
    ("GET_VERSION, two flipped bits in a byte", "get_version", (), b"\x60",
     flip(VER + crc_a(VER), 6, 0x03), None),
    ("GET_VERSION, no CRC", "get_version", (), b"\x60", VER, None),
]


def main():
    assert crc_a(b"\x00\x00") == b"\xA0\x1E" and crc_a(b"\x12\x34") == b"\x26\xCF"   # Annex B
    path = sys.argv[1] if len(sys.argv) > 1 else os.path.join(ROOT, "src/traboda/mfrc522.py")
    r, chip = reader(path)
    bad = []
    for label, method, args, frame, reply, want in CASES:
        chip.card = lambda f, frame=frame, reply=reply: reply if f == frame else None
        got = getattr(r, method)(*args)
        got = None if got is None else bytes(got)
        if got != want:
            bad.append("%s: got %s, expected %s" % (
                label, None if got is None else got.hex(), None if want is None else want.hex()))
    if chip.bad_tx:
        bad.append("frames sent with a bad CRC_A: %s" % ", ".join(chip.bad_tx))
    if bad:
        print("mfrc522_crc: FAIL:\n  " + "\n  ".join(bad))
        sys.exit(1)
    print("mfrc522_crc: %d READ/GET_VERSION replies: ok" % len(CASES))


if __name__ == "__main__":
    main()
