#!/usr/bin/env python3
"""Stub for `fork-sandbox run`: writes a canned score.json to an outbox."""
import hashlib
import json
import os
import re
import subprocess
import sys
import time

a = sys.argv[1:]
assert a[0] == "run"


def opt(name):
    return a[a.index(name) + 1] if name in a else None


ctl = os.environ["CTL"]
branch = opt("--branch")
ev = opt("--attach-dir")
# The real launcher refuses an attach dir or handoff outside the scratch root
# (no run dir line, a non-zero exit); so does the stub.
scratch = os.path.join(os.path.realpath("/var/tmp"), "claude-scratch") + os.sep
for path in (ev, a[-1]):
    if not os.path.realpath(path).startswith(scratch):
        with open(os.path.join(ctl, "judge-refused.log"), "a") as f:
            f.write(path + "\n")
        sys.stderr.write(f"Error: {path} is not under the scratch root\n")
        sys.exit(1)
ctx_path = os.path.join(ev, "context.md")
ctx = hashlib.sha256(open(ctx_path, "rb").read()).hexdigest() if os.path.isfile(ctx_path) else None
with open(os.path.join(ctl, "judge.log"), "a") as f:
    f.write(json.dumps({"t": time.time(), "branch": branch, "argv": a, "ev": ev,
                        "ev_files": sorted(os.listdir(ev)), "ctx": ctx}) + "\n")
base = os.path.join(ctl, "judgeruns")
if os.path.exists(os.path.join(ctl, "rundir-base.json")):
    base = json.load(open(os.path.join(ctl, "rundir-base.json")))
run_dir = os.path.join(base, branch)
os.makedirs(os.path.join(run_dir, "outbox"))
print("starting")
print(f"  run dir:  {run_dir}")
sys.stdout.flush()
nofile = os.path.exists(os.path.join(ctl, "judge-nofile-always")) or (
    os.path.exists(os.path.join(ctl, "judge-nofile-first")) and not re.search(r"-r\d+$", branch))


def finish():
    """What the judge run itself leaves behind: score files, then exit-code."""
    if not nofile:
        body = open(os.path.join(ev, "review.md")).read()
        outcome = re.search(r"^outcome: (\S+)", body, re.M).group(1)
        blocking = [b for b in re.search(r"^blocking: (.*)$", body, re.M).group(1).split(",") if b]
        ids = re.findall(r"^## (\S+)", open(os.path.join(ev, "defects.md")).read(), re.M)
        score = {"defects": {i: {"score": outcome, "quote": "q", "raised_as": "blocking"} for i in ids},
                 "verdict": "Changes-Requested", "other_blocking": [{"point": "p", "call": c} for c in blocking]}
        json.dump(score, open(os.path.join(run_dir, "outbox", "score.json"), "w"))
        open(os.path.join(run_dir, "outbox", "score.md"), "w").write("score\n")
    # Like the real launcher, the run's branch is fetched back into the
    # project before the run ends.
    for _ in range(20):
        if subprocess.run(["git", "-C", a[-2], "branch", "-f", "--", branch, opt("--checkout")],
                          capture_output=True).returncode == 0:
            break
        time.sleep(0.05)
    open(os.path.join(run_dir, "exit-code"), "w").write("0\n")


# judge-detach.json (seconds): like the real launcher, the run is detached and
# outlives this watcher; the watcher waits for its exit-code.
detach = os.path.join(ctl, "judge-detach.json")
if os.path.exists(detach):
    delay = json.load(open(detach))
    sys.stdout.flush()
    if os.fork() == 0:
        os.setsid()
        # A detached run does not hold the watcher's stdout open.
        null = os.open(os.devnull, os.O_RDWR)
        for fd in (0, 1, 2):
            os.dup2(null, fd)
        time.sleep(delay)
        finish()
        os._exit(0)
    while not os.path.exists(os.path.join(run_dir, "exit-code")):
        time.sleep(0.05)
    sys.exit(0)
finish()
