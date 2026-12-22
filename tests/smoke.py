#!/usr/bin/env python3
"""Smoke tests: every module compiles for the badge, every app survives the simulator.

  python3 tests/smoke.py [--micropython PATH] [--mpy-cross PATH] [--jobs N] [--keep]

For the core, each app in the launcher registry and each game, it runs the steps in
sim/scenarios/<name>.txt (one steps string per line, # comments) or a default walk
(open, move around, select, back), and fails on a Python traceback, an "Errore in"
dialog or a background-task fault (an "errors: [...]" line). Companion also runs with the
Mac's data on stdin, judged the same way. Screenshots land in a temporary folder (kept with
--keep, for a look). The runs go side by side, --jobs at a time (default 8; 1 runs them one
after another).
"""

import argparse
import ast
import glob
import os
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_WALK = "wait:900,snap:open,key:down,key:down,key:A,wait:600,snap:select,hold:A,wait:400,hold:A,wait:400,snap:back"

COMPANION = (           # (the stats, a text they put on the screen)
    ('{"cpu":63.4,"ram":71.2,"batt":88,"charging":true,"ac":true,"host":"esempio",'
     '"time":"10:24","track":"Brano","artist":"Gruppo","app":"Music","playing":true}',
     "Brano - Gruppo"),
    ('{"cpu":"63","batt":true,"host":5,"time":[10,24],"track":{},"playing":1}',
     "Niente in riproduzione"),
)


def constant(path, name, default=()):
    tree = ast.parse(open(path, encoding="utf-8").read())
    for node in tree.body:
        if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == name:
            return ast.literal_eval(node.value)
    return default


def registry():
    apps = [a[0] for a in constant(os.path.join(ROOT, "src/traboda/apps/__init__.py"), "APPS")]
    games = [g[0] for g in constant(os.path.join(ROOT, "src/traboda/apps/games/__init__.py"), "GAMES")]
    return apps, games


def scenarios(name):
    path = os.path.join(ROOT, "sim", "scenarios", name + ".txt")
    if not os.path.exists(path):
        return [DEFAULT_WALK]
    lines = [ln.strip() for ln in open(path) if ln.strip() and not ln.strip().startswith("#")]
    return lines or [DEFAULT_WALK]


