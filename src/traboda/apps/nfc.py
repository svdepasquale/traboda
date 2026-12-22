"""NFC: read a card held to the reader, show what it is, dump NDEF / sectors, write
NTAG/Ultralight tags and keep an archive of dumps on the badge, whose NDEF messages can be
written to another tag.

The reader lives on the display's SPI bus and is held in power-down (power.rfid) except
while the idle screen polls and while a write runs. The idle screen polls a few times a
second, yielding between polls so the UI stays live and back works; it parks the reader
while the screen sleeps and before it opens the result screen or the archive, so neither
a dark badge nor one left on another screen keeps the RF field up. READER_FACTORY lets
the simulator inject a fake reader.
"""

import asyncio

from .. import buttons as B
from .. import gfx, icons, paths, settings, ui
from ..mfrc522 import AUTH_A

TITLE = "NFC"
ICON = "nfc"
MEDIA_KEYS = False

READER_FACTORY = None          # sim/tests may set this to a callable(sys) -> reader

_KEYS = (b"\xff\xff\xff\xff\xff\xff", b"\xa0\xa1\xa2\xa3\xa4\xa5",
         b"\xd3\xf7\xd3\xf7\xd3\xf7", b"\x00\x00\x00\x00\x00\x00")

# NFC Forum URI identifier codes (index = first payload byte of a URI record)
URI_PREFIXES = (
    "", "http://www.", "https://www.", "http://", "https://", "tel:", "mailto:",
    "ftp://anonymous:anonymous@", "ftp://ftp.", "ftps://", "sftp://", "smb://", "nfs://",
    "ftp://", "dav://", "news:", "telnet://", "imap:", "rtsp://", "urn:", "pop:", "sip:",
    "sips:", "tftp:", "btspp://", "btl2cap://", "btgoep://", "tcpobex://", "irdaobex://",
    "file://", "urn:epc:id:", "urn:epc:tag:", "urn:epc:pat:", "urn:epc:raw:", "urn:epc:",
    "urn:nfc:",
)


# -- reader --------------------------------------------------------------------------------

def _open_reader(sys):
    if READER_FACTORY is not None:
        return READER_FACTORY(sys)
    import sys as _sys
    if _sys.platform != "esp32":
        import os
        kind = os.getenv("TRABODA_NFC_FAKE")
        if kind:
            import nfc_fake
            return nfc_fake.FakeReader(kind)
    from .. import board
    from ..mfrc522 import MFRC522
    reader = MFRC522(board.spi(), board.RFID_CS)
    reader.init()
    return reader


def _park(sys):
    """Hard power-down of the reader: RF field off until power.rfid(True) and init()."""
    try:
        sys.power.rfid(False)
    except Exception:  # noqa: BLE001 - powering the reader is best effort
        pass


def _poll(reader):
    """One detection cycle. Returns (uid, sak, atqa); uid is None when unreadable, and
    the whole result is None when no card answers."""
    atqa = reader.request()
    if atqa is None:
        return None
    res = reader.select()
    if res is None:
        return (None, 0, atqa)
    return (res[0], res[1], atqa)


def _beep_flash(sys):
    if settings.get("clicks"):
        try:
            sys.audio.melody(((1568, 50), (2093, 80)), 0.2)
        except Exception:  # noqa: BLE001 - sound is a nicety
            pass
    if sys.leds and settings.get("leds_on"):
        sys.leds.flash((45, 226, 230), 500, 120)


# -- NDEF ----------------------------------------------------------------------------------

def _hex(data, sep):
    if not data:
        return ""
    return sep.join("%02X" % x for x in data)


def _spaced(h):
    return " ".join(h[i:i + 2] for i in range(0, len(h), 2))


def _dec(data):
    try:
        return bytes(data).decode("utf-8")
    except Exception:  # noqa: BLE001 - show raw-ish on bad encodings
        return "".join(chr(c) if 32 <= c < 127 else "." for c in data)


def ndef_message(user):
    """The NDEF message bytes inside a TLV area, or b"" when there is none."""
    i = 0
    n = len(user)
    while i < n:
        t = user[i]
        if t == 0x00:
            i += 1
            continue
        if t == 0xFE or i + 1 >= n:
            break
        length = user[i + 1]
        j = i + 2
        if length == 0xFF:
            if i + 3 >= n:
                break
            length = user[i + 2] << 8 | user[i + 3]
            j = i + 4
        if t == 0x03:
            return bytes(user[j:j + length])
        i = j + length
    return b""


