"""The app registry: (module, title, icon). The launcher shows them in this order."""

import sys

APPS = (
    ("music", "Walkman", "cassette"),
    ("games", "Giochi", "games"),
    ("retro", "Retro-Go", "retro"),
    ("lights", "Luci", "lights"),
    ("clock", "Orologio", "clock"),
    ("badge", "Badge", "badge"),
    ("synth", "Synth", "synth"),
    ("nfc", "NFC", "nfc"),
    ("wifi", "Wi-Fi", "wifi"),
    ("ble", "Bluetooth", "bluetooth"),
    ("weather", "Meteo", "weather"),
    ("companion", "Companion", "home"),
    ("files", "File", "files"),
    ("settings", "Impostazioni", "settings"),
)


def unload(modname):
    """Drops a module that is done, so the memory of its globals can be freed. Its package
    refers to it as well as sys.modules."""
    sys.modules.pop(modname, None)
    package, _, name = modname.rpartition(".")
    package = sys.modules.get(package)
    if hasattr(package, name):
        delattr(package, name)