def app_failed(text, rc):
    return ("Traceback" in text or "Errore in" in text or rc != 0
            or any(ln.startswith("errors:") for ln in text.splitlines()))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--micropython", default=shutil.which("micropython") or "micropython")
    # the mpy-cross of the firmware build when it exists, else the one on the PATH
    mpy_cross = os.path.join(ROOT, "firmware/.build/micropython/mpy-cross/build/mpy-cross")
    ap.add_argument("--mpy-cross", default=mpy_cross if os.path.exists(mpy_cross)
                    else shutil.which("mpy-cross") or mpy_cross)
    ap.add_argument("--jobs", type=int, default=8, help="simulator runs at a time (default 8)")
    ap.add_argument("--keep", action="store_true")
    args = ap.parse_args()
    failures = []

    if os.path.exists(args.mpy_cross):
        for path in sorted(glob.glob(os.path.join(ROOT, "src/traboda/**/*.py"), recursive=True)):
            r = subprocess.run([args.mpy_cross, "-march=xtensawin", "-o", os.devnull, path],
                               capture_output=True, text=True)
            if r.returncode:
                failures.append("compile %s: %s" % (os.path.relpath(path, ROOT), r.stderr.strip()))
        print("mpy-cross: %d failure(s)" % len(failures))
    else:
        print("mpy-cross not found, skipping the compile check")

    # Every on-screen keyboard key must have a glyph in the text font (else it draws "?").
    chars = constant(os.path.join(ROOT, "src/traboda/fonts/text.py"), "CHARS", "")
    keys = "".join("".join(p) for p in constant(os.path.join(ROOT, "src/traboda/ui.py"), "_PAGES"))
    missing = sorted({c for c in keys if c not in chars})
    if missing:
        failures.append("keyboard keys without a text-font glyph: %s" % " ".join(missing))
    print("keyboard glyphs: %s" % ("missing " + " ".join(missing) if missing else "ok"))

    out_root = tempfile.mkdtemp(prefix="traboda-smoke-")
    sim = os.path.join(ROOT, "sim/run.py")
    jobs = []           # (name, n, label, argv, stdin, env, judge): judge(text, rc) -> bad
    apps, games = registry()
    runs = [(a, "app:%s," % a) for a in apps if a != "games"]
    runs.insert(0, ("core", ""))
    runs += [("games/" + g, "app:games,wait:500,%s" % ("key:down," * i) + "key:A,wait:400,")
             for i, g in enumerate(games)]
    for name, prefix in runs:
        short = name.split("/")[-1]
        for n, steps in enumerate(scenarios(short)):
            if steps.startswith("app:"):
                steps = steps.split(",", 1)[1] if "," in steps else ""
            out = os.path.join(out_root, short.replace("/", "_") + "-%d" % n)
            env = dict(os.environ)
            while steps.startswith("env:"):          # env steps apply before the app opens
                head, _, steps = steps.partition(",")
                key, _, value = head[4:].partition("=")
                env[key] = value
            os.makedirs(out, exist_ok=True)
            step_file = os.path.join(out, "steps.txt")
            with open(step_file, "w") as f:          # argv >= 256 chars crashes the unix port
                f.write(prefix + steps)
            jobs.append((name, n, "%s scenario %d" % (name, n),
                         [args.micropython, sim, out, "@" + step_file], None, env, app_failed))

    # Companion with the Mac's data, which reaches it on stdin: a full line, then one with
    # fields missing or of the wrong type.
    for n, (stats, shown) in enumerate(COMPANION):
        out = os.path.join(out_root, "companion-data-%d" % n)
        os.makedirs(out, exist_ok=True)
        jobs.append(("companion data", n, "companion data %d" % n,
                     [args.micropython, sim, out,
                      "app:companion,wait:1500,snap:dash,expect:text=" + shown],
                     "@@TRB stats %s\n" % stats, None, app_failed))

    # Host link: malformed commands must not stop the input task (the later ping answers).
    out = os.path.join(out_root, "hostlink")
    os.makedirs(out, exist_ok=True)
    lines = ["ping", "key A 1.5", "time abc", 'wifi ["x"]', "stats {", "ping"]
    jobs.append(("hostlink", 0, "hostlink", [args.micropython, sim, out, "wait:1500,snap:x"],
                 "".join("@@TRB %s\n" % ln for ln in lines), None,
                 lambda text, rc: "Traceback" in text or rc != 0 or text.count("@@PONG") != 2))

    # Tests that are MicroPython scripts themselves, on the simulator's fakes.
    for name in ("wav_end", "core_checks", "wifi_checks"):
        out = os.path.join(out_root, name)
        os.makedirs(out, exist_ok=True)
        jobs.append((name, 0, name,
                     [args.micropython, os.path.join(ROOT, "tests", name + ".py"), out],
                     None, None, lambda text, rc: rc != 0))

    out = os.path.join(out_root, "app_cases")
    os.makedirs(out, exist_ok=True)
    jobs.append(("app_cases", 0, "app_cases",
                 # one System a case, each with its screen's 150 KB in one piece: the default
                 # 2 MB run out when a slow run leaves the earlier ones uncollected
                 [args.micropython, "-X", "heapsize=8M", os.path.join(ROOT, "tests/app_cases.py"), out],
                 None, None, lambda text, rc: rc != 0))

    # Each run is one simulator process that mostly waits on its scenario's clock, so they
    # run side by side; results are printed and reported in the order above.
    def run(job):
        argv, stdin, env = job[3], job[4], job[5]
        # no stdin of their own: runs side by side never share the caller's
        stdin_kw = {"input": stdin} if stdin is not None else {"stdin": subprocess.DEVNULL}
        r = subprocess.run(argv, capture_output=True, text=True, cwd=ROOT, timeout=300,
                           env=env, **stdin_kw)
        return r.stdout + r.stderr, r.returncode

    with ThreadPoolExecutor(max_workers=max(1, args.jobs)) as pool:
        futures = [pool.submit(run, job) for job in jobs]
        for job, fut in zip(jobs, futures):
            name, n, label, judge = job[0], job[1], job[2], job[6]
            text, rc = fut.result()
            bad = judge(text, rc)
            if bad:
                tail = "\n".join(text.strip().splitlines()[-12:])
                failures.append("%s:\n%s" % (label, tail))
            print("%-18s #%d %s" % (name, n, "FAIL" if bad else "ok"), flush=True)

    if args.keep:
        print("screenshots: python3 sim/topng.py <dir> under", out_root)
    else:
        shutil.rmtree(out_root, ignore_errors=True)
    if failures:
        print("\n%d failure(s):\n" % len(failures) + "\n\n".join(failures))
        sys.exit(1)
    print("all good")


if __name__ == "__main__":
    main()
