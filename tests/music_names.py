#!/usr/bin/env python3
"""tools/music.py: the names it gives the WAVs, and the source names it can read.

  python3 tests/music_names.py

A name must reach the badge with its accents composed, as the fonts have them, whichever
way the computer stores it, and the SD card with none. A source with a colon or a leading
dash in its name must reach ffmpeg as a file, not as a protocol or an option; when ffmpeg is
installed one is converted for real. CPython only, no dependency.
"""

import ast
import os
import shutil
import subprocess
import sys
import tempfile
import types
import unicodedata
import wave

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))

import music  # noqa: E402


def check(got, want, what):
    if got != want:
        sys.exit("music_names: FAIL: %s: %r, not %r" % (what, got, want))


def font_chars():
    with open(os.path.join(ROOT, "src/traboda/fonts/text.py"), encoding="utf-8") as f:
        for node in ast.parse(f.read()).body:
            if isinstance(node, ast.Assign) and node.targets[0].id == "CHARS":
                return ast.literal_eval(node.value)


def names():
    chars = font_chars()
    for title in ("Perché - Caffè", "Così - È più là", "Niño - Über"):
        for form in ("NFC", "NFD"):
            src = "/music/" + unicodedata.normalize(form, title) + ".mp3"
            got = music.wav_name(src)
            check(got, unicodedata.normalize("NFC", title) + ".wav",
                  "%s from a %s name" % (title, form))
            check([c for c in got if c not in chars], [], "characters the font lacks in " + title)
    check(music.wav_name(unicodedata.normalize("NFD", "Perché - Caffè.mp3"), True),
          "Perche - Caffe.wav", "the name on the SD card")
    check(music.wav_name("AC:DC - Song.mp3"), "AC_DC - Song.wav", "a colon")
    check(len(music.wav_name(unicodedata.normalize("NFD", "è" * 120) + ".mp3")), 124,
          "the length of a name of 120 accented letters")


def sources():
    calls = []
    real = music.subprocess
    music.subprocess = types.SimpleNamespace(
        run=lambda cmd, **k: calls.append(cmd) or types.SimpleNamespace(returncode=0))
    try:
        for src in ("AC:DC - Song.mp3", "-dash.mp3", "/music/a.mp3"):
            music.convert(src, "/tmp/out.wav", False)
            cmd = calls.pop()
            check(cmd[cmd.index("-i") + 1], "file:" + src, "ffmpeg's input for " + src)
    finally:
        music.subprocess = real


def converted(tmp):
    for name in ("AC:DC - Song.wav", "-dash 100%.wav"):
        with wave.open(os.path.join(tmp, name), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(44100)
            w.writeframes(bytes(8820))
        r = subprocess.run([sys.executable, "-c", "import sys; sys.path.insert(0, sys.argv[1]); "
                            "import music; music.convert(sys.argv[2], 'out.wav', False)",
                            os.path.join(ROOT, "tools"), name], cwd=tmp, capture_output=True, text=True)
        check(r.returncode, 0, "ffmpeg on %s, %s" % (name, r.stderr.strip()[-200:]))
        with wave.open(os.path.join(tmp, "out.wav")) as w:
            check(w.getframerate(), 22050, "the rate of " + name)


def main():
    names()
    sources()
    if shutil.which("ffmpeg"):
        with tempfile.TemporaryDirectory(prefix="music_names.") as tmp:
            converted(tmp)
        print("music_names: ok")
    else:
        print("music_names: ok (no ffmpeg here, nothing converted)")


if __name__ == "__main__":
    main()
