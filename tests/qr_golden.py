#!/usr/bin/env python3
"""The QR encoder matches an independent one, module for module.

  python3 tests/qr_golden.py [QR_PY]

GOLDEN pins, for 26 texts at a forced version, level and mask (every version 1 to 6, every
level, every mask, empty texts, UTF-8, raw bytes and full symbols), the SHA-256 of the
matrix that Project Nayuki's qrcodegen 1.8.0 builds (rows of 0/1 bytes, 1 = dark). On
2026-12-11 the encoder also matched python-qrcode 8.2 in all 712 forced cases tried, and
segno 1.6.6 once segno's extra 0x00 after the terminator was copied (segno pads a byte-
aligned stream with a whole zero byte, which ISO/IEC 18004 7.4.10 does not ask for). The
mask chosen by penalty is the encoder's own: the libraries disagree with each other there.

It also checks the byte capacities against the standard's table, choose() at every
boundary, and that a text one byte too long raises ValueError. It prints one line, or
the cases that fail, and exits 1. CPython only, no dependency; QR_PY defaults to
src/traboda/qr.py.
"""

import hashlib
import os
import sys
import types

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
L, M, Q, H = range(4)

GOLDEN = (
    (b"https://badge.rom", 1, L, 3, "221a6026743b7e04"),
    (b"Ciao, sono Pip", 1, M, 0, "02a010f492a9a6b1"),
    (b"", 1, Q, 5, "63b6f3693abb8280"),
    (bytes(range(200, 207)), 1, H, 2, "866a4f17ff44a49d"),
    (b"01234567890123456789012345678901", 2, L, 6, "f76a6460f24ad6fe"),
    ("Ciao, sono Pippo! àèìò".encode(), 2, M, 3, "f4645c3914521c0e"),
    (b"", 2, Q, 0, "4c68accdd789c714"),
    (bytes(range(200, 214)), 2, H, 5, "d6e32b0251048ab1"),
    (b"https://badge.romhack.io", 3, L, 1, "8d58281606eb97c6"),
    (b"012345678901234567890123456789012345678901", 3, M, 6, "b92b62b333bf9fa0"),
    (b"", 3, Q, 3, "463e9f31bf9674e3"),
    (bytes(range(200, 224)), 3, H, 0, "1f08d2ce5ad9b1c4"),
    (b"https://badge.romhack.io", 4, L, 4, "d3473c5dd62f1db0"),
    ("Ciao, sono Pippo! àèìòù €".encode(), 4, M, 1, "7520e2d5f45efbed"),
    (b"0123456789012345678901234567890123456789012345", 4, Q, 6, "44c8fc144f9e3433"),
    (bytes(range(200, 234)), 4, H, 3, "9f7f9bf4f45d5dea"),
    (b"https://badge.romhack.io", 5, L, 7, "e4b4f485e89c9ab0"),
    ("Ciao, sono Pippo! àèìòù €".encode(), 5, M, 4, "84cb2726288ed12d"),
    (b"", 5, Q, 1, "d6b72a0600e8a34a"),
    (b"01234567890123456789012345678901234567890123", 5, H, 6, "ac714805450b12e6"),
    (b"https://badge.romhack.io", 6, L, 2, "e0282bed043d33b5"),
    ("Ciao, sono Pippo! àèìòù €".encode(), 6, M, 7, "403a75d8b11af33e"),
    (b"", 6, Q, 4, "048704278fb4dc9b"),
    (bytes(range(200, 256)), 6, H, 1, "d5653740cf9b501d"),
    ((b"0123456789" * 14)[:134], 6, L, 5, "daef0401c8053279"),
    ("à".encode() * 67, 6, L, 0, "82385345f3b1e415"),
)

# ISO/IEC 18004 Table 7, byte mode, versions 1 to 6, levels L M Q H
CAPACITY = ((17, 14, 11, 7), (32, 26, 20, 14), (53, 42, 32, 24), (78, 62, 46, 34),
            (106, 84, 60, 44), (134, 106, 74, 58))


def load(path):
    mod = types.ModuleType("qr")
    with open(path) as f:
        exec(compile(f.read(), path, "exec"), mod.__dict__)
    return mod


def digest(matrix):
    return hashlib.sha256(b"".join(bytes(r) for r in matrix)).hexdigest()[:16]


def main():
    path = sys.argv[1] if len(sys.argv) > 1 else os.path.join(ROOT, "src/traboda/qr.py")
    qr = load(path)
    bad = []
    for text, v, level, mask, want in GOLDEN:
        m = qr.encode(text, level=level, version=v, mask=mask)
        if len(m) != 17 + 4 * v or digest(m) != want:
            bad.append("%r at %d-%s mask %d: %s, want %s"
                       % (text[:24], v, "LMQH"[level], mask, digest(m), want))
    for v in range(1, 7):
        for level in range(4):
            cap = CAPACITY[v - 1][level]
            if qr.capacity(v, level) != cap:
                bad.append("capacity(%d, %s) %d, want %d" % (v, "LMQH"[level],
                                                            qr.capacity(v, level), cap))
                continue
            try:
                qr.encode(b"a" * (cap + 1), level=level, version=v, mask=0)
                bad.append("%d bytes at %d-%s did not raise" % (cap + 1, v, "LMQH"[level]))
            except ValueError:
                pass
    for n in range(0, 136):
        want = None
        for floor in (M, L):        # the docstring's rule: M if it fits in version 6, else L
            vs = [v for v in range(1, 7) if CAPACITY[v - 1][floor] >= n]
            if vs:
                v = vs[0]
                want = (v, max(lv for lv in range(floor, 4) if CAPACITY[v - 1][lv] >= n))
                break
        if qr.choose(n) != want:
            bad.append("choose(%d) %r, want %r" % (n, qr.choose(n), want))
    try:
        qr.encode("à" * 68)
        bad.append("encode() of 136 bytes did not raise ValueError")
    except ValueError:
        pass
    if bad:
        print("qr: %d case(s) fail" % len(bad))
        for b in bad:
            print("  - " + b)
        sys.exit(1)
    print("qr: %d golden matrices, capacities and version choice: ok" % len(GOLDEN))


if __name__ == "__main__":
    main()
