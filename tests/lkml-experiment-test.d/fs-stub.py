#!/usr/bin/env python3
"""Stub for `fork-sandbox run`: writes a canned score.json to an outbox."""
import json
import os
import re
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
with open(os.path.join(ctl, "judge.log"), "a") as f:
    f.write(json.dumps({"t": time.time(), "branch": branch, "argv": a, "ev": ev}) + "\n")
run_dir = os.path.join(ctl, "judgeruns", branch)
os.makedirs(os.path.join(run_dir, "outbox"))
print("starting")
print(f"  run dir:  {run_dir}")
nofile = os.path.exists(os.path.join(ctl, "judge-nofile-always")) or (
    os.path.exists(os.path.join(ctl, "judge-nofile-first")) and not re.search(r"-r\d+$", branch))
if nofile:
    sys.exit(0)
body = open(os.path.join(ev, "review.md")).read()
outcome = re.search(r"^outcome: (\S+)", body, re.M).group(1)
blocking = [b for b in re.search(r"^blocking: (.*)$", body, re.M).group(1).split(",") if b]
ids = re.findall(r"^## (\S+)", open(os.path.join(ev, "defects.md")).read(), re.M)
score = {"defects": {i: {"score": outcome, "quote": "q", "raised_as": "blocking"} for i in ids},
         "verdict": "Changes-Requested", "other_blocking": [{"point": "p", "call": c} for c in blocking]}
json.dump(score, open(os.path.join(run_dir, "outbox", "score.json"), "w"))
open(os.path.join(run_dir, "outbox", "score.md"), "w").write("score\n")
