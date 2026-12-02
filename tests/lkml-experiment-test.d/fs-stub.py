#!/usr/bin/env python3
"""Stub for `fork-sandbox run` and `fork-sandbox status --json`.

A run on a judge branch (sbx-lkml-judge-*) writes a canned score.json to
its outbox; a run on a review branch (sbx-lkml-review-*) plays a plain
reviewer and writes outbox/review.md (or not), plus a summary.json with a
cost that `status --json` reports."""
import hashlib
import json
import os
import re
import subprocess
import sys
import time

a = sys.argv[1:]
ctl = os.environ["CTL"]
if a[0] == "status":
    assert a[1] == "--json" and len(a) == 3, a
    with open(os.path.join(ctl, "status.log"), "a") as f:
        f.write(a[2] + "\n")
    summary = os.path.join(a[2], "summary.json")
    if not os.path.isfile(summary) or os.path.exists(os.path.join(ctl, "status-fails")):
        sys.stderr.write("Error: no summary.json yet\n")
        sys.exit(1)
    sys.stdout.write(open(summary).read())
    sys.exit(0)
assert a[0] == "run"


def opt(name):
    return a[a.index(name) + 1] if name in a else None


def ctlfile(name, default):
    p = os.path.join(ctl, name)
    return json.load(open(p)) if os.path.exists(p) else default


branch = opt("--branch")
ev = opt("--attach-dir")
reviewer = branch.startswith("sbx-lkml-review-")
# The real launcher refuses an attach dir or handoff outside the scratch root
# (no run dir line, a non-zero exit); so does the stub.
scratch = os.path.join(os.path.realpath("/var/tmp"), "claude-scratch") + os.sep
for path in (ev, a[-1]):
    if path is None and reviewer:
        continue
    if not os.path.realpath(path).startswith(scratch):
        with open(os.path.join(ctl, "judge-refused.log"), "a") as f:
            f.write(path + "\n")
        sys.stderr.write(f"Error: {path} is not under the scratch root\n")
        sys.exit(1)
unit = None
attempt = 1
if reviewer:
    # The runner names a review branch by the blind key only; the stub, like
    # the test, may look the unit up in the key map the reviewer never sees.
    m = re.match(r"^sbx-lkml-review-(j[0-9a-f]+)(?:-r(\d+))?$", branch)
    assert m, f"review branch {branch} is not sbx-lkml-review-<key>[-r<n>]"
    attempt = int(m.group(2) or 1)
    root = os.environ["R"]
    for name in os.listdir(root):
        kp = os.path.join(root, name, "keys.json")
        if os.path.isfile(kp) and m.group(1) in json.load(open(kp)):
            unit = json.load(open(kp))[m.group(1)]["unit"]
    pr = os.path.join(ev, "pr.md") if ev else None
    with open(os.path.join(ctl, "review.log"), "a") as f:
        f.write(json.dumps({"t": time.time(), "branch": branch, "unit": unit, "attempt": attempt,
                            "argv": a, "handoff": open(a[-1]).read(),
                            "attach_files": sorted(os.listdir(ev)) if ev else None,
                            "pr": open(pr).read() if pr and os.path.isfile(pr) else None}) + "\n")
else:
    ctx_path = os.path.join(ev, "context.md")
    ctx = hashlib.sha256(open(ctx_path, "rb").read()).hexdigest() if os.path.isfile(ctx_path) else None
    with open(os.path.join(ctl, "judge.log"), "a") as f:
        f.write(json.dumps({"t": time.time(), "branch": branch, "argv": a, "ev": ev,
                            "ev_files": sorted(os.listdir(ev)), "ctx": ctx}) + "\n")
base = os.path.join(ctl, "reviewruns" if reviewer else "judgeruns")
if os.path.exists(os.path.join(ctl, "rundir-base.json")):
    base = json.load(open(os.path.join(ctl, "rundir-base.json")))
