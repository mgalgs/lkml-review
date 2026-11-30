#!/usr/bin/env python3
"""Stub for lkml-replay.sh: writes a canned replay.json, reply and summary."""
import json
import os
import re
import subprocess
import sys
import time
import uuid

a = sys.argv[1:]


def opt(name):
    return a[a.index(name) + 1] if name in a else None


ctl = os.environ["CTL"]
work = opt("--work-dir")
if "--prepare-only" in a:
    os.makedirs(work)
    json.dump({"prepared": True}, open(os.path.join(work, "replay.json"), "w"))
    print(work)
    sys.exit(0)

base = os.path.basename(work)
# The runner names a work dir by the blind key only; the stub, like the test,
# may look the unit up in the key map the seat itself never sees.
m = re.match(r"^(j[0-9a-f]+)-a(\d+)$", base)
assert m, f"work dir {base} is not <key>-a<n>"
key, attempt = m.group(1), int(m.group(2))
unit = None
root = os.environ["R"]
for name in os.listdir(root):
    kp = os.path.join(root, name, "keys.json")
    if os.path.isfile(kp) and key in json.load(open(kp)):
        unit = json.load(open(kp))[key]["unit"]
case, arm, rep = unit.split(".")
rep = int(rep)
k8s = "--k8s" in a
resumed_args = "--session-id" in a
prev = "--session-previous-target" in a


def ctlfile(name, default):
    p = os.path.join(ctl, name)
    return json.load(open(p)) if os.path.exists(p) else default


with open(os.path.join(ctl, "replay.log"), "a") as f:
    f.write(json.dumps({"t": time.time(), "unit": unit, "attempt": attempt, "ref": opt("--personas-ref"),
                        "k8s": k8s, "argv": a}) + "\n")
time.sleep(float(ctlfile("replay-sleep.json", 0)))
export = json.load(open(opt("--export")))
source_tid = export["thread"]
fail = ctlfile("replay-fail.json", {}).get(unit)
failing = bool(fail) and attempt <= fail["until_attempt"]
mode = fail["mode"] if failing else None
tid = str(uuid.uuid4()) if k8s else source_tid
if unit in ctlfile("tid-is-source.json", []):
    tid = source_tid
os.makedirs(os.path.join(work, "mail", "threads", tid))
state = os.path.join(work, "mail", ".postmaster", "state", tid, "core", "-work-clone")
os.makedirs(state)
open(os.path.join(state, "sid.jsonl"), "w").write("TRANSCRIPT-MARKER-1 seeded live session\n")
outcome = ctlfile("outcome.json", {}).get(f"{case}.{arm}", ["missed"] * 99)[rep - 1]
blocking = ctlfile("blocking.json", {}).get(f"{case}.{arm}", [[]] * 99)[rep - 1]
reply = os.path.join(work, "mail", "threads", tid, "004-" + str(uuid.uuid4()) + ".msg")
open(reply, "w").write("From: @core\nTo: @author\nSubject: re: series\n\n"
                       f"Review text.\noutcome: {outcome}\nblocking: {','.join(blocking)}\n")
run_dir = os.path.join(ctl, "runs", base)
os.makedirs(run_dir)
summary = {"cost_usd": 1.5, "usage": {"output_tokens": 1000}, "duration_seconds": 60}
json.dump(summary, open(os.path.join(run_dir, "summary.json"), "w"))
open(os.path.join(run_dir, "fs-argv"), "wb").write(b"fork-sandbox\0--model\0opus\0")
if k8s:
    kd = os.path.join(ctl, "k8s", base)
    os.makedirs(kd)
    json.dump(summary, open(os.path.join(kd, "summary.json"), "w"))
    with open(os.path.join(kd, "events.jsonl"), "w") as f:
        f.write(json.dumps({"type": "system", "subtype": "init", "model": "opus"}) + "\n")
        f.write(json.dumps({"type": "result", "modelUsage": {"opus": {"contextWindow": 1000000}}}) + "\n")
    open(os.path.join(run_dir, "k8s-run-dir"), "w").write(kd)
project = opt("--project")
head = subprocess.check_output(["git", "-C", project, "rev-parse", "HEAD"], text=True).strip()
subprocess.check_call(["git", "-C", project, "update-ref", f"refs/fork-sandbox/review/{tid}/head-1", head])
os.makedirs(os.path.join(work, "mail", ".postmaster"), exist_ok=True)
if k8s:
    # The postmaster's run record names the wake branch, which a k8s wake
    # fetches back into the project.
    runs = os.path.join(work, "mail", ".postmaster", "runs")
    os.makedirs(runs, exist_ok=True)
    branch = f"sbx-mail-{tid[:8]}-core-1"
    open(os.path.join(runs, "r1.env"), "w").write(f"AGENT=core\nBRANCH={branch}\nRUN_DIR={run_dir}\n")
    subprocess.check_call(["git", "-C", project, "branch", "-f", branch, head])
    if unit in ctlfile("rogue-branch.json", []):
        open(os.path.join(runs, "r2.env"), "w").write("AGENT=core\nBRANCH=keep-me\n")
rtm = opt("--review-target-mode") or "follow"
upstream_ref = {"expected_sha": None, "received": False, "received_sha": None, "launches": 1 if k8s else 0,
                "local_seat_event": False, "matches_seed": True}
if rtm == "sets":
    upstream_ref.update(expected_sha=head, received=mode != "noupstream",
                        received_sha=head if mode != "noupstream" else None, matches_seed=mode != "noupstream")
if prev and mode != "nostaged":
    open(os.path.join(work, "postmaster.log"), "w").write(f"pm previous-transcript thread={tid[:8]} agent=core staged=yes\n")
rj = {"thread": tid, "source_thread": source_tid, "exit_status": 0, "reply_path": reply, "run_dir": run_dir,
      "personas_ref": opt("--personas-ref"), "prepared": False, "model": opt("--model"),
      "faithful": (mode != "unfaithful") if resumed_args else None,
      "resumed": bool(resumed_args and not prev), "cli_version": "9.9.9", "fork_sandbox_commit": "unknown",
      "upstream_head_seeded": None, "review_target_mode": rtm, "upstream_ref": upstream_ref}
json.dump(rj, open(os.path.join(work, "replay.json"), "w"))
sys.stderr.write("TRANSCRIPT-MARKER-2 printed by a careless stub\n")
if mode == "exit":
    sys.stderr.write("Error: stub wake failed\n")
    sys.exit(4)
sys.exit(0)
