"""The countdown timer, kept by the core (sys.timer) so it counts whatever app is open.

Clock sets it going and shows it. The core calls expire() about ten times a second and,
while it rings, asks for Clock until Clock is the app open; Clock plays the alarm and wakes
the screen. Only the state is here: no screen, no sound. RAM does not survive a deep sleep
or a reboot, so standby, Retro-Go and Riavvia lose it, and say so first.
"""

import time

IDLE, RUN, PAUSE, RING = range(4)
NAMES = ("idle", "run", "pause", "ring")
MIN_S = 5
MAX_S = 99 * 60


class Countdown:
    def __init__(self, total_s=300):
        self.state = IDLE
        self.total = MIN_S          # s
        self.left = 0               # ms, while not running
        self.end = 0                # ticks_ms at zero, while running
        self.set_total(total_s)

    def set_total(self, s):
        """The duration, clamped to MIN_S..MAX_S; ignored unless idle."""
        if self.state == IDLE:
            self.total = max(MIN_S, min(MAX_S, s))
            self.left = self.total * 1000

    def remaining(self, now):
        return max(0, time.ticks_diff(self.end, now)) if self.state == RUN else self.left

    def start(self, now):
        """From idle or paused."""
        if self.state in (IDLE, PAUSE):
            self.end = time.ticks_add(now, self.left)
            self.state = RUN

    def pause(self, now):
        if self.state == RUN:
            self.left = self.remaining(now)
            self.state = PAUSE

    def reset(self):
        self.state = IDLE
        self.left = self.total * 1000

    def expire(self, now):
        """A running countdown at zero rings; True on that step only, so the core and Clock
        may both call it."""
        if self.state == RUN and time.ticks_diff(self.end, now) <= 0:
            self.state = RING
            self.left = 0
            return True
        return False

    def pending(self):
        """Set going and not stopped yet: a deep sleep or a reboot would lose it."""
        return self.state != IDLE