run_dir = os.path.join(base, branch)
os.makedirs(os.path.join(run_dir, "outbox"))
print("starting")
print(f"  run dir:  {run_dir}")
sys.stdout.flush()
nofile = os.path.exists(os.path.join(ctl, "judge-nofile-always")) or (
    os.path.exists(os.path.join(ctl, "judge-nofile-first")) and not re.search(r"-r\d+$", branch))


def finish_review():
    """What a plain reviewer leaves behind: review.md (unless steered not
    to), the run's summary.json, then exit-code."""
    case, arm, rep = unit.split(".")
    rep = int(rep)
    fail = ctlfile("review-fail.json", {}).get(unit)
    mode = fail["mode"] if fail and attempt <= fail["until_attempt"] else None
    outcome = ctlfile("outcome.json", {}).get(f"{case}.{arm}", ["missed"] * 99)[rep - 1]
    blocking = ctlfile("blocking.json", {}).get(f"{case}.{arm}", [[]] * 99)[rep - 1]
    raised = ctlfile("raised.json", {}).get(f"{case}.{arm}", ["blocking"] * 99)[rep - 1]
    review = os.path.join(run_dir, "outbox", "review.md")
    if mode == "empty":
        open(review, "w").close()
    elif mode != "noreview":
        open(review, "w").write(f"From: not-a-header\n\nReview text.\noutcome: {outcome}\n"
                                f"raised: {raised}\nblocking: {','.join(blocking)}\n")
    codex = opt("--harness") == "codex"
    summary = {"exit_code": 0, "cost_usd": None if codex else 2.5,
               "total_cost_usd": None if codex else 2.5, "duration_seconds": 100 + rep,
               "usage": {"input_tokens": 1000, "output_tokens": 200}}
    json.dump(summary, open(os.path.join(run_dir, "summary.json"), "w"))
    fetch_branch()
    open(os.path.join(run_dir, "exit-code"), "w").write("0\n")


def fetch_branch():
    # Like the real launcher, the run's branch is fetched back into the
    # project before the run ends.
    for _ in range(20):
        if subprocess.run(["git", "-C", a[-2], "branch", "-f", "--", branch, opt("--checkout")],
                          capture_output=True).returncode == 0:
            break
        time.sleep(0.05)


def finish():
    """What the judge run itself leaves behind: score files, then exit-code."""
    if reviewer:
        finish_review()
        return
    if not nofile:
        body = open(os.path.join(ev, "review.md")).read()
        outcome = re.search(r"^outcome: (\S+)", body, re.M).group(1)
        blocking = [b for b in re.search(r"^blocking: (.*)$", body, re.M).group(1).split(",") if b]
        raised = re.search(r"^raised: (\S+)", body, re.M)
        ids = re.findall(r"^## (\S+)", open(os.path.join(ev, "defects.md")).read(), re.M)
        score = {"defects": {i: {"score": outcome, "quote": "q",
                                 "raised_as": raised.group(1) if raised else "blocking"} for i in ids},
                 "verdict": "Changes-Requested",
                 "other_blocking": [{"point": "p", "call": c, "raised_as": "blocking"} for c in blocking]}
        json.dump(score, open(os.path.join(run_dir, "outbox", "score.json"), "w"))
        open(os.path.join(run_dir, "outbox", "score.md"), "w").write("score\n")
    fetch_branch()
    open(os.path.join(run_dir, "exit-code"), "w").write("0\n")


# review-unfinished.json: units whose first N attempts outlive the
# launcher's --wait-timeout: it gives up, the run never writes exit-code.
if reviewer and attempt <= ctlfile("review-unfinished.json", {}).get(unit, 0):
    sys.exit(1)

# judge-detach.json / review-detach.json (seconds): like the real launcher,
# the run is detached and outlives this watcher; the watcher waits for its
# exit-code.
detach = os.path.join(ctl, "review-detach.json" if reviewer else "judge-detach.json")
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