def ndef_end(user):
    """Length of a TLV area up to the end of its NDEF message (or the terminator), or None
    while user is too short to tell. A 0xFE inside a TLV's data is not the end."""
    i = 0
    n = len(user)
    while i < n:
        t = user[i]
        if t == 0x00:
            i += 1
            continue
        if t == 0xFE:
            return i + 1
        if i + 1 >= n:
            return None
        length = user[i + 1]
        j = i + 2
        if length == 0xFF:
            if i + 3 >= n:
                return None
            length = user[i + 2] << 8 | user[i + 3]
            j = i + 4
        if t == 0x03:
            return j + length
        i = j + length
    return None


def ndef_records(msg):
    """[(tnf, type_bytes, payload_bytes), ...] parsed from an NDEF message."""
    recs = []
    i = 0
    n = len(msg)
    while i < n:
        hdr = msg[i]
        i += 1
        if i >= n:
            break
        tlen = msg[i]
        i += 1
        if hdr & 0x10:                       # short record
            if i >= n:
                break
            plen = msg[i]
            i += 1
        else:
            if i + 3 >= n:
                break
            plen = msg[i] << 24 | msg[i + 1] << 16 | msg[i + 2] << 8 | msg[i + 3]
            i += 4
        ilen = 0
        if hdr & 0x08:                       # ID present
            if i >= n:
                break
            ilen = msg[i]
            i += 1
        rtype = bytes(msg[i:i + tlen])
        i += tlen + ilen
        payload = bytes(msg[i:i + plen])
        i += plen
        recs.append((hdr & 0x07, rtype, payload))
        if hdr & 0x40:                       # message end
            break
    return recs


def describe_record(rec):
    tnf, rtype, payload = rec
    if tnf == 1 and rtype == b"U" and payload:
        p = payload[0]
        pre = URI_PREFIXES[p] if p < len(URI_PREFIXES) else ""
        return ["URL", pre + _dec(payload[1:])]
    if tnf == 1 and rtype == b"T" and payload:
        st = payload[0]
        llen = st & 0x3F
        lang = _dec(payload[1:1 + llen])
        txt = "(UTF-16)" if st & 0x80 else _dec(payload[1 + llen:])
        return ["Testo", "[" + lang + "] " + txt]
    label = _dec(rtype) if rtype else "?"
    return [label or "?", _dec(payload)]


def _record(rtype, payload):
    return bytes((0xD1, len(rtype), len(payload))) + rtype + payload   # MB|ME|SR, TNF=1


def ndef_uri(url):
    code = 0
    best = 0
    for i in range(1, len(URI_PREFIXES)):
        pre = URI_PREFIXES[i]
        if pre and url.startswith(pre) and len(pre) > best:
            code = i
            best = len(pre)
    return _record(b"U", bytes((code,)) + url[best:].encode("utf-8"))


def ndef_text(text, lang="it"):
    lb = lang.encode("ascii")
    return _record(b"T", bytes((len(lb) & 0x3F,)) + lb + text.encode("utf-8"))


def ndef_tlv(msg):
    if len(msg) < 0xFF:
        tlv = bytes((0x03, len(msg))) + msg + b"\xfe"
    else:
        tlv = bytes((0x03, 0xFF, len(msg) >> 8, len(msg) & 0xFF)) + msg + b"\xfe"
    return tlv + bytes((4 - len(tlv) % 4) % 4)


# -- type + reading ------------------------------------------------------------------------

# GET_VERSION storage-size code (byte 6) -> bytes of user memory the NDEF area may use:
# Ultralight EV1 MF0UL11 / MF0UL21, NTAG213 / 215 / 216. The CC size byte is this / 8.
UL_SIZES = {0x0B: 48, 0x0E: 128, 0x0F: 144, 0x11: 496, 0x13: 872}


def ul_capacity(cc, gv):
    """User memory of an NTAG/Ultralight in bytes. cc: page 3 (None when unread), gv: the
    GET_VERSION reply (None without one). The CC when it is set, never above what
    GET_VERSION says; with neither, 48 (a plain Ultralight, the smallest)."""
    known = UL_SIZES.get(gv[6]) if gv and len(gv) >= 7 else None
    if cc and cc[0] == 0xE1:
        size = cc[2] * 8
        return min(size, known) if known else size
    return known or 48

