"""Fake Wi-Fi: a few networks; connecting to any of them succeeds after a moment."""

import time

STAT_IDLE = 1000
STAT_GOT_IP = 1010

_NETS = (
    (b"CasaMia", b"\x11\x22\x33\x44\x55\x66", 6, -48, 3, False),
    (b"Ospiti", b"\x11\x22\x33\x44\x55\x67", 1, -61, 3, False),
    (b"RomHackCamp", b"\x11\x22\x33\x44\x55\x68", 11, -70, 0, False),
    (b"Vodafone-WiFi", b"\x11\x22\x33\x44\x55\x69", 6, -79, 3, False),
    (b"iPhone di Marco", b"\x11\x22\x33\x44\x55\x6a", 1, -84, 3, False),
)
_hostname = "esp32"


def hostname(name=None):
    global _hostname
    if name is None:
        return _hostname
    _hostname = name


class WLAN:
    IF_STA = 0
    IF_AP = 1

    def __init__(self, iface=0):
        self._active = False
        self._ssid = None
        self._since = 0

    def active(self, v=None):
        if v is None:
            return self._active
        self._active = v
        if not v:
            self._ssid = None

    def scan(self):
        time.sleep_ms(300)
        return list(_NETS)

    def connect(self, ssid, key=None):
        self._ssid = ssid
        self._since = time.ticks_ms()

    def disconnect(self):
        if not self._active:
            raise OSError("Wifi Not Started")   # as the esp32 port does
        self._ssid = None

    def isconnected(self):
        return self._ssid is not None and time.ticks_diff(time.ticks_ms(), self._since) > 600

    def status(self, what=None):
        if what == "rssi":
            return -52
        return STAT_GOT_IP if self.isconnected() else STAT_IDLE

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
