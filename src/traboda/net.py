"""Wi-Fi: joins the strongest saved network, keeps the clock on NTP, small HTTP helpers."""

import asyncio
import time

from . import settings

wlan = None
status = "off"          # off, scanning, connecting, connected, failed
ssid = None
last_sync = 0
access_points = []      # (rssi, channel) of every one the last scan() heard, hidden ones too
interrupted = False     # a scan ended a join: the Wi-Fi app has the service try again on leaving
_given_up = 0           # bumped by give_up(): what was joining before it stops
_radio = asyncio.Lock()     # one connection attempt at a time: they share the one WLAN
JOIN_MS = 15000             # a join that has not connected by then failed (the simulator shortens it)


def _wlan():
    global wlan
    if wlan is None:
        import network
        network.hostname("traboda")
        wlan = network.WLAN(network.WLAN.IF_STA)
    return wlan


def connected():
    return wlan is not None and wlan.isconnected()


def ip():
    return wlan.ipconfig("addr4")[0] if connected() else None


def rssi():
    try:
        return wlan.status("rssi") if connected() else None
    except Exception:  # noqa: BLE001 - not every build reports it
        return None


def give_up():
    """Ends the join under way, the auto_connect() it belongs to, and the retries MicroPython
    runs after a dropped link."""
    global status, _given_up
    _given_up += 1
    if wlan and wlan.active():     # a radio that is already off has nothing to disconnect
        wlan.disconnect()
    if status in ("connecting", "connected"):
        status = "failed"


def scan():
    """[(ssid, rssi, channel, secure), ...] strongest first: the strongest access point of
    each name, hidden networks skipped (access_points has them all). Ends a join under way:
    the radio refuses to scan then, and MicroPython hides that behind an empty list."""
    global access_points, interrupted
    w = _wlan()
    w.active(True)
    joining = not w.isconnected()
    if joining:
        if status in ("connecting", "connected"):       # connected: the link has dropped
            interrupted = True
        give_up()
    found = w.scan()
    if not found and joining:       # maybe the disconnect was still under way
        time.sleep_ms(100)
        found = w.scan()
    access_points = [(entry[3], entry[2]) for entry in found]
    seen = {}
    for entry in found:
        name = entry[0].decode("utf-8", "replace")
        if not name:
            continue
        rssi_ = entry[3]
        if name not in seen or seen[name][1] < rssi_:
            seen[name] = (name, rssi_, entry[2], entry[4] != 0)
    return sorted(seen.values(), key=lambda e: -e[1])


async def connect(name, password, timeout_ms=None):
    async with _radio:
        return await _join(name, password, timeout_ms)


async def _join(name, password, timeout_ms=None):
    global status, ssid
    timeout_ms = timeout_ms or JOIN_MS
    w = _wlan()
    w.active(True)
    w.disconnect()      # also stops the reconnect MicroPython keeps running after a drop
    status = "connecting"
    ssid = name
    try:
        w.connect(name, password)
    except OSError:     # e.g. "Wifi Internal State Error": the radio refused the config
        status = "failed"
        w.disconnect()
        raise
    mine = _given_up
    t0 = time.ticks_ms()
    while _given_up == mine:
        if w.isconnected():
            status = "connected"
            return True
        if time.ticks_diff(time.ticks_ms(), t0) > timeout_ms:
            status = "failed"
            w.disconnect()
            return False
        await asyncio.sleep_ms(200)
    return False            # give_up() has set the status and disconnected


async def auto_connect(use_scan=True):
    """Tries the saved networks (strongest first when use_scan, else most recent first,
    which avoids the ~2.5 s blocking scan). Returns True when connected."""
    global status
    nets = settings.get("wifi")
    if not nets:
        status = "off"
        return False
    saved = {n: p for n, p in nets}
    order = [n for n, _p in nets]
    if use_scan:
        status = "scanning"
        try:
            found = [e[0] for e in scan()]
        except OSError:
            status = "failed"
            return False
        order = [n for n in found if n in saved]
    mine = _given_up            # after scan(), which bumps it too
    for name in order:
        async with _radio:
            if _given_up != mine:
                return False
            if connected():             # another connect joined while this one waited
                return True
            if not settings.get("wifi_auto", True):     # switched off meanwhile
                break
            try:
                ok = await _join(name, saved[name])
            except OSError:             # a radio error fails this network, not the rest
                ok = False
            if ok:
                return True
    status = "failed"
    return False


def disable():
    global status
    give_up()
    if wlan and wlan.active():
        wlan.active(False)
    status = "off"


def sync_time():
    """Sets the RTC from NTP. Returns True on success."""
    global last_sync
    try:
        import ntptime
        ntptime.host = "pool.ntp.org"
        ntptime.settime()
        last_sync = time.time()
        return True
    except Exception:  # noqa: BLE001 - network errors of every kind
        return False


def remember(name, password):
    nets = [n for n in settings.get("wifi") if n[0] != name]
    nets.insert(0, [name, password])
    settings.set("wifi", nets[:8])


def forget(name):
    settings.set("wifi", [n for n in settings.get("wifi") if n[0] != name])


def get_json(url, timeout=10):
    """GET url and parse JSON (blocking; call from a screen that shows it is loading)."""
    import requests
    r = requests.get(url, timeout=timeout, headers={"User-Agent": "traboda-badge"})
    try:
        if r.status_code != 200:
            raise OSError("HTTP %d" % r.status_code)
        return r.json()
    finally:
        r.close()
