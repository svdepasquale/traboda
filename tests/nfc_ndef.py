#!/usr/bin/env python3
"""NFC: what a write puts on an NTAG/Ultralight stays inside the tag's NDEF area.

  python3 tests/nfc_ndef.py [NFC_PY]

Past an NTAG/Ultralight's NDEF area are its config and lock pages, and page 3, the
capability container (CC), is one-time programmable, so a wrong size or TLV here can lock
a tag for good. It checks ul_capacity for every tag GET_VERSION names, with a blank CC, an
unread one, a CC below and above what GET_VERSION says and with neither; ndef_tlv's switch
to the 3-byte length at 255 bytes; round trips through ndef_message, ndef_end and
ndef_records, with 0xFE bytes inside TLVs; and write_flow against sim/fake's reader: on a
blank tag of each size a write puts the CC with the tag's real size on page 3; on a 48-byte
Ultralight EV1, blank or with a CC far above its size, a text whose TLV fills the 48 bytes
is written and one character more is refused before any page is written; and a formatted
tag keeps its CC.

For the archive it checks that a message is kept only when it was read whole, up to the 872
bytes of an NTAG216; that saved_message gives back the bytes the tag held, also from a dump
saved without them when its one URL or text record is UTF-8 and adds up, and nothing when it
does not add up; and that writing one to another tag asks first, stops at that tag's own
size, not the archived one's, never touches a tag that is not an NTAG/Ultralight or not the
one just read, and finds a page that did not take the write.

It prints one line, or the first rule broken, and exits 1. CPython only, no dependency;
NFC_PY defaults to src/traboda/apps/nfc.py, loaded with stub traboda modules.
"""

import asyncio
import os
import sys
import types

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "sim", "fake"))

import nfc_fake  # noqa: E402

BLANK = b"\x00\x00\x00\x00"

# (name, GET_VERSION product type, subtype, storage-size code, CC size byte from the
# datasheet: bytes of NDEF area / 8)
TAGS = (
    ("MF0UL11", 0x03, 0x01, 0x0B, 0x06),
    ("MF0UL21", 0x03, 0x01, 0x0E, 0x10),
    ("NTAG213", 0x04, 0x02, 0x0F, 0x12),
    ("NTAG215", 0x04, 0x02, 0x11, 0x3E),
    ("NTAG216", 0x04, 0x02, 0x13, 0x6D),
)


class Fail(Exception):
    pass


def check(cond, what):
    if not cond:
        raise Fail(what)


# -- nfc.py with stub traboda modules ------------------------------------------------------

class Stub(types.ModuleType):
    """A traboda module where every name is a no-op: drawing, colours, keys."""

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        return lambda *a, **k: None


SHOWN = {"text": "", "dialogs": [], "toasts": [], "answer": 0}


async def keyboard(sys_, title, text="", secret=False, max_len=64):
    text = SHOWN["text"]
    check(len(text) <= max_len, "the keyboard cannot type %d characters" % len(text))
    return text


async def dialog(sys_, title, message="", options=("OK",), accent=None):
    SHOWN["dialogs"].append(title)
    return SHOWN["answer"]                  # 0, the first option: "Scrivi" on the confirmation


async def toast(sys_, msg, ms=1200, color=None):
    SHOWN["toasts"].append(msg)


def load_nfc(path):
    pkg = types.ModuleType("traboda")
    pkg.__path__ = []
    apps = types.ModuleType("traboda.apps")
    apps.__path__ = []
    sys.modules["traboda"], sys.modules["traboda.apps"] = pkg, apps
    for name in ("buttons", "gfx", "icons", "paths", "settings", "ui", "mfrc522"):
        m = Stub("traboda." + name)
        sys.modules[m.__name__] = m
        setattr(pkg, name, m)
    pkg.mfrc522.AUTH_A = 0x60
    pkg.ui.keyboard, pkg.ui.dialog, pkg.ui.toast = keyboard, dialog, toast
    mod = types.ModuleType("traboda.apps.nfc")
    mod.__package__ = "traboda.apps"
    with open(path) as f:
        exec(compile(f.read(), path, "exec"), mod.__dict__)
    return mod


# -- the tag and the badge -----------------------------------------------------------------

def gv(product, subtype, code):
    """A GET_VERSION reply: NXP, the product type and storage-size code given."""
    return bytes((0x00, 0x04, product, subtype, 0x01, 0x00, code, 0x03))


