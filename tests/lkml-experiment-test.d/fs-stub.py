#!/usr/bin/env python3
"""Stub for `fork-sandbox run`, `fork-sandbox status --json` and
`fork-sandbox stop`.

A run on a judge branch (sbx-lkml-judge-*) writes a canned score.json to
its outbox; a run on a review branch (sbx-lkml-review-*) plays a plain
reviewer and writes outbox/review.md (or not), plus a summary.json with a
cost that `status --json` reports.

It ends a run in the real runner's order: the runner's pid in <run-dir>/pid
from the start, exit-code as soon as the agent is done, then the branch
fetched back into the project, then summary.json last. run-tail.json
(seconds) stretches the gap between exit-code and the rest, the window in
which exit-code is on disk but the run is not over. Like the real
`status --json`, a run dir with no summary.json yet gets a state-only
stand-in and exit 0, not an error.

Like the real launcher, it refuses --model-endpoint unless the run is
--harness pi --network sealed. A pi run reports a zero cost. review-hold.json
(seconds) keeps a review run going before it writes review.md, so a test
can see how many ran at once; review-end.log records when each one ended."""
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
    if os.path.exists(os.path.join(ctl, "status-fails")):
        sys.stderr.write("Error: cannot read the run\n")
        sys.exit(1)
    if not os.path.isfile(summary):
        state = "replied" if os.path.isfile(os.path.join(a[2], "exit-code")) else "working"
        json.dump({"state": state, "branch": os.path.basename(a[2]),
                   "reply_file": os.path.join(a[2], "outbox", "reply.md")}, sys.stdout)
        sys.exit(0)
    sys.stdout.write(open(summary).read())
    sys.exit(0)
if a[0] == "stop":
    # Like the real verb: end the runner, let its teardown write exit-code
    # and summary.json, and return once it is gone.
    run_dir = a[-1]
    with open(os.path.join(ctl, "stop.log"), "a") as f:
        f.write(run_dir + "\n")
    pid = int(open(os.path.join(run_dir, "pid")).read())
    try:
        os.kill(pid, 9)
    except ProcessLookupError:
        pass
    while True:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            break
        time.sleep(0.02)
    if not os.path.exists(os.path.join(run_dir, "exit-code")):
        open(os.path.join(run_dir, "exit-code"), "w").write("143\n")
    # The stopped run's teardown fetches its branch back, as a finished one's does.
    run = json.load(open(os.path.join(run_dir, "stub-run.json")))
    subprocess.run(["git", "-C", run["project"], "branch", "-f", "--", run["branch"], run["checkout"]],
                   capture_output=True)
    json.dump({"exit_code": 143, "end_reason": "stopped"}, open(os.path.join(run_dir, "summary.json"), "w"))
    sys.exit(0)
assert a[0] == "run"


def opt(name):
    return a[a.index(name) + 1] if name in a else None


def ctlfile(name, default):
    p = os.path.join(ctl, name)
    return json.load(open(p)) if os.path.exists(p) else default


branch = opt("--branch")
if "--model-endpoint" in a and (opt("--harness") != "pi" or opt("--network") != "sealed"):
    with open(os.path.join(ctl, "endpoint-refused.log"), "a") as f:
        f.write(json.dumps(a) + "\n")
    sys.stderr.write("Error: --model-endpoint needs --harness pi --network sealed\n")
    sys.exit(2)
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
json.dump({"project": a[-2], "branch": branch, "checkout": opt("--checkout")},
          open(os.path.join(run_dir, "stub-run.json"), "w"))
print("starting")
print(f"  run dir:  {run_dir}")
sys.stdout.flush()
nofile = os.path.exists(os.path.join(ctl, "judge-nofile-always")) or (
    os.path.exists(os.path.join(ctl, "judge-nofile-first")) and not re.search(r"-r\d+$", branch))


def write_pid():
    open(os.path.join(run_dir, "pid"), "w").write(f"{os.getpid()}\n")