def guess_type(sak, gv):
    if sak & 0x20:
        return "ISO 14443-4", "carta bancaria o trasporti", "isodep"
    if sak == 0x00:
        if gv and len(gv) >= 7 and gv[2] == 0x04:
            name = {0x0F: "NTAG213", 0x11: "NTAG215", 0x13: "NTAG216"}.get(gv[6], "NTAG")
            return name, "tag NFC riscrivibile", "ntag"
        if gv and len(gv) >= 3 and gv[2] == 0x03:
            return "Ultralight EV1", "tag NFC riscrivibile", "ul"
        return "Ultralight", "tag NFC riscrivibile", "ul"
    if sak == 0x09:
        return "MIFARE Mini", "tessera MIFARE", "classic"
    if sak == 0x08:
        return "MIFARE Classic 1K", "tessera MIFARE", "classic"
    if sak == 0x18:
        return "MIFARE Classic 4K", "tessera MIFARE", "classic"
    if sak in (0x10, 0x11):
        return "MIFARE Plus", "tessera MIFARE", "classic"
    return "Sconosciuta", "tipo non riconosciuto", "unknown"


# MIFARE sectors by SAK: Mini, Plus 2K, Plus 4K, Classic 4K; every other kind has 16
_SECTORS = {0x09: 5, 0x10: 32, 0x11: 40, 0x18: 40}


def _trailer(sector):
    """The block with a sector's keys, its last: 4 blocks a sector, 16 from sector 32 on."""
    return sector * 4 + 3 if sector < 32 else 128 + (sector - 32) * 16 + 15


def _dump_rows(raw, start, count):
    rows = []
    for p in range(start, start + count):
        off = p * 4
        if off + 4 > len(raw):
            break
        rows.append("P%02d %s" % (p, _hex(raw[off:off + 4], " ")))
    return rows


async def _read_ntag(sys, reader):
    raw = bytearray()
    head = reader.read_block(0)
    if head is None:
        return raw, 0
    raw += head
    cc = raw[12:16]
    size = cc[2] * 8 if cc[0] == 0xE1 else 48
    limit = min(16 + size, 256)        # enough to see what is there without a message
    page = 4
    while len(raw) < limit:
        block = reader.read_block(page)
        if block is None:
            break
        raw += block
        page += 4
        end = ndef_end(raw[16:])
        if end is not None:
            limit = 16 + min(end, size)    # a message is read to its end, however long
        await sys.sleep_ms(2)
    return raw, size


async def _read_classic(sys, reader, uid, count):
    ui.header(sys, "MIFARE", "nfc")
    gfx.text("Lettura settori", 160, 92, ui.CYAN, "title", align=1)
    ui.footer([("B", "Indietro")])
    sys.show()
    reader.halt()                      # the card is ACTIVE from _poll: halt so WUPA can re-select
    opened = []
    key0 = None
    for sector in range(count):
        found = None
        for key in _KEYS:
            if reader.request() is None or reader.select() is None:
                break
            if reader.auth(AUTH_A, _trailer(sector), key, uid):
                found = key
                reader.halt()          # HLTA (encrypted while crypto is on) drops the card to HALT
                break
            reader.halt()
            await asyncio.sleep_ms(0)  # yield: a wrong-key auth waits the chip's ~15 ms timer
        opened.append(found is not None)
        if sector == 0 and found is not None:
            key0 = found
        gfx.bar(40, 140, 240, 14, (sector + 1) / count, ui.ACCENT, ui.PANEL, 4)
        sys.show(140, 154)
        await sys.sleep_ms(1)
    block0 = None
    if key0 is not None and reader.request() and reader.select():
        if reader.auth(AUTH_A, 0, key0, uid):
            block0 = reader.read_block(0)
            reader.halt()
    return opened, block0


async def read_card(sys, reader, uid, sak, atqa):
    gv = reader.get_version() if sak == 0x00 else None
    title, desc, kind = guess_type(sak, gv)
    info = {"uid": _hex(uid, ""), "sak": sak, "atqa": atqa[0] | atqa[1] << 8,
            "title": title, "desc": desc, "kind": kind}
    if gv:
        info["ver"] = _hex(gv, "")
    if kind in ("ntag", "ul"):
        _draw_loading(sys, "Lettura dati")
        reader.halt()                  # GET_VERSION leaves the tag ACTIVE or muted: re-activate
        reader.request()
        reader.select()
        raw, size = await _read_ntag(sys, reader)
        msg = ndef_message(raw[16:])
        end = ndef_end(raw[16:])
        info["size"] = size
        info["records"] = [describe_record(r) for r in ndef_records(msg)]
        info["ndef"] = _hex(msg, "") if end is not None and 16 + end <= len(raw) else ""
        info["dump"] = _dump_rows(raw, 4, 6)
    elif kind == "classic":
        opened, block0 = await _read_classic(sys, reader, uid, _SECTORS.get(sak, 16))
        info["sectors"] = opened
        info["block0"] = _hex(block0, "") if block0 else None
    return info


