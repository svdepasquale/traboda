"""QR codes (ISO/IEC 18004) for the screen: byte mode, versions 1 to 6, levels L M Q H.

encode(text) returns the matrix as a list of bytearray rows, 1 = dark, without the quiet
zone (4 light modules a side, the caller's to draw). Text is encoded as UTF-8 with no ECI
header, which phone readers take as UTF-8. Version 6 is the largest that still gives every
module 4 px with its quiet zone in the 204 px between the badge's status bar and footer:
at least level M when it fits there (106 bytes), else L (134), then the highest level
the chosen version holds. Pure Python, the same on CPython (tests/qr_golden.py).

The function patterns, the data placement and the format bits follow the structure of
Project Nayuki's QR Code generator (MIT License, Copyright (c) Project Nayuki;
https://www.nayuki.io/page/qr-code-generator-library); see THIRD_PARTY.md.
"""

MAX_VERSION = 6
L, M, Q, H = range(4)
_FORMAT_BITS = (1, 0, 3, 2)         # the two bits each level writes in the format info
# per version and level: EC codewords per block, then (blocks, data codewords) per group
_BLOCKS = (
    ((7, (1, 19)), (10, (1, 16)), (13, (1, 13)), (17, (1, 9))),
    ((10, (1, 34)), (16, (1, 28)), (22, (1, 22)), (28, (1, 16))),
    ((15, (1, 55)), (26, (1, 44)), (18, (2, 17)), (22, (2, 13))),
    ((20, (1, 80)), (18, (2, 32)), (26, (2, 24)), (16, (4, 9))),
    ((26, (1, 108)), (24, (2, 43)), (18, (2, 15), (2, 16)), (22, (2, 11), (2, 12))),
    ((18, (2, 68)), (16, (4, 27)), (24, (4, 19)), (28, (4, 15))),
)
_ALIGN = (None, 18, 22, 26, 30, 34)  # the one alignment pattern's centre, versions 2 to 6

# GF(256) with the QR polynomial x^8 + x^4 + x^3 + x^2 + 1
_EXP = bytearray(512)
_LOG = bytearray(256)
_v = 1
for _i in range(255):
    _EXP[_i] = _v
    _LOG[_v] = _i
    _v <<= 1
    if _v & 0x100:
        _v ^= 0x11D
for _i in range(255, 512):
    _EXP[_i] = _EXP[_i - 255]


def _mul(a, b):
    return _EXP[_LOG[a] + _LOG[b]] if a and b else 0


def _generator(n):
    """Coefficients of (x - a^0)(x - a^1)...(x - a^(n-1)), highest degree first."""
    g = bytearray([1])
    for i in range(n):
        nxt = bytearray(len(g) + 1)
        for j, c in enumerate(g):
            nxt[j] ^= c
            nxt[j + 1] ^= _mul(c, _EXP[i])
        g = nxt
    return g


def _ec(data, n):
    """The n Reed-Solomon check codewords of data."""
    g = _generator(n)
    rem = bytearray(n)
    for b in data:
        f = b ^ rem[0]
        rem[:-1] = rem[1:]
        rem[-1] = 0
        if f:
            for i in range(n):
                rem[i] ^= _mul(g[i + 1], f)
    return rem


def data_codewords(version, level):
    groups = _BLOCKS[version - 1][level][1:]
    return sum(b * d for b, d in groups)


def capacity(version, level):
    """Bytes of text that fit: 4 mode bits and 8 count bits come first."""
    return data_codewords(version, level) - 2


def choose(n):
    """(version, level) for n bytes, or None when even version 6 at level L is too small."""
    for floor in (M, L):
        for v in range(1, MAX_VERSION + 1):
            if capacity(v, floor) >= n:
                level = floor
                for up in (M, Q, H):
                    if up > level and capacity(v, up) >= n:
                        level = up
                return v, level
    return None


def _codewords(data, version, level):
    """Byte-mode bit stream, padded, split into blocks, with their EC, interleaved."""
    total = data_codewords(version, level)
    out = bytearray()
    acc = 0b0100                    # byte mode; then the 8-bit count (versions 1 to 9)
    for b in bytes([len(data)]) + data:
        acc = (acc << 8 | b) & 0xFFF            # 4 bits left over, then the new byte
        out.append(acc >> 4)
    out.append((acc & 0xF) << 4)    # the last 4 bits and the terminator; fits: capacity()
    pad = 0xEC
    while len(out) < total:
        out.append(pad)
        pad ^= 0xEC ^ 0x11
    n_ec = _BLOCKS[version - 1][level][0]
    blocks = []
    pos = 0
    for count, size in _BLOCKS[version - 1][level][1:]:
        for _ in range(count):
            blocks.append(out[pos:pos + size])
            pos += size
    ecs = [_ec(b, n_ec) for b in blocks]
    res = bytearray()
    for i in range(max(len(b) for b in blocks)):
        for b in blocks:
            if i < len(b):
                res.append(b[i])
    for i in range(n_ec):
        for e in ecs:
            res.append(e[i])
    return res