def end_run(summary):
    """The real runner's tail: exit-code first, then (after run-tail.json
    seconds) the branch fetched back, then summary.json last."""
    open(os.path.join(run_dir, "exit-code"), "w").write("0\n")
    time.sleep(ctlfile("run-tail.json", 0))
    fetch_branch()
    json.dump(summary, open(os.path.join(run_dir, "summary.json"), "w"))


def finish_review():
    """What a plain reviewer leaves behind: review.md (unless steered not
    to), then the run's tail with a summary.json carrying its cost."""
    case, arm, rep = unit.split(".")
    rep = int(rep)
    fail = ctlfile("review-fail.json", {}).get(unit)
    mode = fail["mode"] if fail and attempt <= fail["until_attempt"] else None
    outcome = ctlfile("outcome.json", {}).get(f"{case}.{arm}", ["missed"] * 99)[rep - 1]
    blocking = ctlfile("blocking.json", {}).get(f"{case}.{arm}", [[]] * 99)[rep - 1]
    raised = ctlfile("raised.json", {}).get(f"{case}.{arm}", ["blocking"] * 99)[rep - 1]
    time.sleep(ctlfile("review-hold.json", 0))
    review = os.path.join(run_dir, "outbox", "review.md")
    if mode == "empty":
        open(review, "w").close()
    elif mode != "noreview":
        open(review, "w").write(f"From: not-a-header\n\nReview text.\noutcome: {outcome}\n"
                                f"raised: {raised}\nblocking: {','.join(blocking)}\n")
    cost = {"codex": None, "pi": 0}.get(opt("--harness"), 2.5)
    summary = {"exit_code": 0, "cost_usd": cost,
               "total_cost_usd": cost, "duration_seconds": 100 + rep,
               "usage": {"input_tokens": 1000, "output_tokens": 200}}
    end_run(summary)
    with open(os.path.join(ctl, "review-end.log"), "a") as f:
        f.write(json.dumps({"t": time.time(), "branch": branch, "unit": unit}) + "\n")


def fetch_branch():
    # Like the real launcher, the run's branch is fetched back into the
    # project before the run ends.
    for _ in range(20):
        if subprocess.run(["git", "-C", a[-2], "branch", "-f", "--", branch, opt("--checkout")],
                          capture_output=True).returncode == 0:
            break
        time.sleep(0.05)


def finish():
    """What the judge run itself leaves behind: score files, then the run's tail."""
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
    end_run({"exit_code": 0})


def detach_run():
    """Fork the run off like the real launcher does; the child is the
    runner, with its own pid in <run-dir>/pid. Returns in the child only."""
    sys.stdout.flush()
    child = os.fork()
    if child == 0:
        os.setsid()
        # A detached run does not hold the watcher's stdout open.
        null = os.open(os.devnull, os.O_RDWR)
        for fd in (0, 1, 2):
            os.dup2(null, fd)
        write_pid()
        return
    while not os.path.exists(os.path.join(run_dir, "pid")):
        time.sleep(0.01)
    return child


# review-unfinished.json: units whose first N attempts outlive the
# launcher's --wait-timeout: it gives up (exit 124) and leaves the run going,
# until something stops it.
if reviewer and attempt <= ctlfile("review-unfinished.json", {}).get(unit, 0):
    if detach_run() is None:
        time.sleep(3600)
        os._exit(0)
    sys.exit(124)

# judge-detach.json / review-detach.json (seconds): like the real launcher,
# the run is detached and outlives this watcher; the watcher waits for its
# exit-code.
detach = os.path.join(ctl, "review-detach.json" if reviewer else "judge-detach.json")
if os.path.exists(detach):
    delay = json.load(open(detach))
    if detach_run() is None:
        time.sleep(delay)
        finish()
        os._exit(0)
    # The real watcher returns once the run is over, not at its exit-code.
    while not os.path.exists(os.path.join(run_dir, "summary.json")):
        time.sleep(0.05)
    sys.exit(0)
write_pid()
finish()