class Tag(nfc_fake.FakeReader):
    """sim/fake's formatted NTAG215, or with version a tag of that GET_VERSION whose page 3
    is cc (blank by default) and whose user pages are zero. Page 3 is one-time
    programmable: a write ORs its bits in. Every page written is logged."""

    def __init__(self, version=None, cc=BLANK):
        super().__init__("ntag215")
        self.version_reply = version
        self.written = []
        if version is not None:
            self.pages = {p: v for p, v in self.pages.items() if p < 3}
            self.pages[3] = cc

    def get_version(self):
        return self.version_reply or super().get_version()

    def ul_write(self, page, data):
        data = bytes(data[:4])
        if page == 3:
            data = bytes(a | b for a, b in zip(self.pages[3], data))
        self.pages[page] = data
        self.written.append(page)
        return True


class Badge:
    """The parts of the system object read_card and write_flow use."""

    screen_on = True
    leds = None

    def __init__(self):
        self.power = types.SimpleNamespace(rfid=lambda on: None)

    def show(self, *a):
        pass

    async def sleep_ms(self, ms):
        pass


def read(nfc, tag):
    uid, sak = tag.select()
    return asyncio.run(nfc.read_card(Badge(), tag, uid, sak, tag.request()))


def write(nfc, tag, text):
    """Reads tag as the idle screen does, then runs write_flow as "Scrivi testo" does:
    the keyboard types text and the confirmation is answered Scrivi. Returns the info."""
    info = read(nfc, tag)
    tag.written.clear()
    SHOWN.update(text=text, dialogs=[], toasts=[])
    asyncio.run(nfc.write_flow(Badge(), tag, info, nfc.ndef_text, "Testo", ""))
    return info


def text_tlv(nfc, text):
    return nfc.ndef_tlv(nfc.ndef_text(text))


# -- checks --------------------------------------------------------------------------------

def capacity(nfc):
    for name, product, subtype, code, cc in TAGS:
        v = gv(product, subtype, code)
        got = nfc.ul_capacity(BLANK, v)
        check(got == cc * 8, "ul_capacity: a blank %s has %d bytes, not %d" % (name, got, cc * 8))
        got = nfc.ul_capacity(None, v)
        check(got == cc * 8, "ul_capacity: a %s with page 3 unread has %d bytes, not %d"
              % (name, got, cc * 8))
    for cc, v in ((None, None), (BLANK, None), (BLANK, b"\x00\x04")):
        got = nfc.ul_capacity(cc, v)
        check(got == 48, "ul_capacity: with neither CC nor GET_VERSION %d bytes, not 48" % got)
    ntag213, ntag215 = gv(0x04, 0x02, 0x0F), gv(0x04, 0x02, 0x11)
    got = nfc.ul_capacity(b"\xe1\x10\x06\x00", ntag215)
    check(got == 48, "ul_capacity: an NTAG215 whose CC says 48 bytes gets %d, not 48" % got)
    got = nfc.ul_capacity(b"\xe1\x10\xff\x00", ntag213)
    check(got == 144, "ul_capacity: an NTAG213 whose CC says 2040 bytes gets %d, not the "
          "144 GET_VERSION says" % got)
    got = nfc.ul_capacity(b"\xe1\x10\x12\x00", None)
    check(got == 144, "ul_capacity: a CC of 144 bytes without GET_VERSION gets %d" % got)
    got = nfc.ul_capacity(b"\xe1\x10\x3e\x00", gv(0x04, 0x02, 0x99))
    check(got == 496, "ul_capacity: a CC of 496 bytes, unknown GET_VERSION size, gets %d" % got)


