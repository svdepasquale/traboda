"""What the Wi-Fi app shows, checked on its texts (MicroPython, run by tests/smoke.py).

  micropython tests/wifi_checks.py TMPDIR

The channel chart: a mesh puts several access points on the air under one name, and hidden
networks have none. The network list keeps one row per name, but on the chart and in
"Canale più libero" each access point takes up its channel.

The QR code of a saved network: the characters with a meaning in its text are escaped, an
open network has no password in it, and the longest name and password fit a code.
"""

import sys

ROOT = (sys.argv[0].rsplit("/", 1)[0] if "/" in sys.argv[0] else ".") + "/.."   # tests/..
sys.path.insert(0, ROOT + "/src")
sys.path.insert(0, ROOT + "/sim/fake")

import network  # noqa: E402

from traboda import board, gfx, net, paths, qr  # noqa: E402
from traboda.apps import wifi  # noqa: E402
from traboda.aw9523 import AW9523  # noqa: E402
from traboda.display import Display  # noqa: E402

paths.ROOT = sys.argv[1]
MESH = b"CampMesh"
CASES = (       # access points as (name, channel, rssi), free channel, total, counts by channel
    # the strongest AP of the mesh is on 6, four more fill 1: 11 is the free one
    (((MESH, 6, -41), (MESH, 1, -45), (MESH, 1, -50), (MESH, 1, -55), (MESH, 1, -58),
      (b"Altro", 11, -60)), 11, "6 punti di accesso", {1: 4, 6: 1, 11: 1}),
    # a hidden network is on the air as well
    (((b"", 1, -50), (b"Altro", 6, -60)), 11, "2 punti di accesso", {1: 1, 6: 1}),
    (((b"", 11, -50),), 1, "1 punto di accesso", {11: 1}),
)


def chart():
    """The texts the chart draws, as [(text, x, y), ...]."""
    drawn = []
    text = gfx.text

    def record(s, x, y, *args, **kwargs):
        drawn.append((s, x, y))
        w = text(s, x, y, *args, **kwargs)
        align = kwargs.get("align", 0)
        left = x - w if align < 0 else x - w // 2 if align else x
        assert left >= 0 and left + w <= 320, "%r runs off the screen" % s
        return w

    gfx.text = record
    try:
        wifi._draw_channels()
    finally:
        gfx.text = text
    return drawn


gfx.attach(Display(board.spi(), AW9523(board.i2c())).fb)
for aps, free, total, counts in CASES:
    network._NETS = tuple((name, bytes(6), ch, rssi) for name, ch, rssi in aps)
    wifi._scan = net.scan()
    names = {n for n, _, _ in aps if n}
    assert len(wifi._scan) == len(names), "the list has %d rows for %d names" % (
        len(wifi._scan), len(names))
    drawn = chart()
    texts = [t for t, _, _ in drawn]
    assert "Canale più libero: %d" % free in texts and total in texts, \
        "want channel %d and %r, got %r" % (free, total, texts)
    bars = [t for t, _, y in drawn if 70 < y < 160]         # the counts sit on the bars
    assert bars == [str(counts[ch]) for ch in sorted(counts)], "bars %r" % bars
print("wifi channels: %d scans ok" % len(CASES))

for name, password, want in (
        ("CasaMia", "segreta", "WIFI:T:WPA;S:CasaMia;P:segreta;;"),
        ("Bar", "", "WIFI:T:nopass;S:Bar;;"),
        ('Da "Pino": bar;', "a,b\\c;d", 'WIFI:T:WPA;S:Da \\"Pino\\"\\: bar\\;;P:a\\,b\\\\c\\;d;;')):
    got = wifi._qr_text(name, password)
    assert got == want, "QR text of %r: %r, want %r" % (name, got, want)
assert qr.choose(len(wifi._qr_text("n" * 32, "p" * 63).encode())), "the longest network has no code"
print("wifi qr text ok")
