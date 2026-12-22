"""The strings on the simulated screen, for the checks that read it: what was drawn since the
last gfx.clear(). A string painted over by a rectangle still counts."""

drawn = {}


def attach(gfx):
    clear, text, scaled = gfx.clear, gfx.text, gfx.text_scaled

    def _clear(*a, **k):
        drawn.clear()
        return clear(*a, **k)

    def _text(s, *a, **k):
        drawn[s] = True
        return text(s, *a, **k)

    def _scaled(s, *a, **k):
        drawn[s] = True
        return scaled(s, *a, **k)

    gfx.clear, gfx.text, gfx.text_scaled = _clear, _text, _scaled


def shows(part):
    """True when part is in one of the strings."""
    return any(part in s for s in drawn)