def tlv(nfc):
    for n in (0, 1, 253, 254, 255, 256, 300):
        msg = bytes((0xFE - i) & 0xFF for i in range(n))      # 0xFE bytes inside the TLV
        t = nfc.ndef_tlv(msg)
        head = 2 if n < 0xFF else 4
        if n < 0xFF:
            check(t[:2] == bytes((0x03, n)), "ndef_tlv: %d bytes, header %s, not 03 %02X"
                  % (n, t[:2].hex(" "), n))
        else:
            check(t[:4] == bytes((0x03, 0xFF, n >> 8, n & 0xFF)),
                  "ndef_tlv: %d bytes, header %s, not the 3-byte length" % (n, t[:4].hex(" ")))
        check(t[head:head + n] == msg and t[head + n] == 0xFE,
              "ndef_tlv: %d bytes are not followed by the terminator" % n)
        pad = t[head + n + 1:]
        check(len(t) % 4 == 0 and len(pad) < 4 and not any(pad),
              "ndef_tlv: %d bytes are not padded with zeros to whole pages" % n)
        check(nfc.ndef_message(t) == msg, "ndef_message(ndef_tlv(m)) != m for %d bytes" % n)
        end = nfc.ndef_end(t)
        check(end == head + n,
              "ndef_end: a TLV of %d bytes ends at %r, not %d" % (n, end, head + n))
        for k in range(head - 1):
            check(nfc.ndef_end(t[:k + 1]) is None,
                  "ndef_end: %d bytes of a TLV header are taken for a whole one" % (k + 1))
    msg = nfc.ndef_text("Ciao")
    lock = b"\x00\x01\x03\xfe\xfe\xfe"                        # NULL, then a lock-control TLV
    area = lock + nfc.ndef_tlv(msg)
    check(nfc.ndef_message(area) == msg, "ndef_message does not skip a lock-control TLV")
    end = nfc.ndef_end(area)
    check(end == len(lock) + 2 + len(msg), "ndef_end: past a lock-control TLV holding 0xFE "
          "bytes it ends at %r, not %d" % (end, len(lock) + 2 + len(msg)))
    check(nfc.ndef_message(b"\x03\x00\xfe") == b"" and nfc.ndef_end(b"\x03\x00\xfe") == 2,
          "an empty NDEF TLV is not empty")
    check(nfc.ndef_end(b"\xfe") == 1, "ndef_end: a lone terminator does not end the area")
    check(nfc.ndef_message(bytes(48)) == b"" and nfc.ndef_end(bytes(48)) is None,
          "a zeroed user area holds an NDEF message")


def records(nfc):
    cases = (
        (nfc.ndef_text("Ciao þ"), ["Testo", "[it] Ciao þ"]),
        (nfc.ndef_text("x" * 251), ["Testo", "[it] " + "x" * 251]),     # length byte 0xFE
        (nfc.ndef_uri("https://www.romhackcamp.it/x"), ["URL", "https://www.romhackcamp.it/x"]),
        (nfc.ndef_uri("geo:45,9"), ["URL", "geo:45,9"]),
        (b"\xc1\x01\x00\x00\x01\x2c" + b"T" + b"\x02it" + b"y" * 297,   # not a short record
         ["Testo", "[it] " + "y" * 297]),
    )
    for msg, want in cases:
        recs = nfc.ndef_records(nfc.ndef_message(nfc.ndef_tlv(msg)))
        got = [nfc.describe_record(r) for r in recs]
        check(got == [want], "a %d-byte record reads back as %r" % (len(msg), got))
    check(nfc.ndef_uri("https://www.x.it")[4] == 0x02, "ndef_uri does not use the longest prefix")


def read_formatted(nfc):
    info = read(nfc, Tag())
    check(info["kind"] == "ntag" and info["size"] == 496,
          "sim/fake's NTAG215 reads as %s of %r bytes" % (info["kind"], info.get("size")))
    want = [["URL", "https://romhackcamp.it"], ["Testo", "[it] Ciao RHC!"]]
    check(info["records"] == want, "sim/fake's NTAG215 reads back %r" % info["records"])