# -- drawing -------------------------------------------------------------------------------

def _draw_loading(sys, msg):
    ui.header(sys, "NFC", "nfc")
    gfx.text(msg, 160, 110, ui.CYAN, "title", align=1)
    ui.footer([("B", "Indietro")])
    sys.show()


def draw_body(sys, info):
    kind = info.get("kind", "unknown")
    gfx.text(gfx.ellipsize(info.get("desc", ""), 300), 10, 54, ui.DIM)
    gfx.text("UID", 10, 72, ui.DIM)
    gfx.text(gfx.ellipsize(_spaced(info.get("uid", "")), 264), 46, 72, ui.CYAN)
    gfx.text("SAK 0x%02X    ATQA 0x%04X" % (info.get("sak", 0), info.get("atqa", 0)),
             10, 94, ui.DIM, "small")
    gfx.hline(10, 108, 300, ui.LINE)
    if kind in ("ntag", "ul"):
        _draw_ndef(info)
    elif kind == "classic":
        _draw_classic(info)
    else:
        y = 122
        for ln in gfx.wrap("Questo tipo non espone dati leggibili dal badge.", 300)[:4]:
            gfx.text(ln, 10, y, ui.DIM)
            y += 16


def _draw_ndef(info):
    gfx.text("NDEF", 10, 114, ui.ACCENT, "small")
    if info.get("size"):
        gfx.text("%d byte" % info["size"], 310, 114, ui.DIM, "small", align=-1)
    recs = info.get("records") or []
    if not recs:
        gfx.text("Nessun record NDEF", 10, 130, ui.DIM)
        y = 150
        for row in info.get("dump", [])[:4]:
            gfx.text(row, 10, y, ui.DIM, "small")
            y += 12
        return
    y = 128
    for idx in range(len(recs)):
        if y > 196:
            gfx.text("...", 10, y, ui.DIM, "small")
            break
        label, value = recs[idx][0], recs[idx][1]
        gfx.text(label, 10, y, ui.YELLOW, "small")
        yy = y + 12
        for ln in gfx.wrap(value, 300)[:2 if idx == 0 else 1]:
            gfx.text(ln, 10, yy, ui.TEXT)
            yy += 16
        y = yy + 4


