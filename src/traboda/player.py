"""The music queue behind the Walkman: lives in the system, so playback goes on while
other apps run and the transport keys work from anywhere."""

import random

from . import settings

EXTS = (".wav",)


def title_of(path):
    name = path.rsplit("/", 1)[-1]
    name = name.rsplit(".", 1)[0]
    return name.replace("_", " ")


class Player:
    """The music queue. next(), prev() and a track's end act only on a loaded queue: every
    caller checks `loaded` first.

    Shuffle plays in rounds. A round gives every track in the queue one turn, in random
    order. `played` holds the tracks the round has moved on from; the track playing is
    having its turn.
    - next, by key or at a track's end, picks at random among the tracks still to play,
      never the one playing. When none is left: at a track's end with repeat off the music
      stops and the last track stays loaded (play starts it again, and its end stops
      again); on a key, or with repeat on, a new round starts, in which every track has a
      turn and the first is not the one just heard.
    - prev within 3 s of a track's start, or with the music stopped, goes to the track
      before it in the queue. With shuffle on, the track left counts as played, and the
      track reached has its turn now, even if it already had one. After 3 s it starts the
      track again and the round does not change.
    - load() starts a new round from the track it plays.
    - With shuffle off, next and prev go through the queue in order (prev from the first
      track goes to the last), and a move forgets the round: turning shuffle on starts one
      from the track playing then. Turning shuffle off and on with no move in between,
      pause, play, stop and the stop at the end of the queue keep the round.
    - Repeat matters only when a round, or with shuffle off the queue, runs out.
    - remove() drops a deleted track; the others keep their turns. Removing the track
      playing unloads the queue.
    - With one track, shuffle changes nothing: next starts it again, and its end starts
      it again with repeat on or stops the music with repeat off.
    - A track that cannot be played, reached at another's end, has had its turn: the next one
      starts, and when none of the queue plays the music stops. One reached by key or load()
      stays, with its error on screen.
    """

    def __init__(self, audio):
        self.audio = audio
        self.queue = []
        self.index = -1
        self.played = set()        # tracks the shuffle round has moved on from
        self.auto = False          # the track playing was started by another's end, not by a key
        self.failed = set()        # files that could not be played since one last did
        self.shuffle = settings.get("shuffle")
        self.repeat = settings.get("repeat")

    @property
    def loaded(self):
        return 0 <= self.index < len(self.queue)

    @property
    def current(self):
        return self.queue[self.index] if self.loaded else None

    def load(self, tracks, start=0):
        self.queue = list(tracks)
        self.index = start if self.queue else -1
        self.played = set()
        self.auto = False
        if self.loaded:
            self.audio.play(self.current)

    def play_pause(self):
        if not self.loaded:
            return
        if self.audio.playing:
            self.audio.toggle()
        else:
            self.auto = False
            self.audio.play(self.current)

    def next(self, auto=False):
        if not self.queue:
            return
        self.auto = auto
        if self.shuffle and len(self.queue) > 1:
            self.played.add(self.index)           # the track left has had its turn
            left = [i for i in range(len(self.queue)) if i not in self.played]
            if not left:                          # every track has had its turn
                if auto and not self.repeat:
                    self.stop()
                    return
                self.played = set()               # a new round: every track has a turn again,
                left = [i for i in range(len(self.queue)) if i != self.index]   # none back to back
            self.index = left[random.randrange(len(left))]
        elif self.index + 1 < len(self.queue):
            self.index += 1
        elif self.repeat or not auto:
            self.index = 0
        else:
            self.stop()
            return
        if not self.shuffle:
            self.played = set()                   # shuffle starts its round from the track playing
        self.audio.play(self.current)

    def prev(self):
        if not self.queue:
            return
        self.auto = False
        if self.audio.playing and self.audio.elapsed > 3:
            self.audio.play(self.current)          # restart the track, like a tape deck
            return
        if self.shuffle:
            self.played.add(self.index)           # the track left has had its turn, as in next()
        else:
            self.played = set()                   # as a sequential next()
        self.index = (self.index - 1) % len(self.queue)
        self.audio.play(self.current)

    def remove(self, path):
        """Drops a deleted file from the queue; the other tracks keep their turns."""
        keep = [i for i, t in enumerate(self.queue) if t != path]
        self.queue = [self.queue[i] for i in keep]
        self.played = {k for k, i in enumerate(keep) if i in self.played}
        self.index = keep.index(self.index) if self.index in keep else -1

    def stop(self):
        self.auto = False
        self.audio.stop()

    def tick(self):
        """Advances when a track ends by itself, or when the one that followed it cannot be
        played; call a few times a second."""
        if not self.loaded:
            return
        if self.audio.ended:
            self.audio.ended = False
            self.failed.clear()
            self.next(auto=True)
        elif self.audio.playing:
            self.failed.clear()
        elif self.auto and self.audio.error is not None:
            self.failed.add(self.current)
            if all(t in self.failed for t in self.queue):
                self.auto = False           # nothing here plays: the last error stays on screen
            else:
                self.next(auto=True)
