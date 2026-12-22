"""Fake Wi-Fi: a few networks, each with its own key. A join succeeds after a moment
when the key matches; with a wrong key, or on a network out of reach, it never does, and
status() says why, as the esp32 port reports it.

KEYS maps each name to its key: "" for an open network, None for one no key can join (out
of reach). Keys are short so a scenario types them in a few taps: the on-screen keyboard
opens with "q" under the cursor and "w" right of it. The simulator's wifikey: step changes
a key mid-run.
"""

import time

STAT_IDLE = 1000
STAT_CONNECTING = 1001
STAT_GOT_IP = 1010
STAT_NO_AP_FOUND = 201
STAT_WRONG_PASSWORD = 202

_NETS = (       # name, bssid, channel, rssi; the auth mode comes from KEYS
    (b"CasaMia", b"\x11\x22\x33\x44\x55\x66", 6, -48),
    (b"Ospiti", b"\x11\x22\x33\x44\x55\x67", 1, -61),
    (b"RomHackCamp", b"\x11\x22\x33\x44\x55\x68", 11, -70),
    (b"Vodafone-WiFi", b"\x11\x22\x33\x44\x55\x69", 6, -79),
    (b"iPhone di Marco", b"\x11\x22\x33\x44\x55\x6a", 1, -84),
    (b"WiFi-Stazione", b"\x11\x22\x33\x44\x55\x6b", 11, -88),
    (b"CasaMia", b"\x11\x22\x33\x44\x55\x6c", 1, -58),       # a second access point: a mesh
    (b"", b"\x11\x22\x33\x44\x55\x6d", 1, -66),               # hidden
)
KEYS = {
    "CasaMia": "q",
    "Ospiti": "qw",
    "RomHackCamp": "",
    "Vodafone-WiFi": None,          # protected and out of reach
    "iPhone di Marco": "q",
    "WiFi-Stazione": None,          # open, but out of reach
}
_OPEN = ("RomHackCamp", "WiFi-Stazione")    # out of reach ones keep their scanned auth mode
_hostname = "esp32"


def hostname(name=None):
    global _hostname
    if name is None:
        return _hostname
    _hostname = name


def _auth(name):
    """The scanned auth mode: 0 open, 3 WPA2-PSK."""
    key = KEYS.get(name)
    if key is None:
        return 0 if name in _OPEN else 3
    return 0 if key == "" else 3


class WLAN:
    IF_STA = 0
    IF_AP = 1

    def __init__(self, iface=0):
        self._active = False
        self._ssid = None
        self._since = 0
        self._ok = False            # the key given to connect() matches
        self._why = STAT_IDLE       # what status() reports once a join has failed

    def active(self, v=None):
        if v is None:
            return self._active
        self._active = v
        if not v:
            self._ssid = None

    def scan(self):
        time.sleep_ms(300)
        if self._ssid is not None and not self.isconnected():
            return []       # the radio refuses to scan while it joins; the port hides the error
        return [n + (_auth(n[0].decode()), False) for n in _NETS]

    def connect(self, ssid, key=None):
        want = KEYS.get(ssid)
        self._ssid = ssid
        self._since = time.ticks_ms()
        self._ok = want is not None and (key or "") == want
        self._why = STAT_NO_AP_FOUND if want is None else STAT_WRONG_PASSWORD

    def disconnect(self):
        if not self._active:
            raise OSError("Wifi Not Started")   # as the esp32 port does
        self._ssid = None

    def _elapsed(self):
        return time.ticks_diff(time.ticks_ms(), self._since)

    def isconnected(self):
        return self._ssid is not None and self._ok and self._elapsed() > 600

    def status(self, what=None):
        if what == "rssi":
            return -52
        if self.isconnected():
            return STAT_GOT_IP
        if self._ssid is None:
            return STAT_IDLE
        return STAT_CONNECTING if self._ok or self._elapsed() < 1000 else self._why

    def ipconfig(self, *a, **k):
        if a and a[0] == "addr4":
            return ("192.0.2.42", "255.255.255.0")
        return None

    def config(self, *a, **k):
        if a and a[0] == "mac":
            return b"\x02\x00\x00\x00\x00\x01"
        if a and a[0] == "essid":
            return self._ssid or ""
        return None