def _draw_classic(info):
    opened = info.get("sectors") or []
    n_open = 0
    for o in opened:
        if o:
            n_open += 1
    gfx.text("Settori aperti %d/%d" % (n_open, len(opened)), 10, 114, ui.ACCENT, "small")
    # cells: how many in a row, their pitch, the gap between them, the number's offset
    cols, cw, ch, gap, dy = (8, 36, 24, 4, 3) if len(opened) <= 16 else (16, 18, 17, 2, 1)
    for i in range(len(opened)):
        cx = 12 + (i % cols) * cw
        cy = 128 + (i // cols) * ch
        gfx.round_rect(cx, cy, cw - gap, ch - gap, gap, ui.GREEN if opened[i] else ui.PANEL2)
        gfx.text("%d" % i, cx + (cw - gap) // 2, cy + dy, ui.BLACK if opened[i] else ui.DIM,
                 "small", align=1)
    block0 = info.get("block0")
    if block0:
        gfx.text("Blocco 0 (produttore)", 10, 182, ui.DIM, "small")
        gfx.text(_spaced(block0), 10, 196, ui.TEXT, "small")
    else:
        gfx.text("Blocco 0 non leggibile", 10, 182, ui.DIM, "small")


# -- idle screen ---------------------------------------------------------------------------

def _draw_idle_static(sys, reader, writing):
    ui.header(sys, "NFC", "nfc")
    gfx.text("Tag da scrivere" if writing else "Avvicina una tessera", 160, 162, ui.TEXT,
             "title", align=1)
    sub = "appoggialo sul logo Cyber Saiyan" if writing else "appoggiala sul logo Cyber Saiyan"
    if reader is None:
        sub = "lettore non disponibile"
    gfx.text(sub, 160, 192, ui.DIM, align=1)
    ui.footer([("B", "Indietro")] if writing else [("A", "Archivio"), ("B", "Indietro")])


def _draw_ring(sys, frame):
    gfx.fill_rect(0, 46, 320, 110, ui.BG)   # leaves the header accent bar (y 44-45) intact
    cx, cy = 160, 100
    for i in range(3):
        r = 22 + ((frame * 2 + i * 10) % 30)
        gfx.circle(cx, cy, r, ui.CYAN if r < 40 else ui.LINE)
    icons.draw(gfx.fb, "nfc", cx - 24, cy - 24, 3)
    sys.show(46, 156)


async def _idle_loop(sys, reader, msg=None):
    """The idle screen, until back. With msg, an archived NDEF message, the next tag held to
    the reader is the one to write it to: it is read, asked about, and the loop ends. The
    reader may be left on."""
    last_uid = None
    empty = 0
    frame = 0
    full = True
    powered = reader is not None and msg is None    # parked when the archive opened
    slept = False
    while True:
        if not sys.screen_on:               # screen asleep: drop the RF field, stop polling
            if powered:
                _park(sys)
                powered = False
            slept = True
            ev = await sys.event(timeout_ms=500)
            if ev is not None and sys.is_back(ev):
                return
            full = True                     # redraw once the screen comes back
            continue
        if reader is not None and not powered:   # back from sleep or another screen
            try:
                sys.power.rfid(True)
                reader.init()
                powered = True
            except Exception:  # noqa: BLE001
                powered = False
            if slept:                       # a card held through a sleep is read again;
                last_uid = None             # one left on the reader after its result
                empty = 0                   # screen is not
                slept = False
        if full:
            _draw_idle_static(sys, reader, msg is not None)
            sys.show()
            full = False
        _draw_ring(sys, frame)
        frame += 1
        if reader is not None and powered:
            card = _poll(reader)
            if card is None:
                empty += 1
                if empty >= 3:
                    last_uid = None
            elif card[0] is not None:
                uid, sak, atqa = card
                empty = 0
                if uid == last_uid:
                    reader.halt()
                else:
                    _beep_flash(sys)
                    info = await read_card(sys, reader, uid, sak, atqa)
                    reader.halt()
                    _park(sys)
                    powered = False
                    if msg is not None:
                        await _overwrite(sys, reader, info, msg, _summary(msg))
                        return
                    if await result_screen(sys, reader, info):
                        return
                    last_uid = uid
                    full = True
                    continue
        ev = await sys.event(timeout_ms=130)
        if ev is None:
            continue
        k, knd = B.key(ev), B.kind(ev)
        if knd == sys.REDRAW:
            full = True
        elif sys.is_back(ev):
            return
        elif k == B.A and knd == B.CLICK and msg is None:
            if powered:
                _park(sys)
                powered = False
            if await archive(sys, reader):
                return
            full = True


# -- result + actions ----------------------------------------------------------------------

async def result_screen(sys, reader, info):
    """Returns True when HOME asked to leave the app, else None (one level back)."""
    writable = info["kind"] in ("ntag", "ul")
    while True:
        ui.header(sys, info["title"], "nfc")
        draw_body(sys, info)
        ui.footer([("A", "Azioni"), ("B", "Indietro")])
        sys.show()
        ev = await sys.event()
        if ev is None:
            continue
        k, knd = B.key(ev), B.kind(ev)
        if knd == sys.REDRAW:
            continue
        if sys.is_back(ev):
            return knd == sys.HOME
        if k == B.A and knd == B.CLICK:
            if await _actions(sys, reader, info, writable):
                return True


async def _actions(sys, reader, info, writable):
    items = [ui.Item("Salva su badge", None, "files", tag="save")]
    if writable:
        items.append(ui.Item("Scrivi URL", None, "nfc", tag="url"))
        items.append(ui.Item("Scrivi testo", None, "nfc", tag="text"))
    items.append(ui.Item("Apri archivio", None, "files", tag="arch"))
    it = await ui.menu(sys, "Azioni", items, icon="settings",
                       hints=[("A", "Scegli"), ("B", "Indietro")], accent=ui.CYAN)
    if it is None:
        return
    if it.tag == "save":
        try:
            save_dump(info)
            await ui.toast(sys, "Salvato in archivio", 1200, ui.GREEN)
        except Exception as e:  # noqa: BLE001 - surface a write failure
            await ui.dialog(sys, "Errore", "Salvataggio fallito: " + str(e))
    elif it.tag == "url":
        await write_flow(sys, reader, info, ndef_uri, "URL", "https://")
    elif it.tag == "text":
        await write_flow(sys, reader, info, ndef_text, "Testo", "")
    elif it.tag == "arch":
        return await archive(sys, reader)


# -- write ---------------------------------------------------------------------------------

async def write_flow(sys, reader, info, make_record, prompt, default):
    text = await ui.keyboard(sys, prompt, default)
    if text:
        await _overwrite(sys, reader, info, make_record(text), text)


async def _overwrite(sys, reader, info, msg, shown):
    """Asks, naming what will be on it (shown), then writes the NDEF message msg to the tag
    that info was just read from."""
    if info["kind"] not in ("ntag", "ul"):          # never write Classic or unknown tags
        await ui.dialog(sys, "Errore", "Questa tessera non è scrivibile.")
        return
    if await ui.dialog(sys, "Conferma", "Sovrascrivo la tessera con:\n" + shown,
                       ("Scrivi", "Annulla")) != 0:
        return
    _draw_loading(sys, "Scrittura")
    try:                                # the reader is parked outside the idle screen
        try:
            sys.power.rfid(True)
        except Exception:  # noqa: BLE001 - powering the reader is best effort
            pass
        reader.init()
        err = await _write(sys, reader, info, msg)
    finally:
        _park(sys)
    if err is None:
        await ui.toast(sys, "Scritto e verificato ✓", 1300, ui.GREEN)
    else:
        await ui.dialog(sys, err[0], err[1])


async def _write(sys, reader, info, msg):
    """Write an NDEF message to the tag info was read from and verify it. Returns None on
    success, else the (title, message) of the error dialog."""
    data = ndef_tlv(msg)
    if reader.request() is None:
        return "Errore", "Tessera rimossa dal lettore."
    res = reader.select()
    if res is None or res[1] != 0x00:
        return "Errore", "Tessera non più scrivibile."
    if bytes(res[0]) != bytes.fromhex(info["uid"]):  # the size below comes from that read
        return "Errore", "Non è la tessera letta: rileggila."
    head = reader.read_block(0)
    cc = head[12:16] if head else None
    gv = bytes.fromhex(info["ver"]) if info.get("ver") else None
    room = ul_capacity(cc, gv)
    if len(data) > room:                             # past it are config and lock pages
        return "Troppo lungo", "La tessera ha %d byte, ne servono %d." % (room, len(data))
    ok = True
    page = 4
    for off in range(0, len(data), 4):
        chunk = data[off:off + 4]
        if len(chunk) < 4:
            chunk = chunk + bytes(4 - len(chunk))
        if not reader.ul_write(page, chunk):
            ok = False
            break
        page += 1
        await sys.sleep_ms(3)
    if ok and cc and cc[0] == 0x00:                  # blank tag: make it NDEF-capable
        reader.ul_write(3, bytes((0xE1, 0x10, room // 8, 0x00)))   # one-time programmable
    ok = ok and await _verify(sys, reader, data)
    reader.halt()
    if not ok:
        return "Errore", "Scrittura non riuscita o non verificata."
    info["records"] = [describe_record(r) for r in ndef_records(msg)]
    info["ndef"] = _hex(msg, "")
    return None


async def _verify(sys, reader, data):
    """Re-read the tag: True when its pages from 4 on hold data, byte for byte."""
    reader.halt()                       # the tag is ACTIVE after the writes: halt so WUPA re-selects
    if reader.request() is None or reader.select() is None:
        return False
    raw = bytearray()
    page = 4
    while len(raw) < len(data):
        block = reader.read_block(page)
        if block is None:
            return False
        raw += block
        page += 4
        await sys.sleep_ms(2)
    return raw[:len(data)] == data


# -- archive -------------------------------------------------------------------------------

def save_dump(info):
    import json
    import os
    folder = paths.data("nfc")
    try:
        os.mkdir(folder)
    except OSError:
        pass
    path = paths.data("nfc/" + info["uid"] + ".json")
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(info, f)
    os.rename(tmp, path)                             # replaces the old dump in one step
    return path


def saved_message(info):
    """The NDEF message of an archived tag, or None when there is none to write."""
    if "ndef" in info:
        return bytes.fromhex(info["ndef"]) or None
    # Dumps of older versions have only the decoded records and the first pages. One short
    # URL or text record can be put together again: its header from the pages, the rest from
    # the text, when the two agree on every byte they share and on the length. Text
    # that is not UTF-8 was saved with a "." for each byte outside ASCII: past the saved
    # pages it cannot be told from a real dot, and is written as one.
    recs = info.get("records") or []
    head = ndef_message(bytes.fromhex("".join(row[4:].replace(" ", "")
                                              for row in info.get("dump") or [])))
    if len(recs) != 1 or len(head) < 5 or head[:2] != b"\xd1\x01":
        return None
    label, value = recs[0]
    if label == "URL":
        n = 5
        value = value[len(URI_PREFIXES[head[4]]) if head[4] < len(URI_PREFIXES) else 0:]
    else:                                            # "Testo": "[it] " and the text
        n = 5 + (head[4] & 0x3F)
        value = value[n - 2:]
    msg = head[:n] + value.encode()
    return msg if len(msg) == 4 + head[2] and msg.startswith(head) else None


def _summary(msg):
    """A message's records, each cut at 60 characters, for the question before a write. The
    box shows only the first lines, so later records can be missing from it."""
    rows = []
    for rec in ndef_records(msg):
        row = "".join(c if c >= " " else " " for c in "%s: %s" % tuple(describe_record(rec)))
        rows.append(row if len(row) <= 60 else row[:59] + "…")
    return "\n".join(rows)


async def archive(sys, reader):
    import json
    import os
    folder = paths.data("nfc")
    while True:
        try:
            names = [n for n in sorted(os.listdir(folder)) if n.endswith(".json")]
        except OSError:
            names = []
        if not names:
            await ui.dialog(sys, "Archivio", "Nessun dump salvato.")
            return
        items = [ui.Item(_spaced(n[:-5]), None, "nfc", tag=n) for n in names]
        it = await ui.menu(sys, "Archivio NFC", items, icon="nfc",
                           hints=[("A", "Apri"), ("B", "Indietro")])
        if it is None:
            return None
        try:
            with open(folder + "/" + it.tag) as f:
                data = json.load(f)
        except (OSError, ValueError):
            continue
        r = await _view_saved(sys, reader, data)
        if r == "home":
            return True
        if r == "delete":
            if await ui.dialog(sys, "Elimina", "Eliminare questo dump?",
                               ("Elimina", "Annulla")) == 0:
                try:
                    os.remove(folder + "/" + it.tag)
                except OSError:
                    pass


async def _view_saved(sys, reader, info):
    """Returns "home", "delete", or None (one level back)."""
    msg = saved_message(info) if reader is not None else None
    while True:
        ui.header(sys, info.get("title", "Tessera"), "nfc")
        draw_body(sys, info)
        ui.footer([("A", "Azioni" if msg else "Elimina"), ("B", "Indietro")])
        sys.show()
        ev = await sys.event()
        if ev is None:
            continue
        k, knd = B.key(ev), B.kind(ev)
        if knd == sys.REDRAW:
            continue
        if sys.is_back(ev):
            return "home" if knd == sys.HOME else None
        if k == B.A and knd == B.CLICK:
            if not msg:
                return "delete"
            items = [ui.Item("Scrivi su un tag", None, "nfc", tag="write"),
                     ui.Item("Elimina", None, "files", tag="delete")]
            it = await ui.menu(sys, "Azioni", items, icon="settings",
                               hints=[("A", "Scegli"), ("B", "Indietro")], accent=ui.CYAN)
            if it is not None and it.tag == "delete":
                return "delete"
            if it is not None:
                await _idle_loop(sys, reader, msg)
                _park(sys)


# -- entry ---------------------------------------------------------------------------------

async def main(sys):
    reader = None
    try:
        try:
            sys.power.rfid(True)
        except Exception:  # noqa: BLE001 - powering the reader is best effort
            pass
        try:
            reader = _open_reader(sys)
        except Exception:  # noqa: BLE001 - app still offers the archive without a reader
            reader = None
        await _idle_loop(sys, reader)
    finally:
        _park(sys)
        if sys.leds:
            sys.leds.set_effect(settings.get("led_effect") if settings.get("leds_on") else "off")