def _function_patterns(version):
    """(modules, reserved): the fixed patterns drawn, and the mask of modules data skips."""
    size = 17 + 4 * version
    mods = [bytearray(size) for _ in range(size)]
    fixed = [bytearray(size) for _ in range(size)]

    def put(x, y, dark):
        mods[y][x] = dark
        fixed[y][x] = 1

    for i in range(size):                       # timing patterns
        put(6, i, i % 2 == 0)
        put(i, 6, i % 2 == 0)
    for cx, cy in ((3, 3), (size - 4, 3), (3, size - 4)):     # finders and separators
        for dy in range(-4, 5):
            for dx in range(-4, 5):
                x, y = cx + dx, cy + dy
                if 0 <= x < size and 0 <= y < size:
                    d = max(abs(dx), abs(dy))
                    put(x, y, d != 2 and d != 4)
    c = _ALIGN[version - 1]
    if c:
        for dy in range(-2, 3):
            for dx in range(-2, 3):
                put(c + dx, c + dy, max(abs(dx), abs(dy)) != 1)
    for i in range(9):                          # format info areas, written later
        fixed[8][i] = fixed[i][8] = 1
    for i in range(8):
        fixed[8][size - 1 - i] = fixed[size - 1 - i][8] = 1
    put(8, size - 8, 1)                         # the dark module
    return mods, fixed


def _place(mods, fixed, cw):
    size = len(mods)
    i, n = 0, len(cw) * 8
    right = size - 1
    while right >= 1:
        if right == 6:
            right = 5
        up = (right + 1) & 2 == 0
        for vert in range(size):
            y = size - 1 - vert if up else vert
            for x in (right, right - 1):
                if not fixed[y][x]:
                    if i < n:
                        mods[y][x] = cw[i >> 3] >> (7 - (i & 7)) & 1
                        i += 1
        right -= 2


def _mask_bit(m, x, y):
    if m == 0:
        return (x + y) % 2 == 0
    if m == 1:
        return y % 2 == 0
    if m == 2:
        return x % 3 == 0
    if m == 3:
        return (x + y) % 3 == 0
    if m == 4:
        return (x // 3 + y // 2) % 2 == 0
    if m == 5:
        return x * y % 2 + x * y % 3 == 0
    if m == 6:
        return (x * y % 2 + x * y % 3) % 2 == 0
    return ((x + y) % 2 + x * y % 3) % 2 == 0


def _format(mods, level, mask):
    size = len(mods)
    data = _FORMAT_BITS[level] << 3 | mask
    rem = data << 10
    for i in range(14, 9, -1):
        if rem >> i & 1:
            rem ^= 0x537 << (i - 10)
    bits = (data << 10 | rem) ^ 0x5412
    for i in range(15):
        b = bits >> i & 1
        # around the top-left finder
        if i < 6:
            mods[i][8] = b
        elif i < 8:
            mods[i + 1][8] = b
        elif i == 8:
            mods[8][7] = b
        else:
            mods[8][14 - i] = b
        # split between the other two finders
        if i < 8:
            mods[8][size - 1 - i] = b
        else:
            mods[size - 15 + i][8] = b
    mods[size - 8][8] = 1


_FINDER_A = b"\x01\x00\x01\x01\x01\x00\x01\x00\x00\x00\x00"
_FINDER_B = b"\x00\x00\x00\x00\x01\x00\x01\x01\x01\x00\x01"


def penalty(mods):
    size = len(mods)
    score = 0
    cols = [bytes(mods[y][x] for y in range(size)) for x in range(size)]
    pad = b"\x00\x00\x00\x00"
    for line in [bytes(r) for r in mods] + cols:
        run, prev = 0, 2
        for v in line:
            if v == prev:
                run += 1
            else:
                if run >= 5:
                    score += run - 2
                run, prev = 1, v
        if run >= 5:
            score += run - 2
        padded = pad + line + pad             # the quiet zone counts as light
        for pat in (_FINDER_A, _FINDER_B):
            start = padded.find(pat)
            while start >= 0:
                score += 40
                start = padded.find(pat, start + 1)
    for y in range(size - 1):
        a, b = mods[y], mods[y + 1]
        for x in range(size - 1):
            v = a[x]
            if v == a[x + 1] == b[x] == b[x + 1]:
                score += 3
    dark = sum(sum(r) for r in mods)
    total = size * size
    score += 10 * (abs(dark * 20 - total * 10) // total)
    return score


_memo = None        # (bytes, matrix) of the last cached() text


def cached(text, make=True):
    """encode(text), remembered for the last text: on the badge encoding takes 0.3 s at
    version 2 to 0.8 s at version 6, drawing 15 to 35 ms. With make=False, None unless it
    is the text remembered. The memo lives as long as this module, past the app that
    asked (the core unloads apps, not their imports)."""
    global _memo
    data = text.encode() if isinstance(text, str) else bytes(text)
    if _memo is not None and _memo[0] == data:
        return _memo[1]
    if not make:
        return None
    m = encode(data)
    _memo = (data, m)
    return m


def encode(text, level=None, version=None, mask=None):
    """text (str or bytes) as a QR matrix. level, version and mask are for tests: by
    default the smallest version, the level choose() gives and the mask with the lowest
    penalty. Raises ValueError when the text does not fit."""
    data = text.encode() if isinstance(text, str) else bytes(text)
    if version is None or level is None:
        picked = choose(len(data))
        if picked is None:
            raise ValueError("%d byte: troppi per un QR" % len(data))
        version = version or picked[0]
        level = picked[1] if level is None else level
    if len(data) > capacity(version, level):
        raise ValueError("%d byte: troppi per la versione %d" % (len(data), version))
    base, fixed = _function_patterns(version)
    _place(base, fixed, _codewords(data, version, level))
    best = None
    for m in range(8) if mask is None else (mask,):
        mods = [bytearray(r) for r in base]
        for y in range(len(mods)):
            row, fx = mods[y], fixed[y]
            for x in range(len(row)):
                if not fx[x] and _mask_bit(m, x, y):
                    row[x] ^= 1
        _format(mods, level, m)
        if mask is not None:
            return mods
        p = penalty(mods)
        if best is None or p < best[0]:
            best = (p, mods)
    return best[1]