def write_blank(nfc):
    for name, product, subtype, code, cc in TAGS:
        tag = Tag(gv(product, subtype, code))
        write(nfc, tag, "Ciao")
        data = text_tlv(nfc, "Ciao")
        check(not SHOWN["dialogs"][1:] and SHOWN["toasts"],
              "a write to a blank %s is not verified: %r" % (name, SHOWN["dialogs"][1:]))
        got = b"".join(tag.pages[4 + i] for i in range(len(data) // 4))
        check(got == data, "a blank %s holds %s, not the TLV" % (name, got.hex(" ")))
        want = bytes((0xE1, 0x10, cc, 0x00))
        check(tag.pages[3] == want, "a write to a blank %s puts the CC %s on page 3, not %s"
              % (name, tag.pages[3].hex(" "), want.hex(" ")))
        info = read(nfc, tag)
        check(info["size"] == cc * 8 and info["records"] == [["Testo", "[it] Ciao"]],
              "a blank %s once written reads back %r bytes, %r" % (name, info["size"],
                                                                   info["records"]))


def write_too_long(nfc):
    ul11 = gv(0x03, 0x01, 0x0B)
    fits, over = "a" * 38, "a" * 39
    check(len(text_tlv(nfc, fits)) == 48 and len(text_tlv(nfc, over)) == 52,
          "the texts no longer make TLVs of 48 and 52 bytes")
    for cc in (BLANK, b"\xe1\x10\xff\x00"):         # blank, and a CC far above the tag's size
        tag = Tag(ul11, cc)
        write(nfc, tag, fits)
        check(SHOWN["toasts"] and sorted(set(tag.written) - {3}) == list(range(4, 16)),
              "a 48-byte TLV on a 48-byte tag with CC %s writes pages %r"
              % (cc.hex(" "), tag.written))
        tag = Tag(ul11, cc)
        write(nfc, tag, over)
        check(not tag.written, "a 52-byte TLV on a 48-byte tag with CC %s writes pages %r"
              % (cc.hex(" "), tag.written))
        check("Troppo lungo" in SHOWN["dialogs"] and not SHOWN["toasts"],
              "a 52-byte TLV on a 48-byte tag is not refused: %r" % SHOWN["dialogs"])
        check(tag.pages[3] == cc, "a refused write changed page 3")


def write_formatted(nfc):
    tag = Tag()
    write(nfc, tag, "Ciao")
    check(SHOWN["toasts"], "a write to sim/fake's NTAG215 is not verified: %r" % SHOWN["dialogs"])
    check(3 not in tag.written and tag.pages[3] == b"\xe1\x10\x3e\x00",
          "a write to a formatted NTAG215 rewrites its CC")


# -- the archive -----------------------------------------------------------------------------

def mime(n):
    """A one-record MIME message of n payload bytes, some of them not UTF-8."""
    payload = bytes((i * 7) & 0xFF for i in range(n))
    if n < 256:
        return bytes((0xD2, 10, n)) + b"text/vcard" + payload
    return bytes((0xC2, 10)) + n.to_bytes(4, "big") + b"text/vcard" + payload


def filled(nfc, product, subtype, code, cc, msg):
    """A formatted tag of that type holding msg."""
    tag = Tag(gv(product, subtype, code), bytes((0xE1, 0x10, cc, 0x00)))
    data = nfc.ndef_tlv(msg)
    for i in range(0, len(data), 4):
        tag.pages[4 + i // 4] = data[i:i + 4]
    return tag


NTAG216, NTAG213, UL11 = TAGS[4][1:], TAGS[2][1:], TAGS[0][1:]


def archived(nfc):
    for msg in (mime(10), mime(300), mime(850), nfc.ndef_text("x" * 240)):
        info = read(nfc, filled(nfc, *NTAG216, msg))
        check(info["ndef"] == msg.hex().upper(), "a message of %d bytes is read as %d"
              % (len(msg), len(info["ndef"]) // 2))
        check(nfc.saved_message(info) == msg,
              "saved_message changes a message of %d bytes" % len(msg))
    check(read(nfc, Tag(gv(*NTAG216[:3])))["ndef"] == "", "a blank tag has a message")

    tag = filled(nfc, *NTAG216, mime(300))
    real = tag.read_block
    tag.read_block = lambda page: None if page > 40 else real(page)        # taken away
    info = read(nfc, tag)
    check(info["records"] and info["ndef"] == "" and nfc.saved_message(info) is None,
          "a message read in part can be written")
    tag = filled(nfc, *NTAG213, mime(130))
    tag.pages[4] = b"\x03\xff\x02\x00"                                    # 512 bytes in 144
    check(read(nfc, tag)["ndef"] == "", "a message longer than its tag is kept")


def old_dumps(nfc):
    """Dumps saved before the message was: the decoded records and the first 24 bytes."""
    def old(msg, limit=240):
        info = read(nfc, filled(nfc, *NTAG216, msg))
        del info["ndef"]
        part = nfc.ndef_message(nfc.ndef_tlv(msg)[:limit])
        info["records"] = [nfc.describe_record(r) for r in nfc.ndef_records(part)]
        return info

    url = nfc.ndef_uri("https://www.example.org/traboda?x=caffè")
    plain = b"\xd1\x01\x14\x55\x00https://example.org"
    for msg in (url, plain, nfc.ndef_uri("geo:45,9"), nfc.ndef_text("Ciao þ"),
                nfc.ndef_text("[a] b", "en-US"), nfc.ndef_text("x" * 220)):
        got = nfc.saved_message(old(msg))
        check(got == msg, "an old dump of %r gives %r" % (msg, got))
    utf16 = b"\xd1\x01\x07\x54\x82it" + "Hi".encode("utf-16-be")
    for what, msg in (("two records", mime(5).replace(b"\xd2", b"\x92", 1) + nfc.ndef_text("a")),
                      ("a vCard", mime(10)), ("a UTF-16 text", utf16),
                      ("a URL with a Latin-1 byte in the saved pages",
                       b"\xd1\x01\x0d\x55\x04caf\xe9.example"),
                      ("a text cut by the old 240-byte limit", nfc.ndef_text("x" * 250))):
        got = nfc.saved_message(old(msg))
        check(got is None, "an old dump of %s gives %r" % (what, got))
    for info in ({"kind": "classic", "sectors": [True]}, {"kind": "ntag", "records": []},
                 {"kind": "ntag", "records": [["URL", "https://example.org"]], "dump": []}):
        check(nfc.saved_message(info) is None, "%r gives a message" % info)


def overwrite(nfc, tag, msg, info=None, answer=0):
    """Puts msg on tag as the archive does, the question answered; returns the info."""
    info = info or read(nfc, tag)
    tag.written.clear()
    SHOWN.update(dialogs=[], toasts=[], answer=answer)
    asyncio.run(nfc._overwrite(Badge(), tag, info, msg, "..."))
    SHOWN["answer"] = 0
    return info


def write_archived(nfc):
    for name, product, subtype, code, cc in TAGS:
        size = cc * 8
        head = 2 if size < 0xFF else 4
        n = size - head - 1 - 13 - (3 if size - 16 > 255 else 0)            # the TLV fills it
        msg = mime(n)
        check(len(nfc.ndef_tlv(msg)) == size, "%s: the TLV has %d bytes, not %d"
              % (name, len(nfc.ndef_tlv(msg)), size))
        tag = Tag(gv(product, subtype, code))
        info = overwrite(nfc, tag, msg)
        check(SHOWN["dialogs"] == ["Conferma"] and SHOWN["toasts"],
              "%d bytes on a blank %s: %r" % (size, name, SHOWN["dialogs"]))
        check(sorted(set(tag.written)) == list(range(3, 4 + size // 4)),
              "%d bytes on a blank %s write pages %r" % (size, name, tag.written))
        check(read(nfc, tag)["ndef"] == msg.hex().upper() == info["ndef"],
              "a %s does not hold the message, or the dump saved next would not" % name)
        tag = Tag(gv(product, subtype, code))
        overwrite(nfc, tag, mime(n + 1))
        check(not tag.written and SHOWN["dialogs"] == ["Conferma", "Troppo lungo"],
              "one byte too many on a %s: %r, pages %r" % (name, SHOWN["dialogs"], tag.written))


def write_archived_refused(nfc):
    big = read(nfc, filled(nfc, *NTAG216, mime(300)))
    small = Tag(gv(*UL11[:3]))
    overwrite(nfc, small, nfc.saved_message(big))
    check(not small.written and "Troppo lungo" in SHOWN["dialogs"],
          "300 bytes from an NTAG216 on a 48-byte tag write pages %r" % small.written)
    small.uid = b"\x04" * 7
    overwrite(nfc, small, mime(5), info=big)
    check(not small.written and SHOWN["dialogs"] == ["Conferma", "Errore"],
          "a tag swapped after the question gets pages %r" % small.written)
    tag = Tag()
    overwrite(nfc, tag, mime(5), answer=1)
    check(not tag.written and SHOWN["dialogs"] == ["Conferma"], "Annulla writes %r" % tag.written)
    overwrite(nfc, tag, mime(5), answer=None)
    check(not tag.written, "back on the question writes %r" % tag.written)
    card = Tag()
    overwrite(nfc, card, mime(5), info={"kind": "classic", "uid": card.uid.hex()})
    check(not card.written and SHOWN["dialogs"] == ["Errore"], "a MIFARE card is written")

    tag = Tag(gv(*NTAG216[:3]))
    real = tag.ul_write
    tag.ul_write = lambda page, data: True if page == 90 else real(page, data)
    overwrite(nfc, tag, mime(500))
    check(SHOWN["dialogs"][-1:] == ["Errore"] and not SHOWN["toasts"],
          "a page that did not take the write, past 240 bytes, is not noticed")


CHECKS = (capacity, tlv, records, read_formatted, write_blank, write_too_long, write_formatted,
          archived, old_dumps, write_archived, write_archived_refused)


def main():
    path = sys.argv[1] if len(sys.argv) > 1 else os.path.join(ROOT, "src/traboda/apps/nfc.py")
    nfc = load_nfc(path)
    for fn in CHECKS:
        try:
            fn(nfc)
        except Fail as e:
            print("nfc_ndef: FAIL: %s" % e)
            sys.exit(1)
        except Exception as e:  # noqa: BLE001 - a crash in nfc.py is a failure too
            print("nfc_ndef: FAIL in %s: raised %r" % (fn.__name__, e))
            sys.exit(1)
    print("nfc_ndef: %d groups of checks, %d tag types: ok" % (len(CHECKS), len(TAGS)))


if __name__ == "__main__":
    main()
