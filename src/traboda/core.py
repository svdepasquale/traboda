"""Traboda OS core: brings the hardware up, runs the background services and the apps.

One System object is handed to every app. Apps are modules in traboda.apps with
TITLE, ICON and `async def main(sys)`; they read keys with `await sys.event()` and push
frames with sys.show(). Global keys, handled here so every app gets them for free:
  B held          -> home (apps see a HOME event and return); the on-screen keyboard takes
                     it to clear the text
  play held       -> quick panel (volume, brightness, LEDs, standby), then REDRAW; held
                     again it closes the panel
  play/prev/next  -> music transport whenever a track is loaded, unless the app sets
                     MEDIA_KEYS = True to use them itself (games)
The countdown timer is the core's too (sys.timer): it counts whatever app is open, and at
zero the core opens Clock, which rings.
"""

import asyncio
import gc
import sys
import time

from . import board, settings, tz, ui
from . import buttons as B
from . import gfx
from .apps import unload
from .countdown import RING, Countdown

HOME = 5
REDRAW = 6
TOAST_MS = 2500         # how long a notification stays on the lit screen
STATUS_MS = 500         # period of the status task
LEAVE_MS = 5000         # what an app gets to close before the automatic standby
LOW_BATTERY = 10        # percent


class System:
    PRESS = B.PRESS
    RELEASE = B.RELEASE
    REPEAT = B.REPEAT
    LONG = B.LONG
    CLICK = B.CLICK
    HOME = HOME
    REDRAW = REDRAW

    def __init__(self):
        self.errors = []
        settings.load()
        tz.zone = settings.get("tz")
        self.timer = Countdown(settings.get("timer_s", 300))
        self.i2c = board.i2c()
        from .aw9523 import AW9523
        from . import power
        from .display import Display
        self.ex = AW9523(self.i2c)
        power.init(self.ex)
        self.power = power
        self.display = Display(board.spi(), self.ex)
        gfx.attach(self.display.fb)
        self.buttons = B.Buttons(self.ex)
        self.leds = self._service("LED", self._make_leds)
        from .audio import Audio
        from .player import Player
        self.audio = Audio(self.i2c)
        self.audio.volume = settings.get("volume")
        self.audio.speaker_enabled = settings.get("speaker")
        self.player = Player(self.audio)
        self.battery = None
        self.charging = False
        try:
            self.battery = power.battery_percent()
            self.charging = power.usb_connected()
        except Exception as e:  # noqa: BLE001
            self._err("battery: %s" % e)
        self.screen_on = True
        self.claim_media = False
        self.claim_back = False      # B held goes to the screen open (the keyboard), not home
        self.app_name = None
        self._requested_app = None
        self._held_long = 0          # keys whose LONG fired, so their RELEASE is not a tap
        self._swallow = 0            # keys pressed to wake the screen
        self._redraw = False
        self._quick = False
        self._panel_open = False
        self.panel_shown = False        # the quick panel painted over the app screen
        self._toast = None
        self._home = False           # HOME latched until the app returns
        self._wifi_kick = False
        self._last_status = 0
        self._idle = 0               # ms with nothing going on, for the automatic standby
        self._idle_key = 0           # last_activity when it started
        self._low_said = False
        self._started = time.ticks_ms()
        from .hostlink import HostLink
        self.hostlink = HostLink(self)
        self.sd_mounted = False
        self._sd = None              # the SDCard mounted

    def _err(self, msg):
        """Record a service fault for the home badge and @@INFO: a fault that repeats every
        loop tick is stored once, and only the newest 20 are kept, so a persistent one cannot
        fill the heap."""
        if not self.errors or self.errors[-1] != msg:
            self.errors.append(msg)
        del self.errors[:-20]

    def _service(self, name, make):
        try:
            return make()
        except Exception as e:  # noqa: BLE001 - one broken part must not stop the OS
            self._err("%s: %s" % (name, e))
            sys.print_exception(e)
            return None

    def _make_leds(self):
        from .leds import Leds
        leds = Leds()
        leds.level = settings.get("led_brightness") / 100
        leds.color = tuple(settings.get("led_color"))
        leds.speed = settings.get("led_speed", 1.0)
        if settings.get("leds_on"):
            leds.set_effect(settings.get("led_effect"))
        return leds

    # -- small helpers for apps -------------------------------------------------------------

    def show(self, y0=0, y1=240):
        if self._toast:
            ty0, ty1 = ui.toast_draw(self._toast[0])
            if y1 <= y0:
                y0, y1 = ty0, ty1
            else:
                y0, y1 = min(y0, ty0), max(y1, ty1)
        self.display.show(y0, y1)

    def show_rect(self, x, y, w, h):
        if self._toast:
            ty0, ty1 = ui.toast_draw(self._toast[0])
            self.display.show(ty0, ty1)
        self.display.show_rect(x, y, w, h)

    def clock_text(self):
        if not tz.clock_valid():
            return "--:--"
        t = tz.now()
        return "%02d:%02d" % (t[3], t[4])

    def wifi_connected(self):
        from . import net
        return net.connected()

    def leaving(self):
        """True once HOME was raised: nested screens should return without asking."""
        return self._home

    def is_back(self, ev):
        """B pressed, A held, or HOME. A held is a second way back, so a screen stays usable
        with a worn B key."""
        k, kind = B.key(ev), B.kind(ev)
        return kind == HOME or (k == B.B and kind == B.PRESS) or (k == B.A and kind == B.LONG)

    def set_utc(self, epoch):
        """epoch: Unix seconds (1970). MicroPython on the ESP32 counts from 2000."""
        import machine
        if time.gmtime(0)[0] == 2000:
            epoch -= 946684800
        t = time.gmtime(epoch)
        machine.RTC().datetime((t[0], t[1], t[2], t[6] + 1, t[3], t[4], t[5], 0))

    def notify(self, text, color=(45, 226, 230)):
        """A toast, an LED flash and a chime. The screen stays off if it is: the toast waits
        for it (see wake_screen)."""
        self._toast = (text, time.ticks_add(time.ticks_ms(), TOAST_MS))
        if self.screen_on:
            self.show(0, 0)
        if self.leds and settings.get("leds_on"):
            self.leds.flash(color, 900)
        if settings.get("clicks"):
            try:
                self.audio.melody(((1568, 60), (2093, 90)), 0.2)
            except Exception:  # noqa: BLE001 - sound is a nicety
                pass
        self._redraw = True

    def request_app(self, name):
        self._requested_app = name

    def pending_app(self):
        return self._requested_app

    def inject_key(self, k, hold_ms=0):
        q = self.buttons.queue
        q.append(B.PRESS << 4 | k)
        if hold_ms >= B.LONG_AFTER:
            q.append(B.LONG << 4 | k)
        q.append(B.RELEASE << 4 | k)
        self.buttons.last_activity = time.ticks_ms()

    async def sleep_ms(self, ms, interruptible=False):
        """Sleeps; with interruptible, returns early (True) on a key press."""
        t0 = time.ticks_ms()
        while time.ticks_diff(time.ticks_ms(), t0) < ms:
            if interruptible and any(B.kind(e) == B.PRESS for e in self.buttons.queue):
                self.absorb_keys()
                return True
            await asyncio.sleep_ms(15)
        return False

    def absorb_keys(self):
        """Drops queued presses and swallows the rest of those keys (up to RELEASE), so a
        tap that dismissed something does not also act on the screen underneath."""
        q = self.buttons.queue
        for ev in q:
            if B.kind(ev) == B.PRESS:
                self._swallow |= 1 << B.key(ev)
        q[:] = [ev for ev in q if not self._swallow >> B.key(ev) & 1]
        self._swallow &= self.buttons.state

    # -- events -----------------------------------------------------------------------------

    async def event(self, timeout_ms=None):
        """Next key event (int, see buttons), HOME/REDRAW, or None after timeout_ms.
        After a HOME every call returns HOME again until the app returns, so nested
        menus and dialogs all unwind."""
        t0 = time.ticks_ms()
        while True:
            if self._home:
                await asyncio.sleep_ms(0)
                return HOME << 4 | B.B
            if self._quick:
                self._quick = False
                await self.quick_panel()
                self.panel_shown = True   # the screen around any dialog is now the panel's
                return REDRAW << 4
            if self._redraw:
                self._redraw = False
                self.panel_shown = False  # a toast or a transport tap repaints nothing outside
                return REDRAW << 4
            ev = self._next_event()
            if ev is not None:
                return ev
            if self._requested_app:
                if self.app_name != "home":
                    self._home = True
                return HOME << 4 | B.B
            if timeout_ms is not None and time.ticks_diff(time.ticks_ms(), t0) >= timeout_ms:
                return None
            await asyncio.sleep_ms(10)

    def poll_event(self):
        """Next event without waiting, or None (game loops drain these each frame)."""
        if self._home:
            return HOME << 4 | B.B
        if self._redraw:
            self._redraw = False
            return REDRAW << 4
        if self._requested_app:
            if self.app_name != "home":
                self._home = True
            return HOME << 4 | B.B
        return self._next_event()

    def _next_event(self):
        q = self.buttons.queue
        while q:
            ev = q.pop(0)
            k, kind = B.key(ev), B.kind(ev)
            m = 1 << k
            if self._swallow & m:
                if kind == B.RELEASE:
                    self._swallow &= ~m
                continue
            if kind == B.LONG:
                self._held_long |= m
                if k == B.B and not self.claim_back:
                    if self.app_name != "home":
                        self._home = True
                    return HOME << 4 | B.B
                if k == B.PLAY and not self.claim_media:
                    if self._panel_open:
                        return B.PRESS << 4 | B.B       # closes the panel, not a second one on it
                    self._quick = True
                    return None
            if kind == B.RELEASE:
                was_long = self._held_long & m
                self._held_long &= ~m
                if not self.claim_media and k in (B.PLAY, B.PREV, B.NEXT) and not was_long:
                    if self._media_tap(k):
                        continue
                if not was_long:
                    q.insert(0, B.CLICK << 4 | k)
            if not self.claim_media and k in (B.PLAY, B.PREV, B.NEXT) and self.player.loaded \
                    and kind in (B.PRESS, B.REPEAT, B.LONG):
                continue        # the RELEASE above acts on it
            return ev
        return None

    def _media_tap(self, k):
        if not self.player.loaded:
            return False
        if k == B.PLAY:
            self.player.play_pause()
        elif k == B.NEXT:
            self.player.next()
        else:
            self.player.prev()
        self._redraw = True
        return True

    # -- services -------------------------------------------------------------------------

    async def _input_task(self):
        while True:
            sleep_after = settings.get("sleep_after")
            try:
                active = self.buttons.scan()
                if not self.screen_on and active:
                    self._swallow |= self.buttons.state
                    self.buttons.queue.clear()
                    self.wake_screen()
                elif self.screen_on and sleep_after:
                    idle = time.ticks_diff(time.ticks_ms(), self.buttons.last_activity)
                    if idle > sleep_after * 1000:
                        self.screen_off()
                for cmd in self.hostlink.pump():
                    try:
                        self.hostlink.handle(cmd)
                    except Exception as e:  # noqa: BLE001 - a malformed command must not end this task
                        self._err("hostlink %s: %s" % (cmd.partition(" ")[0], e))
            except OSError as e:
                self._err("input: %s" % e)
            await asyncio.sleep_ms(10)

    def screen_off(self):
        self.display.sleep()
        self.screen_on = False

    def wake_screen(self):
        self.screen_on = True
        if self._toast:             # nobody has read it yet: its time starts now
            self._toast = (self._toast[0], time.ticks_add(time.ticks_ms(), TOAST_MS))
            ui.toast_draw(self._toast[0])
        self.display.wake()         # pushes the whole frame
        self.buttons.last_activity = time.ticks_ms()

    async def _led_task(self):
        while True:
            leds = self.leds
            if leds:
                if leds.effect == "vu":
                    leds.vu = self.audio.levels
                try:
                    leds.tick()
                except Exception as e:  # noqa: BLE001
                    self._err("leds: %s" % e)
            await asyncio.sleep_ms(33)

    async def _status_task(self):
        n = 0
        while True:
            try:
                self.player.tick()
                self.audio.idle_check()
                if n % 60 == 0:
                    self.battery = self.power.battery_percent()
                if n % 10 == 0:
                    self.charging = self.power.usb_connected()
                if n % 60 == 0:
                    self._check_battery()
                if self._toast and self.screen_on \
                        and time.ticks_diff(self._toast[1], time.ticks_ms()) <= 0:
                    self._toast = None
                    self._redraw = True
                self._check_idle()
            except Exception as e:  # noqa: BLE001
                self._err("status: %s" % e)
            n += 1
            await asyncio.sleep_ms(STATUS_MS)

    def _check_battery(self):
        """One notice per discharge and per start: a wake from standby is a start, and says it
        again. A wall charger does not show as charging: the level well up again also counts
        as a charge."""
        if self.charging or self.battery >= 2 * LOW_BATTERY:
            self._low_said = False
        elif self.battery <= LOW_BATTERY and not self._low_said:
            self._low_said = True
            self.notify("Batteria scarica: %d%%" % self.battery)

    def _check_idle(self):
        """The automatic standby of a badge forgotten on battery. Its time starts again from
        whatever keeps the badge in use: a key (or an app that counts as one), a computer on
        the USB, sound, the countdown, and Bluetooth, visible with the screen off too."""
        key = self.buttons.last_activity
        if key != self._idle_key or self.charging or self.audio.i2s or self.timer.pending() \
                or self.app_name == "ble":
            self._idle_key = key
            self._idle = 0
            return
        self._idle += STATUS_MS
        after = settings.get("standby_after") * 1000
        if after and self._idle >= after:
            if self.app_name not in (None, "home") and self._idle < after + LEAVE_MS:
                self._home = True    # out as by HOME first: a game left half way is kept
                return
            settings.save()
            self.power.standby(self.display, self.leds, self.audio)

    async def _timer_task(self):
        """Rings the countdown at zero, then asks for Clock until it is the app open: Clock
        plays the alarm and wakes the screen. Asking again, not once, also covers an app that
        asks for another one meanwhile, and Clock left by a B held as the timer ran out. Never
        while Clock is open: reopening it would stop its stopwatch and pomodoro. With the
        quick panel over Clock, the alarm starts when the panel closes."""
        while True:
            try:
                self.timer.expire(time.ticks_ms())
                if self.timer.state == RING and self.app_name != "clock":
                    self.request_app("clock")
            except Exception as e:  # noqa: BLE001 - the alarm must not end this task
                self._err("timer: %s" % e)
            await asyncio.sleep_ms(100)

    def kick_wifi(self):
        """Ask the Wi-Fi service to try the saved networks now."""
        self._wifi_kick = True

    async def _wifi_task(self):
        """Joins saved networks without blocking scans; backs off 1 -> 10 min when none
        is in range, and re-syncs the clock while it is unset or every 6 h."""
        from . import net
        wait = 60
        while True:
            try:
                if self.app_name != "wifi" and settings.get("wifi_auto") and settings.get("wifi") \
                        and not net.connected():        # the Wi-Fi app runs its own connects
                    if await net.auto_connect(use_scan=False):
                        wait = 60
                        if net.sync_time():
                            self._redraw = True
                    else:
                        wait = min(600, wait * 2)
                elif net.connected() and (not tz.clock_valid()
                                          or time.time() - net.last_sync > 6 * 3600):
                    if net.sync_time():
                        self._redraw = True
                        wait = 60
                    else:
                        wait = min(600, wait * 2)
            except Exception as e:  # noqa: BLE001 - the radio must not kill the service
                self._err("wifi: %s" % e)
                wait = min(600, wait * 2)
            for _ in range(wait):
                if self._wifi_kick:
                    break
                await asyncio.sleep(1)
            self._wifi_kick = False

    def mount_sd(self):
        """Mounts the card if there is one; True when it can be read. Call it on opening what
        reads the card: this is also where a card swapped with the badge on is noticed."""
        import os
        from . import paths
        if self.sd_mounted:
            # a card is initialised once per SDCard: after a swap, or taken out and put back,
            # it answers nothing until a new one is made
            if self._sd.readblocks(0, bytearray(512)) == 0:
                return True
            if (self.player.current or "").startswith(paths.SD):
                self.player.stop()          # the file it holds open went with the card
            os.umount(paths.SD)
            self._sd.deinit()
            self.sd_mounted = False
        # two reads 20 ms apart: right after boot the detect line can read low for a moment
        if not self.power.sd_present():
            return False
        time.sleep_ms(20)
        if not self.power.sd_present():
            return False
        card = None
        try:
            import machine
            from machine import Pin
            Pin(board.SD_D3, Pin.OUT, value=1)
            card = machine.SDCard(slot=1, width=1, sck=board.SD_CLK, cmd=board.SD_CMD,
                                  data=(board.SD_D0,))
            os.mount(card, paths.SD)
            self._sd = card
            self.sd_mounted = True
        except Exception as e:  # noqa: BLE001 - no card, or not FAT
            self._err("sd: %s" % e)
            if card:
                card.deinit()               # else it keeps the slot and the next card is refused
        return self.sd_mounted

    # -- quick panel ----------------------------------------------------------------------

    async def quick_panel(self):
        from .leds import EFFECT_NAMES, EFFECTS
        by_name = {v: k for k, v in EFFECT_NAMES.items()}
        items = [
            ui.Item("Volume", self.audio.volume, "music", "slider", step=5),
            ui.Item("Luminosità", self.display.brightness, "lights", "slider", step=10, lo=5),
            ui.Item("LED", settings.get("leds_on"), "lights", "toggle"),
            ui.Item("Effetto LED", EFFECT_NAMES.get(settings.get("led_effect"), "Arcobaleno"),
                    "lights", "choice", choices=[EFFECT_NAMES[e] for e in EFFECTS[1:]]),
            ui.Item("Altoparlante", self.audio.speaker_enabled, "music", "toggle"),
            ui.Item("Standby", None, "power", tag="standby"),
        ]

        def changed(it):
            if it.label == "Volume":
                self.audio.set_volume(it.value)
                settings.set("volume", it.value, False)
            elif it.label == "Luminosità":
                self.display.set_brightness(it.value)
                settings.set("brightness", it.value, False)
            elif it.label == "LED" and self.leds:
                settings.set("leds_on", it.value, False)
                self.leds.set_effect(settings.get("led_effect") if it.value else "off")
            elif it.label == "Effetto LED" and self.leds:
                effect = by_name.get(it.value, "rainbow")
                settings.set("led_effect", effect, False)
                settings.set("leds_on", True, False)
                self.leds.set_effect(effect)
            elif it.label == "Altoparlante":
                self.audio.set_speaker(it.value)
                settings.set("speaker", it.value, False)

        claim, self.claim_media = self.claim_media, False
        self._panel_open = True
        try:
            choice = await ui.menu(self, "Pannello rapido", items, icon="settings",
                                   on_change=changed, accent=ui.CYAN)
        finally:
            self._panel_open = False
            self.claim_media = claim
            settings.save()
        if choice and choice.tag == "standby":
            await self.standby()

    async def standby(self):
        if self.timer.pending() and await ui.dialog(
                self, "Timer in corso", "In standby il badge non conta il tempo: il timer di "
                "Orologio si perde.", ("Annulla", "Standby")) != 1:
            return
        gfx.clear(ui.BG)
        gfx.text("A dopo!", 160, 100, ui.TEXT, "title", align=1)
        gfx.text("premi un tasto per riaccendere", 160, 132, ui.DIM, align=1)
        self.show()
        await asyncio.sleep_ms(900)
        settings.save()
        self.power.standby(self.display, self.leds, self.audio)

    # -- apps -------------------------------------------------------------------------------

    async def run_app(self, name):
        modname = "traboda.apps." + name
        self.app_name = name
        mod = None
        try:
            mod = __import__(modname, None, None, ("main",))
            self.claim_media = getattr(mod, "MEDIA_KEYS", False)
            self.buttons.clear()
            # the dropped queue can drop the RELEASE that clears a key's long-press mark, or
            # the one that ends a wake-up swallow: only a key still down keeps its mark.
            self._held_long &= self.buttons.state
            self._swallow &= self.buttons.state
            await mod.main(self)
        except Exception as e:  # noqa: BLE001 - report, then back to the launcher
            sys.print_exception(e)
            self.claim_media = self.claim_back = False
            self._err("%s: %s" % (name, e))
            if name == "clock" and self.timer.state == RING:
                self.timer.reset()   # or a Clock that fails as it rings reopens for ever
            self._home = False    # a crash while leaving must still be read
            await ui.dialog(self, "Errore in %s" % name, "%s: %s" % (type(e).__name__, e))
        finally:
            self.claim_media = self.claim_back = False
            self.app_name = None
            self._home = False
            if self.leds:
                self.leds.progress = None
            if name != "home":
                unload(modname)
            gc.collect()

    async def run(self):
        self.display.set_brightness(settings.get("brightness"))
        asyncio.create_task(self._input_task())
        asyncio.create_task(self._led_task())
        asyncio.create_task(self._status_task())
        asyncio.create_task(self._wifi_task())
        asyncio.create_task(self._timer_task())
        self.mount_sd()
        while True:
            name = self._requested_app or "home"
            self._requested_app = None
            await self.run_app(name)
