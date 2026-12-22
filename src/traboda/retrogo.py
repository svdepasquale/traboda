"""What Retro-Go is made of, and which of its partitions hold a firmware image."""

# (partition label, name, what it runs)
PARTS = (
    ("launcher", "Launcher", "Il menu: scegli il gioco e l'emulatore"),
    ("retro-core", "Emulatori",
     "NES, SNES, Game Boy/Color, Lynx, PC Engine, Master System, Game Gear, Coleco, Game&Watch"),
    ("prboom-go", "Doom", "PrBoom: Doom e i WAD in /roms/doom"),
)


def installed():
    """Labels of the app partitions holding a firmware image (it starts with 0xE9): the
    partition table lists Retro-Go's three on every badge, flashed or erased."""
    try:
        import esp32
        found = esp32.Partition.find(esp32.Partition.TYPE_APP)
    except (ImportError, OSError):
        return []
    out = []
    head = bytearray(4)
    for p in found:
        try:
            p.readblocks(0, head)
        except AttributeError:              # the simulator's partitions hold no data
            head[0] = 0xE9
        except OSError:
            continue
        if head[0] == 0xE9:
            out.append(p.info()[4])
    return out
