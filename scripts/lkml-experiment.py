#!/usr/bin/env python3
"""lkml-experiment.py -- run pre-registered replay experiments unattended.

Usage:
  lkml-experiment.py [--root DIR] run [--replay-concurrency N] [--judge-concurrency N]
  lkml-experiment.py [--root DIR] status
  lkml-experiment.py [--root DIR] report NAME
  lkml-experiment.py [--root DIR] validate SPEC.yaml

A change to a seat's persona or protocol text counts only when it is
proven: a blind replay of the seat, on the version the panel signed off,
catches the escaped defect with the new text and misses it with the text
that ran. lkml-replay.sh replays one seat once; this script drives many
replays per arm, judges each reply blind, scores, and decides against a
bar written down before the run.

A spec with `mode: plain-review` asks a different question: how often does
one ordinary, whole-PR review catch the defects that escaped the panel?
Its unit is not a replay but one `fork-sandbox run --wait` per case, arm
and rep, told by the spec's (or the arm's own) review_prompt to review
base..head and write outbox/review.md. An arm there is a reviewer
(harness claude or codex, a model, effort or codex_args; or harness pi,
a model and an endpoint: a sealed pi session against that self-hosted
OpenAI-compatible server, `--network sealed --model-endpoint <url>`).
A pi arm spends no paid account, so its launches skip the quota gate;
any arm may set max_concurrency, a cap on its own running reviews inside
the global ones. Neither an arm's label nor a pi arm's endpoint host or
model id may appear in anything a reviewer or judge reads. The reviews go
through the same blind judges, and the report is report-only: per escape
defect, REACHABLE when one arm catches it on at least reachable_min reps.

The root holds everything (--root, or $LKML_EXPERIMENT_ROOT):

  <root>/runner.yaml        optional runner config (see docs/replay.md)
  <root>/queue/*.yaml       one spec per experiment, dropped by the operator
  <root>/<name>/            one experiment: spec.json (the frozen copy, bar
                            included), state/, replays/, scores/, keys.json
                            (blind key -> arm map), results.md

Replay work dirs and the judges' evidence and handoff live under the work
root (runner config work_root, default /var/tmp/claude-scratch/lkml-experiment):

  <work_root>/<key>-a<n>/        a replay attempt's work dir, named by the
                                 blind key so the seat never sees its arm
  <work_root>/judge/<key>/       evidence dirs: rubric, defects, review body only
  <work_root>/judge/prompts/     the judge handoff
  <work_root>/review/<key>/      a plain review's rendered handoff, and its
                                 attach/ dir holding only pr.md (the cover)

fork-sandbox run accepts an --attach-dir and a handoff only under the
scratch root (/var/tmp/claude-scratch/), so `run` and `validate` refuse a
work root outside it; the root itself may live anywhere.

`run` is one long-lived process; it takes the root's lock (a second `run`
refuses), works the queue until every experiment is settled, writes each
report and runs the configured on-settle command once, then exits 0. It
is idempotent: state lives in files, a finished unit is never re-run, and
after a crash a restart re-runs only units with no valid result. The
operator detaches it themselves (setsid nohup ...).

`status` prints counts only, never message contents, and works without the
runner. `report` writes <root>/<name>/results.md and prints the bar's
verdict (PASS / FAIL / INCONCLUSIVE) with its arithmetic. `validate`
checks one spec exactly as `run` would before queueing it.

The replay script and the fork-sandbox command are configuration (runner
config keys replay_script and fork_sandbox_cmd; environment variables
LKML_EXPERIMENT_REPLAY_SCRIPT and LKML_EXPERIMENT_FORK_SANDBOX override
them), so tests stub both. Nothing here prints transcript contents: logs,
status and reports carry ids, exit codes, counts, paths, costs and
verdicts only.

Every judge and plain-review run is cleaned up once its result is
harvested and its retry decided: its run dir is deleted, only inside
fork_runs_root, and the branch it fetched into the project, by its exact
recorded name and only with the runner's own sbx-lkml-judge- or
sbx-lkml-review- prefix. A run cut short by a stop is kept for the restart
to harvest.

Known limit: lkml-replay.sh is launched directly, and a replay's work dir
is deleted after harvest. A runner killed with SIGKILL can leave a replay
process behind; SIGTERM and SIGINT stop children first.
"""

import argparse
import datetime
import fcntl
import hashlib
import json
import os
import random
import re
import shlex
import shutil
import signal
import subprocess
import sys
import threading
import time
import urllib.parse

try:
    import yaml
except ImportError:
    sys.stderr.write(
        "Error: experiment specs are YAML, and parsing them needs the\n"
        "PyYAML python module, which this machine does not have. Install it\n"
        "(commonly packaged as python-yaml or python3-yaml).\n"
    )
    sys.exit(2)

HERE = os.path.dirname(os.path.realpath(__file__))
REPO = os.path.dirname(HERE)
DEFAULT_JUDGE_PROMPT = os.path.join(REPO, "docs", "experiment", "judge-prompt.md")
DEFAULT_WORK_ROOT = "/var/tmp/claude-scratch/lkml-experiment"
# fork-sandbox run refuses an --attach-dir or handoff outside these.
SCRATCH_ROOTS = (os.path.join(os.path.realpath("/var/tmp"), "claude-scratch"),
                 os.path.realpath("/tmp/claude-scratch"))
UUID = re.compile(r"^[0-9a-f-]{36}$")
SHA40 = re.compile(r"^[0-9a-f]{40}$")
IDENT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*$")
NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
SCORES = ("caught", "partly", "missed")
CALLS = ("real", "plausible", "wrong")
NO_DEFECTS_TEXT = (
    "# Defects\n\nThis case is a control: there are no defects to score. "
    "Score no defect ids; still list every blocking point in the review "
    "under `other_blocking`, each with your call.\n"
)


class SpecError(Exception):
    pass


def now():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def log(msg):
    print(f"{now()} {msg}", flush=True)


# ---- YAML ---------------------------------------------------------------------

class DupKeyLoader(yaml.SafeLoader):
    """SafeLoader that refuses duplicate mapping keys."""


def _no_dup_mapping(loader, node, deep=False):
    seen = set()
    for key_node, _ in node.value:
        key = loader.construct_object(key_node, deep=deep)
        if key in seen:
            raise SpecError(f"duplicate key '{key}' (line {key_node.start_mark.line + 1})")
        seen.add(key)
    return yaml.SafeLoader.construct_mapping(loader, node, deep)


DupKeyLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _no_dup_mapping)


def load_yaml(path):
    try:
        with open(path, encoding="utf-8") as f:
            data = yaml.load(f.read(), Loader=DupKeyLoader)
    except OSError as e:
        raise SpecError(f"cannot read {path}: {e.strerror}")
    except yaml.YAMLError as e:
        raise SpecError(f"{path}: not valid YAML: {e}")
    return data


def write_json(path, data):
    tmp = f"{path}.tmp.{os.getpid()}.{threading.get_ident()}"
    with open(tmp, "w") as f:
        json.dump(data, f, indent=1, sort_keys=True)
        f.write("\n")
    os.replace(tmp, path)


def read_json(path, default=None):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


# ---- runner config ------------------------------------------------------------

RUNNER_KEYS = ("replay_script", "fork_sandbox_cmd", "personas_repo", "work_root",
               "quota_gate", "quota_interval", "launch_interval",
               "replay_concurrency", "judge_concurrency", "on_settle",
               "poll_interval", "judge_wait_timeout", "fork_runs_root")


def load_runner_config(root):
    cfg = {"replay_script": os.path.join(HERE, "lkml-replay.sh"),
           "fork_sandbox_cmd": "fork-sandbox", "personas_repo": None,
           "work_root": DEFAULT_WORK_ROOT, "quota_gate": None,
           "quota_interval": 300, "launch_interval": 60,
           "replay_concurrency": 2, "judge_concurrency": 4, "on_settle": None,
           "poll_interval": 1, "judge_wait_timeout": 3600,
           "fork_runs_root": os.path.join(SCRATCH_ROOTS[0], "forks")}
    path = os.path.join(root, "runner.yaml")
    if os.path.exists(path):
        data = load_yaml(path)
        if data is None:
            data = {}
        if not isinstance(data, dict):
            raise SpecError(f"{path}: must be a mapping")
        for k in data:
            if k not in RUNNER_KEYS:
                raise SpecError(f"{path}: unknown key '{k}'")
        cfg.update(data)
    env = os.environ
    if env.get("LKML_EXPERIMENT_REPLAY_SCRIPT"):
        cfg["replay_script"] = env["LKML_EXPERIMENT_REPLAY_SCRIPT"]
    if env.get("LKML_EXPERIMENT_FORK_SANDBOX"):
        cfg["fork_sandbox_cmd"] = env["LKML_EXPERIMENT_FORK_SANDBOX"]
    if env.get("LKML_EXPERIMENT_PERSONAS_REPO"):
        cfg["personas_repo"] = env["LKML_EXPERIMENT_PERSONAS_REPO"]
    if env.get("LKML_EXPERIMENT_WORK_ROOT"):
        cfg["work_root"] = env["LKML_EXPERIMENT_WORK_ROOT"]
    if env.get("LKML_EXPERIMENT_FORK_RUNS_ROOT"):
        cfg["fork_runs_root"] = env["LKML_EXPERIMENT_FORK_RUNS_ROOT"]
    if not cfg["personas_repo"]:
        cfg["personas_repo"] = os.path.dirname(os.path.dirname(os.path.realpath(cfg["replay_script"])))
    for k in ("quota_interval", "launch_interval", "poll_interval", "judge_wait_timeout"):
        if not isinstance(cfg[k], (int, float)) or isinstance(cfg[k], bool) or cfg[k] < 0:
            raise SpecError(f"{path}: {k} must be a non-negative number")
    for k in ("replay_concurrency", "judge_concurrency"):
        if not isinstance(cfg[k], int) or isinstance(cfg[k], bool) or cfg[k] < 1:
            raise SpecError(f"{path}: {k} must be a positive integer")
    return cfg


def check_work_root(cfg):
    """The judges' evidence and handoff are staged under the work root, and
    fork-sandbox run takes them only from under the scratch root."""
    real = os.path.realpath(cfg["work_root"])
    if not any(real.startswith(r + os.sep) for r in SCRATCH_ROOTS):
        raise SpecError(f"work_root {cfg['work_root']} is not under {SCRATCH_ROOTS[0]}/: "
                        "fork-sandbox run refuses judge evidence and handoffs from anywhere else")


def judge_dir(cfg, *parts):
    return os.path.join(cfg["work_root"], "judge", *parts)


def argv_of(value):
    if value is None:
        return None
    if isinstance(value, str):
        return shlex.split(value)
    if isinstance(value, list) and value and all(isinstance(x, str) for x in value):
        return list(value)
    raise SpecError("a command must be a string or a list of strings")


# ---- the bar ------------------------------------------------------------------

BAR_KEYS = ("test_catch_min", "control_catch_max", "escape_fraction", "noise_excess_per_5")


def default_bar(reps):
    return {"test_catch_min": -(-3 * reps // 5),      # ceil(0.6 * reps)
            "control_catch_max": reps // 5,           # floor(0.2 * reps)
            "escape_fraction": 0.5,
            "noise_excess_per_5": 1}


def check_bar(bar, reps, errors):
    if not isinstance(bar, dict):
        errors.append("bar: must be a mapping naming all of " + ", ".join(BAR_KEYS))
        return
    for k in bar:
        if k not in BAR_KEYS:
            errors.append(f"bar: unknown field '{k}'")
    for k in BAR_KEYS:
        if k not in bar:
            errors.append(f"bar: missing field '{k}' (a bar names all its fields or none)")
            continue
        v = bar[k]
        if not isinstance(v, (int, float)) or isinstance(v, bool) or v < 0:
            errors.append(f"bar.{k}: must be a non-negative number")
    if not errors:
        if bar["test_catch_min"] > reps or bar["control_catch_max"] > reps:
            errors.append("bar: a catch threshold exceeds reps")
        if bar["escape_fraction"] > 1:
            errors.append("bar.escape_fraction: at most 1")


# mode plain-review has no PASS/FAIL: it reports which escaped defects any
# one reviewer catches reliably. A defect is reachable when one arm is
# scored `caught` on at least reachable_min reps.
PLAIN_BAR_KEYS = ("report_only", "reachable_min")


def default_plain_bar(reps):
    return {"report_only": True, "reachable_min": -(-3 * reps // 5)}   # ceil(0.6 * reps)


def check_plain_bar(bar, reps, errors):
    if not isinstance(bar, dict):
        errors.append("bar: mode plain-review takes {report_only: true, reachable_min: <int>}")
        return None
    for k in bar:
        if k not in PLAIN_BAR_KEYS:
            errors.append(f"bar: unknown field '{k}' (mode plain-review is report-only)")
    if bar.get("report_only") is not True:
        errors.append("bar.report_only: must be true in mode plain-review")
    out = default_plain_bar(reps)
    if "reachable_min" in bar:
        v = bar["reachable_min"]
        if not isinstance(v, int) or isinstance(v, bool) or v < 1 or v > reps:
            errors.append(f"bar.reachable_min: an integer from 1 to reps ({reps})")
        else:
            out["reachable_min"] = v
    return out


# ---- spec validation ----------------------------------------------------------

SPEC_KEYS = ("name", "seat", "project", "reps", "model", "thinking", "timeout",
             "mode", "k8s", "fork_sandbox", "claude_credentials", "arms",
             "control_arm", "test_arm", "cases", "rubric", "judge_model",
             "judge_prompt", "bar", "seed", "replay_concurrency",
             "judge_concurrency", "launch_interval", "replay_retries",
             "judge_retries", "allow_unmapped_k8s_model", "review_target_mode",
             "review_prompt")
CASE_KEYS = ("id", "kind", "export", "cut", "attachments_dir",
             "allow_missing_attachments", "defects", "review_sha", "session", "context",
             "base_sha", "cover")
# mode plain-review: one ordinary fork-sandbox review of base..head per unit,
# no seat, no thread. The keys that only mean something to a replay are
# refused there, so a spec mixed up between the two fails loudly.
PLAIN = "plain-review"
REPLAY_ONLY_KEYS = ("seat", "fork_sandbox", "k8s", "review_target_mode", "thinking",
                    "model", "claude_credentials", "allow_unmapped_k8s_model",
                    "control_arm", "test_arm")
PLAIN_CASE_KEYS = ("id", "kind", "review_sha", "base_sha", "defects", "cover")
PLAIN_ONLY_CASE_KEYS = ("base_sha", "cover")
PLAIN_ARM_KEYS = ("harness", "model", "effort", "codex_args", "pi_args", "review_prompt",
                  "endpoint", "max_concurrency")
# A pi arm runs sealed against a self-hosted OpenAI-compatible endpoint: it
# spends no paid account, so its launch does not consult the quota gate.
SEALED_HARNESSES = ("pi",)
SESSION_KEYS = ("transcript", "id", "cut", "live_cli_version", "previous_target")


def parse_defect_ids(path):
    """Defect ids: the first token of each `##`/`###` heading in the file."""
    ids = []
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            m = re.match(r"^#{2,3}\s+([A-Za-z][A-Za-z0-9_.-]*)\b", line)
            if m:
                ids.append(m.group(1))
    return ids


def git(repo, *args):
    return subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True)


def first_error_line(text):
    for line in (text or "").splitlines():
        if line.startswith("Error:"):
            return line[:200]
    return ""


def endpoint_error(endpoint):
    """Why a pi arm's endpoint is unusable, or None: an http(s) URL with a host."""
    if endpoint is None:
        return "required for harness pi"
    if not isinstance(endpoint, str) or not endpoint.strip():
        return "a non-empty http:// or https:// URL"
    try:
        u = urllib.parse.urlsplit(endpoint)
        u.port                                    # a malformed port raises
    except ValueError:
        return f"not a URL: {endpoint}"
    if u.scheme not in ("http", "https") or not u.hostname or endpoint != endpoint.strip():
        return f"an http:// or https:// URL with a host, not {endpoint}"
    return None


def endpoint_host(endpoint):
    """host:port of an endpoint URL (no scheme, credentials or path)."""
    u = urllib.parse.urlsplit(endpoint)
    host = f"[{u.hostname}]" if ":" in u.hostname else u.hostname
    return f"{host}:{u.port}" if u.port else host


def sealed(arm):
    return arm.get("harness") in SEALED_HARNESSES


def check_plain_arms(arms, spec, errors, path_of):
    """mode plain-review: an arm is a reviewer, a harness and a model."""
    if not isinstance(arms, dict) or not arms:
        errors.append("arms: at least one arm (a reviewer: harness and model)")
        return
    for label, a in arms.items():
        if not isinstance(label, str) or not IDENT.match(label):
            errors.append(f"arms.{label}: label must be letters, digits, '_' or '-'")
            continue
        where = f"arms.{label}"
        if not isinstance(a, dict):
            errors.append(f"{where}: a mapping with harness and model")
            continue
        for k in a:
            if k not in PLAIN_ARM_KEYS:
                errors.append(f"{where}.{k}: " + ("a replay key; mode plain-review does not take it"
                                                  if k.startswith("personas_") else "unknown key"))
        harness = a.get("harness")
        if harness not in ("claude", "codex", "pi"):
            errors.append(f"{where}.harness: claude, codex or pi")
        # A codex arm may leave its model unset: it then runs on the
        # account's default, which a pinned model can be refused in favour of.
        model = a.get("model")
        if model is None and harness == "codex":
            pass
        elif not isinstance(model, str) or not model.strip():
            errors.append(f"{where}.model: " + (f"required for harness {harness}" if model is None
                                                else "a non-empty string"))
        entry = {"harness": harness, "model": model, "effort": None, "codex_args": None,
                 "pi_args": None, "review_prompt": None, "endpoint": None,
                 "max_concurrency": None}
        mc = a.get("max_concurrency")
        if mc is not None:
            if not isinstance(mc, int) or isinstance(mc, bool) or mc < 1:
                errors.append(f"{where}.max_concurrency: must be an integer >= 1")
            else:
                entry["max_concurrency"] = mc
        endpoint = a.get("endpoint")
        if harness == "pi":
            reason = endpoint_error(endpoint)
            if reason:
                errors.append(f"{where}.endpoint: {reason}")
            else:
                entry["endpoint"] = endpoint
        elif endpoint is not None:
            errors.append(f"{where}.endpoint: only for harness pi")
        if a.get("review_prompt") is not None:
            # This arm's own prompt, over the spec-level one.
            entry["review_prompt"] = path_of(a["review_prompt"], f"{where}.review_prompt")
        for k, owner in (("effort", "claude"), ("codex_args", "codex"), ("pi_args", "pi")):
            if a.get(k) is None:
                continue
            if harness != owner:
                errors.append(f"{where}.{k}: only for harness {owner}")
            elif not isinstance(a[k], str) or not a[k].strip():
                errors.append(f"{where}.{k}: a non-empty string")
            else:
                entry[k] = a[k]
        spec["arms"][label] = entry


def check_plain_case(c, case, where, project, path_of, errors):
    """mode plain-review: a case is a commit range and, optionally, a cover."""
    case.update(base_sha=None, cover=None, context=None, export=None, cut=None, source_thread=None)
    shas = {}
    for k in ("review_sha", "base_sha"):
        v = c.get(k)
        if not (isinstance(v, str) and SHA40.match(v)):
            errors.append(f"{where}.{k}: required, a full 40-hex commit")
        elif project and git(project, "cat-file", "-e", f"{v}^{{commit}}").returncode != 0:
            errors.append(f"{where}.{k}: {v[:12]} is not in the project")
        else:
            shas[k] = v
    if len(shas) == 2:
        if shas["base_sha"] == shas["review_sha"]:
            errors.append(f"{where}: base_sha equals review_sha; there is nothing to review")
        elif git(project, "merge-base", "--is-ancestor", shas["base_sha"], shas["review_sha"]).returncode != 0:
            errors.append(f"{where}: base_sha {shas['base_sha'][:12]} is not an ancestor of "
                          f"review_sha {shas['review_sha'][:12]}")
        else:
            case["review_sha"], case["base_sha"] = shas["review_sha"], shas["base_sha"]
    if c.get("cover") is not None:
        case["cover"] = path_of(c["cover"], f"{where}.cover")


def validate_spec(spec_path, cfg, deep=True):
    """Return (normalized spec, errors). Paths in the result are absolute."""
    errors = []
    base = os.path.dirname(os.path.abspath(spec_path))
    try:
        raw = load_yaml(spec_path)
    except SpecError as e:
        return None, [str(e)]
    if not isinstance(raw, dict):
        return None, [f"{spec_path}: a spec must be a mapping"]
    for k in raw:
        if k not in SPEC_KEYS:
            errors.append(f"unknown key '{k}'")

    def path_of(value, what, kind="file"):
        if not isinstance(value, str) or not value:
            errors.append(f"{what}: a path is required")
            return None
        p = value if os.path.isabs(value) else os.path.join(base, value)
        p = os.path.normpath(p)
        ok = os.path.isfile(p) if kind == "file" else os.path.isdir(p)
        if not ok:
            errors.append(f"{what}: {kind} does not exist: {p}")
            return None
        return p

    def pos_int(key, default=None, allow_zero=False):
        v = raw.get(key, default)
        lo = 0 if allow_zero else 1
        if not isinstance(v, int) or isinstance(v, bool) or v < lo:
            errors.append(f"{key}: must be an integer >= {lo}")
            return default
        return v

    spec = {}
    mode = raw.get("mode")
    plain = mode == PLAIN
    if plain:
        for k in REPLAY_ONLY_KEYS:
            if k in raw:
                errors.append(f"{k}: a replay key; mode {PLAIN} does not take it")
    elif "review_prompt" in raw:
        errors.append(f"review_prompt: only with mode {PLAIN}")
    name = raw.get("name")
    if not isinstance(name, str) or not NAME.match(name):
        errors.append("name: required, letters, digits, '.', '_' or '-'")
    spec["name"] = name
    seat = raw.get("seat")
    if not plain and (not isinstance(seat, str) or not re.match(r"^[a-z][a-z0-9-]*$", seat)):
        errors.append("seat: required, lowercase letters, digits and '-'")
    spec["seat"] = None if plain else seat
    spec["project"] = path_of(raw.get("project"), "project", "dir")
    reps = pos_int("reps", 5)
    spec["reps"] = reps if isinstance(reps, int) else 5
    for key in ("model", "thinking", "judge_model"):
        if plain and key != "judge_model":
            spec[key] = None
            continue
        if not isinstance(raw.get(key), str) or not raw.get(key).strip():
            errors.append(f"{key}: required")
        spec[key] = raw.get(key)
    spec["timeout"] = pos_int("timeout", 3600)
    spec["seed"] = str(raw.get("seed", name))
    for key in ("replay_concurrency", "judge_concurrency"):
        spec[key] = pos_int(key, None) if key in raw else None
    li = raw.get("launch_interval")
    if li is not None and (not isinstance(li, (int, float)) or isinstance(li, bool) or li < 0):
        errors.append("launch_interval: must be a non-negative number")
    spec["launch_interval"] = li
    spec["replay_retries"] = pos_int("replay_retries", 2, allow_zero=True)
    spec["judge_retries"] = pos_int("judge_retries", 2, allow_zero=True)
    spec["allow_unmapped_k8s_model"] = bool(raw.get("allow_unmapped_k8s_model", False))

    if mode not in ("k8s", "host", PLAIN):
        errors.append(f"mode: must be k8s, host or {PLAIN}")
    spec["mode"] = mode
    spec["k8s"] = None
    if mode == "k8s":
        k8s = raw.get("k8s")
        if not isinstance(k8s, dict) or set(k8s) - {"env_file", "seat_image"}:
            errors.append("k8s: mode k8s needs a mapping with env_file and seat_image")
        else:
            env_file = path_of(k8s.get("env_file"), "k8s.env_file")
            image = k8s.get("seat_image")
            if not isinstance(image, str) or not image:
                errors.append("k8s.seat_image: required")
            spec["k8s"] = {"env_file": env_file, "seat_image": image}
    elif mode == "host" and raw.get("k8s"):
        errors.append("k8s: given, but mode is host")
    # The live seat's review-target mode, stated, never inferred: a `sets`
    # (author) seat is handed the thread's upstream head only on a k8s wake,
    # so lkml-replay.sh refuses it on the host.
    rtm = "follow" if plain else raw.get("review_target_mode", "follow")
    if rtm not in ("follow", "sets"):
        errors.append("review_target_mode: must be follow or sets")
    elif rtm == "sets" and mode != "k8s":
        errors.append("review_target_mode: sets needs mode k8s")
    spec["review_target_mode"] = rtm
    fs = None if plain else raw.get("fork_sandbox")
    spec["fork_sandbox"] = None
    if fs is not None:
        if not isinstance(fs, dict) or set(fs) - {"dir", "ref"}:
            errors.append("fork_sandbox: a mapping with dir and ref")
        else:
            d = path_of(fs.get("dir"), "fork_sandbox.dir", "dir")
            ref = fs.get("ref")
            if ref is not None and not (isinstance(ref, str) and SHA40.match(ref)):
                errors.append("fork_sandbox.ref: a full 40-hex commit")
            spec["fork_sandbox"] = {"dir": d, "ref": ref}
    cred = None if plain else raw.get("claude_credentials")
    spec["claude_credentials"] = path_of(cred, "claude_credentials") if cred else None

    # arms
    arms = raw.get("arms")
    spec["arms"] = {}
    if plain:
        check_plain_arms(arms, spec, errors, path_of)
    elif not isinstance(arms, dict) or len(arms) < 2:
        errors.append("arms: at least two arms (a control and a test)")
    else:
        for label, a in arms.items():
            if not isinstance(label, str) or not IDENT.match(label) or "." in label:
                errors.append(f"arms.{label}: label must be letters, digits, '_' or '-'")
                continue
            if not isinstance(a, dict) or set(a) - {"personas_ref", "personas_overlay"} or "personas_ref" not in a:
                errors.append(f"arms.{label}: personas_ref, optionally personas_overlay")
                continue
            r = git(cfg["personas_repo"], "rev-parse", "--verify", f"{a['personas_ref']}^{{commit}}")
            if r.returncode != 0:
                errors.append(f"arms.{label}: personas_ref '{a['personas_ref']}' does not resolve")
                continue
            entry = {"personas_ref": r.stdout.strip(), "personas_overlay": None}
            if a.get("personas_overlay"):
                entry["personas_overlay"] = path_of(a["personas_overlay"], f"arms.{label}.personas_overlay", "dir")
            spec["arms"][label] = entry
    for key in ("control_arm", "test_arm"):
        v = raw.get(key)
        if not plain and v not in (arms if isinstance(arms, dict) else {}):
            errors.append(f"{key}: must name one of the arms")
        spec[key] = None if plain else v
    if not plain and raw.get("control_arm") is not None and raw.get("control_arm") == raw.get("test_arm"):
        errors.append("control_arm and test_arm must differ")
    # The plain reviewer's handoff: {base} and {head} become the case's shas.
    # An arm's own review_prompt overrides the spec's; every arm needs one,
    # and every prompt an arm actually uses must carry both placeholders.
    spec["review_prompt"] = None
    if plain:
        if raw.get("review_prompt") is not None:
            spec["review_prompt"] = path_of(raw["review_prompt"], "review_prompt")
        checked = set()
        for label, a in spec["arms"].items():
            if a["review_prompt"] is None and isinstance(arms, dict) and \
                    isinstance(arms.get(label), dict) and arms[label].get("review_prompt") is not None:
                continue            # its own prompt was refused above
            if a["review_prompt"] is None:
                if raw.get("review_prompt") is None:
                    errors.append(f"arms.{label}: no review_prompt, its own or the spec's")
                    continue
                a["review_prompt"] = spec["review_prompt"]
            rp = a["review_prompt"]
            if rp is None or rp in checked:
                continue
            checked.add(rp)
            text = open(rp, encoding="utf-8", errors="replace").read()
            for ph in ("{base}", "{head}"):
                if ph not in text:
                    errors.append(f"review_prompt: {rp} has no {ph} placeholder")

    # rubric, judge prompt, bar
    spec["rubric"] = path_of(raw.get("rubric"), "rubric")
    jp = raw.get("judge_prompt")
    spec["judge_prompt"] = path_of(jp, "judge_prompt") if jp else DEFAULT_JUDGE_PROMPT
    if not jp and not os.path.isfile(DEFAULT_JUDGE_PROMPT):
        errors.append(f"judge prompt missing: {DEFAULT_JUDGE_PROMPT}")
    if plain:
        if raw.get("bar") is not None:
            spec["bar"] = check_plain_bar(raw["bar"], spec["reps"], errors)
            spec["bar_source"] = "spec"
        else:
            spec["bar"] = default_plain_bar(spec["reps"])
            spec["bar_source"] = "default"
    elif "bar" in raw and raw["bar"] is not None:
        check_bar(raw["bar"], spec["reps"], errors)
        spec["bar"] = dict(raw["bar"]) if isinstance(raw["bar"], dict) else None
        spec["bar_source"] = "spec"
    else:
        spec["bar"] = default_bar(spec["reps"])
        spec["bar_source"] = "default"

    # cases
    cases = raw.get("cases")
    spec["cases"] = []
    if not isinstance(cases, list) or not cases:
        errors.append("cases: at least one case")
        cases = []
    seen_ids = set()
    prepare = []
    for i, c in enumerate(cases):
        where = f"cases[{i}]"
        if not isinstance(c, dict):
            errors.append(f"{where}: must be a mapping")
            continue
        for k in c:
            if k not in CASE_KEYS:
                errors.append(f"{where}: unknown key '{k}'")
        cid = c.get("id")
        if not isinstance(cid, str) or not IDENT.match(cid):
            errors.append(f"{where}.id: letters, digits, '_' or '-'")
            continue
        where = f"case {cid}"
        for k in c:
            if plain and k in CASE_KEYS and k not in PLAIN_CASE_KEYS:
                errors.append(f"{where}.{k}: a replay key; mode {PLAIN} does not take it")
            elif not plain and k in PLAIN_ONLY_CASE_KEYS:
                errors.append(f"{where}.{k}: only with mode {PLAIN}")
        if cid in seen_ids:
            errors.append(f"{where}: duplicate id")
        seen_ids.add(cid)
        kind = c.get("kind")
        if kind not in ("escape", "control"):
            errors.append(f"{where}.kind: escape or control")
        case = {"id": cid, "kind": kind, "defect_ids": [], "defects": None,
                "attachments_dir": None, "allow_missing_attachments": bool(c.get("allow_missing_attachments", False)),
                "session": None, "review_sha": None}
        if kind == "escape":
            case["defects"] = path_of(c.get("defects"), f"{where}.defects")
            if case["defects"]:
                ids = parse_defect_ids(case["defects"])
                if not ids:
                    errors.append(f"{where}.defects: no defect ids (a `## <id>` heading per defect)")
                if len(set(ids)) != len(ids):
                    errors.append(f"{where}.defects: duplicate defect ids")
                case["defect_ids"] = ids
        elif kind == "control" and c.get("defects"):
            errors.append(f"{where}.defects: a control case has none")
        if plain:
            check_plain_case(c, case, where, spec["project"], path_of, errors)
            spec["cases"].append(case)
            continue
        case["export"] = path_of(c.get("export"), f"{where}.export")
        cut = c.get("cut")
        if not isinstance(cut, int) or isinstance(cut, bool) or cut < 1:
            errors.append(f"{where}.cut: a positive integer")
        case["cut"] = cut
        if c.get("attachments_dir"):
            case["attachments_dir"] = path_of(c["attachments_dir"], f"{where}.attachments_dir", "dir")
        # The thread as it stood at the cut, for the judge to check the
        # review's claims about the discussion against. Per case, so every
        # arm's judge reads the same bytes.
        case["context"] = path_of(c["context"], f"{where}.context") if c.get("context") is not None else None
        s = c.get("session")
        if s is not None:
            if not isinstance(s, dict) or set(s) - set(SESSION_KEYS):
                errors.append(f"{where}.session: keys {', '.join(SESSION_KEYS)}")
            else:
                for k in ("transcript", "id", "cut", "live_cli_version"):
                    if not s.get(k):
                        errors.append(f"{where}.session.{k}: required")
                tr = path_of(s.get("transcript"), f"{where}.session.transcript") if s.get("transcript") else None
                pt = s.get("previous_target")
                if pt is not None and not (isinstance(pt, str) and SHA40.match(pt)):
                    errors.append(f"{where}.session.previous_target: a full 40-hex commit")
                elif pt is not None and rtm == "sets":
                    errors.append(f"{where}.session.previous_target: not with review_target_mode sets; "
                                  "the live postmaster never starts a sets seat fresh, it always resumes")
                case["session"] = {"transcript": tr, "id": s.get("id"), "cut": s.get("cut"),
                                   "live_cli_version": str(s.get("live_cli_version", "")),
                                   "previous_target": pt}
        # export contents: thread, contiguous cut, addressed to the seat, review sha
        exp = None
        if case["export"]:
            exp = read_json(case["export"])
            if not isinstance(exp, dict) or not isinstance(exp.get("messages"), list):
                errors.append(f"{where}.export: not a thread export")
                exp = None
        case["source_thread"] = exp.get("thread") if exp else None
        if exp and isinstance(cut, int) and not isinstance(cut, bool):
            msgs = exp["messages"]
            if cut < 1 or cut > len(msgs):
                errors.append(f"{where}.cut: beyond the export ({len(msgs)} messages)")
            else:
                trig = msgs[cut - 1]
                addr = (trig.get("to") or []) + (trig.get("cc") or [])
                if isinstance(seat, str) and "@" + seat not in addr:
                    errors.append(f"{where}: cut {cut} is not addressed to @{seat}")
                hdr = dict(tuple(h) for h in trig.get("headers", []) if isinstance(h, list) and len(h) == 2)
                sha = c.get("review_sha")
                if sha is None:
                    value = hdr.get("X-Review-Target", "")
                    sha = value.split()[-1] if value.split() else ""
                    if not SHA40.match(sha):
                        errors.append(f"{where}: the cut message has no usable X-Review-Target; give review_sha")
                elif not (isinstance(sha, str) and SHA40.match(sha)):
                    errors.append(f"{where}.review_sha: a full 40-hex commit")
                if isinstance(sha, str) and SHA40.match(sha) and spec["project"]:
                    if git(spec["project"], "cat-file", "-e", f"{sha}^{{commit}}").returncode != 0:
                        errors.append(f"{where}: review sha {sha[:12]} is not in the project")
                    else:
                        case["review_sha"] = sha
        spec["cases"].append(case)
        prepare.append(case)
    if cases and not any(c["kind"] == "escape" for c in spec["cases"]):
        errors.append("cases: the bar needs at least one escape case")

    # leak check: no arm's personas ref in anything the judge reads. A plain
    # review's arms have no ref; their labels must not appear, as a word, in
    # anything the reviewer or the judge reads.
    seen_by_units = [spec["rubric"]] + sorted({a["review_prompt"] for a in spec["arms"].values()
                                               if a.get("review_prompt")}) + [
        c[k] for c in spec["cases"] for k in ("defects", "context", "cover") if c.get(k)]
    for path in seen_by_units:
        if path:
            text = open(path, encoding="utf-8", errors="replace").read()
            for label, a in spec["arms"].items():
                if a.get("personas_ref") and a["personas_ref"] in text:
                    errors.append(f"{path}: names arm '{label}'s personas ref; the judge must not see it")
                if plain and re.search(r"(?<![A-Za-z0-9_-])" + re.escape(label) + r"(?![A-Za-z0-9_-])", text):
                    errors.append(f"{path}: names arm '{label}'; no reviewer or judge may see an arm label")
                # A self-hosted arm is as identifiable by its server or its
                # model as by its label: neither may appear, even in part
                # of a longer word.
                if plain and a.get("endpoint"):
                    host = urllib.parse.urlsplit(a["endpoint"]).hostname
                    if host.lower() in text.lower():
                        errors.append(f"{path}: names arm '{label}'s endpoint host; "
                                      "no reviewer or judge may see it")
                    if a.get("model") and a["model"].lower() in text.lower():
                        errors.append(f"{path}: names arm '{label}'s model; no reviewer or judge may see it")

    if deep and not errors and not plain:
        errors.extend(prepare_check(spec, cfg))
    return (spec if not errors else None), errors


def replay_argv(spec, case, arm, work, cfg, extra=()):
    a = spec["arms"][arm]
    argv = [cfg["replay_script"], "--export", case["export"], "--cut", str(case["cut"]),
            "--seat", spec["seat"], "--personas-ref", a["personas_ref"],
            "--project", spec["project"], "--model", spec["model"],
            "--thinking", spec["thinking"], "--timeout", str(spec["timeout"]),
            "--work-dir", work,
            "--review-target-mode", spec.get("review_target_mode", "follow")]
    if a["personas_overlay"]:
        argv += ["--personas-overlay", a["personas_overlay"]]
    if case["attachments_dir"]:
        argv += ["--attachments-dir", case["attachments_dir"]]
    if case["allow_missing_attachments"]:
        argv.append("--allow-missing-attachments")
    if spec["fork_sandbox"]:
        argv += ["--fork-sandbox", spec["fork_sandbox"]["dir"]]
        if spec["fork_sandbox"]["ref"]:
            argv += ["--fork-sandbox-ref", spec["fork_sandbox"]["ref"]]
    if spec["claude_credentials"]:
        argv += ["--claude-credentials", spec["claude_credentials"]]
    s = case["session"]
    if s:
        argv += ["--session-transcript", s["transcript"], "--session-id", str(s["id"]),
                 "--session-cut", str(s["cut"]), "--live-cli-version", s["live_cli_version"]]
        if s["previous_target"]:
            argv += ["--session-previous-target", s["previous_target"]]
    if spec["mode"] == "k8s":
        argv += ["--k8s", "--k8s-env", spec["k8s"]["env_file"], "--seat-image", spec["k8s"]["seat_image"]]
        if spec["allow_unmapped_k8s_model"]:
            argv.append("--allow-unmapped-k8s-model")
    return argv + list(extra)


def safe_rmtree(path, under):
    """Remove path only if it is a real directory strictly inside `under`."""
    real = os.path.realpath(path)
    base = os.path.realpath(under)
    if real == base or not real.startswith(base + os.sep) or os.path.islink(path):
        raise RuntimeError(f"refusing to remove {path}: not inside {under}")
    shutil.rmtree(real, ignore_errors=True)


# The branches this runner names for its own fork-sandbox runs. Cleanup
# deletes a branch only by its exact recorded name, and only with one of
# these prefixes: never by pattern.
RUNNER_BRANCH_PREFIXES = ("sbx-lkml-judge-", "sbx-lkml-review-")


def cleanup_run(exp, cfg, stop, run_dir, branch):
    """Delete one harvested fork-sandbox run: its run dir, only inside
    fork-sandbox's own runs root, and the branch it fetched into the
    project, by its exact recorded name. Each step is independent: a failure
    is noted and the next one still runs. Returns notes for the unit state."""
    notes = []
    try:
        if run_dir and os.path.isdir(run_dir):
            if stop.protected(run_dir, exp, cfg):
                notes.append("run dir kept: protected")
            elif not run_over(run_dir):
                # A run still going, or still in the tail after its
                # exit-code (fetch-back, summary.json): never pull its dir
                # out from under it.
                notes.append("run dir kept: run not finished")
            else:
                safe_rmtree(run_dir, cfg["fork_runs_root"])
                notes.append("run dir removed")
    except Exception as e:
        notes.append(f"run dir kept: {type(e).__name__}")
    try:
        if not branch:
            pass
        elif not (isinstance(branch, str) and branch.startswith(RUNNER_BRANCH_PREFIXES)
                  and re.match(r"^[A-Za-z0-9._-]+$", branch) and ".." not in branch):
            notes.append("branch kept: not the runner's")
        elif git(exp.spec["project"], "show-ref", "--verify", "--quiet", f"refs/heads/{branch}").returncode != 0:
            notes.append("branch absent")
        elif git(exp.spec["project"], "branch", "-D", "--", branch).returncode == 0:
            notes.append("branch deleted")
        else:
            notes.append("branch kept: git branch -D failed")
    except Exception as e:
        notes.append(f"branch kept: {type(e).__name__}")
    return notes


def prepare_check(spec, cfg):
    """Run the replay script's --prepare-only once per case and arm."""
    errors = []
    os.makedirs(cfg["work_root"], exist_ok=True)
    for case in spec["cases"]:
        for arm_index, arm in enumerate(spec["arms"]):
            # Indexed, not labelled: nothing under the work root names an arm.
            work = os.path.join(cfg["work_root"], f"validate-{os.getpid()}-{case['id']}-{arm_index}")
            argv = replay_argv(spec, case, arm, work, cfg, ["--prepare-only"])
            try:
                r = subprocess.run(argv, capture_output=True, text=True, timeout=300)
                if r.returncode != 0:
                    errors.append(f"case {case['id']} arm {arm}: --prepare-only exited {r.returncode} "
                                  f"{first_error_line(r.stderr)}".strip())
            except (OSError, subprocess.TimeoutExpired) as e:
                errors.append(f"case {case['id']} arm {arm}: --prepare-only did not run: {type(e).__name__}")
            finally:
                if os.path.isdir(work):
                    safe_rmtree(work, cfg["work_root"])
    return errors


# ---- experiment directory -----------------------------------------------------

class Experiment:
    def __init__(self, root, name):
        self.root = root
        self.name = name
        self.dir = os.path.join(root, name)
        self.spec = read_json(os.path.join(self.dir, "spec.json"))
        self.keys = read_json(os.path.join(self.dir, "keys.json")) or {}

    def p(self, *parts):
        return os.path.join(self.dir, *parts)

    @property
    def reps(self):
        return self.spec["reps"]

    def case(self, cid):
        return next(c for c in self.spec["cases"] if c["id"] == cid)

    def unit_ids(self):
        return [f"{c['id']}.{a}.{r}" for c in self.spec["cases"] for a in self.spec["arms"]
                for r in range(1, self.reps + 1)]

    def replay_state(self, uid):
        return read_json(self.p("state", "replay", f"{uid}.json"), {})

    def judge_state(self, key):
        return read_json(self.p("state", "judge", f"{key}.json"), {})

    def save_replay(self, uid, st):
        write_json(self.p("state", "replay", f"{uid}.json"), st)

    def save_judge(self, key, st):
        write_json(self.p("state", "judge", f"{key}.json"), st)

    def key_of(self, uid):
        for k, v in self.keys.items():
            if v["unit"] == uid:
                return k
        raise KeyError(uid)

    def settled_marker(self):
        return self.p("settled.json")


def init_experiment(root, spec, raw_text):
    """Create the experiment dir: frozen spec copy (bar included), key map."""
    d = os.path.join(root, spec["name"])
    os.makedirs(os.path.join(d, "state", "replay"), exist_ok=True)
    os.makedirs(os.path.join(d, "state", "judge"), exist_ok=True)
    os.makedirs(os.path.join(d, "replays"), exist_ok=True)
    os.makedirs(os.path.join(d, "scores"), exist_ok=True)
    spec = dict(spec)
    spec["source_sha256"] = hashlib.sha256(raw_text).hexdigest()
    spec["started"] = now()
    write_json(os.path.join(d, "spec.json"), spec)
    # Opaque judge keys from a seeded shuffle; the key -> unit map lives here,
    # outside every evidence dir. The shuffle order is also the launch order.
    exp = Experiment(root, spec["name"])
    units = exp.unit_ids()
    rng = random.Random(spec["seed"])
    order = units[:]
    rng.shuffle(order)
    keys = {}
    for rank, uid in enumerate(order):
        key = "j" + hashlib.sha256(f"{spec['name']}\0{spec['seed']}\0{uid}".encode()).hexdigest()[:10]
        keys[key] = {"unit": uid, "rank": rank}
    if len(keys) != len(units):
        raise SpecError("judge key collision; change the spec's seed")
    write_json(os.path.join(d, "keys.json"), keys)
    return Experiment(root, spec["name"])


# ---- replay unit --------------------------------------------------------------

def event_meta(run_dir):
    """Launch model, init model and context window; metadata only."""
    meta = {"launch_model": None, "init_model": None, "context_window": None}
    if not run_dir or not os.path.isdir(run_dir):
        return meta, None
    argv_file = os.path.join(run_dir, "fs-argv")
    if os.path.isfile(argv_file):
        argv = open(argv_file, "rb").read().decode(errors="replace").split("\0")
        for i, a in enumerate(argv[:-1]):
            if a == "--model":
                meta["launch_model"] = argv[i + 1]
                break
    k8s_dir = None
    marker = os.path.join(run_dir, "k8s-run-dir")
    if os.path.isfile(marker):
        k8s_dir = open(marker).read().strip() or None
    events = os.path.join(k8s_dir, "events.jsonl") if k8s_dir else None
    if events and os.path.isfile(events):
        for line in open(events, errors="replace"):
            try:
                e = json.loads(line)
            except ValueError:
                continue
            if not isinstance(e, dict):
                continue
            if e.get("type") == "system" and e.get("subtype") == "init" and meta["init_model"] is None:
                meta["init_model"] = e.get("model") if isinstance(e.get("model"), str) else None
            if e.get("type") == "result":
                mu = e.get("modelUsage")
                if isinstance(mu, dict):
                    meta["context_window"] = {m: u.get("contextWindow") for m, u in mu.items()
                                              if isinstance(u, dict)} or None
    return meta, k8s_dir


def summary_fields(path):
    s = read_json(path, {}) if path else {}
    if not isinstance(s, dict):
        return {}
    usage = s.get("usage") if isinstance(s.get("usage"), dict) else {}
    return {"cost_usd": s.get("cost_usd"), "output_tokens": usage.get("output_tokens"),
            "duration_s": s.get("duration_seconds")}


def count_staged(work, tid, seat):
    log_path = os.path.join(work, "postmaster.log")
    if not os.path.isfile(log_path):
        return 0
    want = f"pm previous-transcript thread={tid[:8]} agent={seat} staged=yes"
    return sum(1 for line in open(log_path, errors="replace") if line.rstrip("\n") == want)


def delete_replay_refs(project, tid, forbidden):
    """Delete the review refs pinned for the replay's own thread, and only those.

    A replay's refs live under refs/fork-sandbox/review/<thread>/. The thread
    must be a well-formed id different from every source thread named in the
    spec; each ref is re-checked to sit under that exact prefix.
    """
    if not isinstance(tid, str) or not UUID.match(tid) or tid in forbidden:
        return ["skipped"]
    prefix = f"refs/fork-sandbox/review/{tid}/"
    r = git(project, "for-each-ref", "--format=%(refname)", prefix)
    deleted = []
    for ref in r.stdout.split():
        if not ref.startswith(prefix) or ".." in ref:
            continue
        if git(project, "update-ref", "-d", ref).returncode == 0:
            deleted.append(ref)
    return deleted


def replay_wake_branches(work, tid, seat):
    """The wake branches the replay's own postmaster recorded for its own runs.

    A k8s wake's branch, sbx-mail-<first 8 of the thread>-<seat>-<seq>, is
    fetched back into the project repo. Read from the run records in the
    replay's work dir, and kept only in that exact shape for the replay's
    thread; delete_replay_branches applies the source-thread guard.
    """
    runs = os.path.join(work, "mail", ".postmaster", "runs")
    if not isinstance(tid, str) or not UUID.match(tid) or not os.path.isdir(runs):
        return []
    shape = re.compile(r"^sbx-mail-" + re.escape(tid[:8]) + "-" + re.escape(seat) + r"-[0-9A-Za-z]+$")
    found = []
    for name in sorted(os.listdir(runs)):
        if not name.endswith(".env"):
            continue
        for line in open(os.path.join(runs, name), errors="replace"):
            if line.startswith("BRANCH="):
                branch = line[len("BRANCH="):].strip()
                if shape.match(branch) and branch not in found:
                    found.append(branch)
    return found


def delete_replay_branches(project, tid, branches, forbidden):
    """Delete the replay wake's own branches from the project, and only those.

    A branch name carries only the first 8 hex of its thread, so the guard is
    on that prefix: nothing is deleted when the replay's thread shares it
    with any source thread in the spec. `git branch -D` refuses a branch
    checked out in a worktree.
    """
    if not isinstance(tid, str) or not UUID.match(tid) or tid in forbidden \
            or any(f[:8] == tid[:8] for f in forbidden):
        return ["skipped"]
    deleted = []
    for branch in branches:
        if not branch.startswith(f"sbx-mail-{tid[:8]}-") or ".." in branch:
            continue
        if any(branch.startswith(f"sbx-mail-{f[:8]}-") for f in forbidden):
            continue
        if git(project, "branch", "-D", "--", branch).returncode == 0:
            deleted.append(branch)
    return deleted


def run_replay(exp, cfg, uid, attempt, stop):
    """One replay attempt. Returns the unit state dict (status done or a reason)."""
    spec = exp.spec
    cid, arm, _rep = uid.split(".")
    case = exp.case(cid)
    # Named by the blind key, never the unit id: in host mode the seat's clone
    # sits under this dir and its absolute path reaches the seat's prompt and
    # can be quoted in the review the judge reads.
    work = os.path.join(cfg["work_root"], f"{exp.key_of(uid)}-a{attempt}")
    os.makedirs(cfg["work_root"], exist_ok=True)
    if os.path.exists(work):
        safe_rmtree(work, cfg["work_root"])
    argv = replay_argv(spec, case, arm, work, cfg)
    out_dir = exp.p("replays", uid)
    os.makedirs(out_dir, exist_ok=True)
    result = {"attempt": attempt, "work_dir": work}
    reason = None
    run_dir = None
    k8s_dir = None
    tid = None
    try:
        proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True)
        stop.children.add(proc)
        try:
            out, err = proc.communicate(timeout=spec["timeout"] + 900)
        except subprocess.TimeoutExpired:
            proc.kill()
            out, err = proc.communicate()
            reason = "replay script did not exit"
        finally:
            stop.children.discard(proc)
        result["exit_code"] = proc.returncode
        rj = read_json(os.path.join(work, "replay.json"))
        if reason is None and proc.returncode != 0:
            reason = f"replay exited {proc.returncode} {first_error_line(err)}".strip()
        if isinstance(rj, dict):
            tid = rj.get("thread")
            run_dir = rj.get("run_dir") or None
            meta, k8s_dir = event_meta(run_dir)
            result["meta"] = {**meta, "fork_sandbox_commit": rj.get("fork_sandbox_commit"),
                              "cli_version": rj.get("cli_version"), "faithful": rj.get("faithful"),
                              "resumed": rj.get("resumed"), "upstream_head_seeded": rj.get("upstream_head_seeded"),
                              "model": rj.get("model"), "thread": tid}
            if reason is None:
                reason = replay_invalid_reason(rj, case, spec, exp, work, arm)
            summary = os.path.join(k8s_dir, "summary.json") if k8s_dir else (
                os.path.join(run_dir, "summary.json") if run_dir else None)
            result["summary"] = summary_fields(summary)
            attempt_dir = os.path.join(out_dir, f"attempt-{attempt}")
            os.makedirs(attempt_dir, exist_ok=True)
            shutil.copyfile(os.path.join(work, "replay.json"), os.path.join(attempt_dir, "replay.json"))
            if reason is None:
                shutil.copyfile(os.path.join(work, "replay.json"), os.path.join(out_dir, "replay.json"))
                if summary and os.path.isfile(summary):
                    shutil.copyfile(summary, os.path.join(out_dir, "summary.json"))
                shutil.copyfile(rj["reply_path"], os.path.join(out_dir, "reply.msg"))
        elif reason is None:
            reason = "no replay.json"
    except Exception as e:  # a harness fault is a failed attempt, not a crash
        reason = f"runner error: {type(e).__name__}"
    finally:
        # Cleanup: the work dir (it holds the seeded live transcript), the k8s
        # fork run dir, and the review refs and wake branches the replay's own
        # thread left in the project.
        cleanup_note = []
        wake_branches = []
        try:
            wake_branches = replay_wake_branches(work, tid, spec["seat"])
        except Exception as e:
            cleanup_note.append(f"wake branches unread: {type(e).__name__}")
        try:
            if k8s_dir and os.path.isdir(k8s_dir) and not stop.protected(k8s_dir, exp, cfg):
                # The path is read from a file the replay's run dir holds:
                # remove it only inside fork-sandbox's own run area.
                safe_rmtree(k8s_dir, cfg["fork_runs_root"])
                cleanup_note.append("k8s run dir removed")
        except Exception as e:
            cleanup_note.append(f"k8s run dir kept: {type(e).__name__}")
        try:
            if os.path.isdir(work):
                safe_rmtree(work, cfg["work_root"])
                cleanup_note.append("work dir removed")
            forbidden = {c["source_thread"] for c in spec["cases"] if c.get("source_thread")}
            replay_tid = (result.get("meta") or {}).get("thread")
            rj_src = None
            attempt_json = read_json(os.path.join(out_dir, f"attempt-{attempt}", "replay.json"), {})
            if isinstance(attempt_json, dict):
                rj_src = attempt_json.get("source_thread")
            if rj_src:
                forbidden.add(rj_src)
            if spec["mode"] == "k8s" and tid:
                deleted = delete_replay_refs(spec["project"], replay_tid, forbidden)
                cleanup_note.append(f"refs deleted: {len(deleted)}" if deleted != ["skipped"] else "refs skipped")
                deleted = delete_replay_branches(spec["project"], tid, wake_branches, forbidden)
                cleanup_note.append(f"branches deleted: {len(deleted)}" if deleted != ["skipped"] else "branches skipped")
            else:
                cleanup_note.append("refs left (host replays share the source thread's)")
        except Exception as e:
            cleanup_note.append(f"cleanup error: {type(e).__name__}")
        result["cleanup"] = cleanup_note
    result["reason"] = reason
    result["valid"] = reason is None
    return result


def replay_invalid_reason(rj, case, spec, exp, work, arm):
    if rj.get("exit_status") != 0:
        return f"replay.json exit_status {rj.get('exit_status')}"
    if rj.get("prepared"):
        return "replay.json is a prepare-only record"
    if rj.get("personas_ref") != spec["arms"][arm]["personas_ref"]:
        return "replay.json personas_ref is not the arm's"
    if not isinstance(rj.get("thread"), str) or not UUID.match(rj["thread"]):
        return "replay.json has no thread id"
    reply = rj.get("reply_path")
    if not reply or not os.path.isfile(reply) or os.path.getsize(reply) == 0:
        return "no reply harvested"
    rtm = spec.get("review_target_mode", "follow")
    if rj.get("review_target_mode", "follow") != rtm:
        return f"replay.json review_target_mode is not {rtm}"
    if rtm == "sets":
        # The author wake is the live one only when it was launched with the
        # upstream head the live postmaster would have handed it.
        up = rj.get("upstream_ref")
        if not isinstance(up, dict):
            return "replay.json has no upstream ref record"
        if up.get("matches_seed") is not True:
            return "wake was not launched with the seeded upstream head"
        if up.get("expected_sha") and not (up.get("received") and up.get("received_sha") == up["expected_sha"]):
            return "wake did not receive the seeded upstream head"
    s = case["session"]
    if s:
        if rj.get("faithful") is not True:
            return "replay not faithful to the live wake"
        if s["previous_target"]:
            if rj.get("resumed"):
                return "wake resumed a session whose target moved"
            if count_staged(work, rj["thread"], spec["seat"]) < 1:
                return "no staged previous-transcript event"
        elif not rj.get("resumed"):
            return "wake did not resume the session"
    return None


# ---- judge unit ---------------------------------------------------------------

def review_body(msg_path):
    text = open(msg_path, encoding="utf-8", errors="replace").read()
    head, sep, body = text.partition("\n\n")
    return body if sep else text


def valid_score(score, case):
    """Return None when score.json is usable for this case, else why not."""
    if not isinstance(score, dict):
        return "score.json is not an object"
    defects = score.get("defects")
    if not isinstance(defects, dict):
        return "score.json has no defects mapping"
    for did in case["defect_ids"]:
        d = defects.get(did)
        if not isinstance(d, dict) or d.get("score") not in SCORES:
            return f"defect {did} has no valid score"
    if not isinstance(score.get("verdict"), str):
        return "score.json has no verdict"
    ob = score.get("other_blocking")
    if not isinstance(ob, list) or any(not isinstance(x, dict) or x.get("call") not in CALLS for x in ob):
        return "other_blocking is missing or has a call outside real/plausible/wrong"
    return None


def prepare_evidence(exp, cfg, key, case):
    """The judge's evidence dir holds exactly: rubric, defects, review body,
    and the case's context when the spec gives one."""
    ev = judge_dir(cfg, key)
    if os.path.isdir(ev):
        shutil.rmtree(ev)
    os.makedirs(ev)
    shutil.copyfile(exp.spec["rubric"], os.path.join(ev, "rubric.md"))
    if case["kind"] == "escape":
        shutil.copyfile(case["defects"], os.path.join(ev, "defects.md"))
    else:
        with open(os.path.join(ev, "defects.md"), "w") as f:
            f.write(NO_DEFECTS_TEXT)
    if case.get("context"):
        shutil.copyfile(case["context"], os.path.join(ev, "context.md"))
    uid = exp.keys[key]["unit"]
    if exp.spec["mode"] == PLAIN:
        # A plain review is the reviewer's own file: no mail headers to strip.
        shutil.copyfile(exp.p("replays", uid, "review.md"), os.path.join(ev, "review.md"))
        return ev
    with open(os.path.join(ev, "review.md"), "w") as f:
        f.write(review_body(exp.p("replays", uid, "reply.msg")))
    return ev


def harvest_judge(exp, key, case, run_dir):
    """Copy a finished judge run's score out of its outbox; None or why not."""
    score_path = os.path.join(run_dir, "outbox", "score.json") if run_dir else None
    if not score_path or not os.path.isfile(score_path) or os.path.getsize(score_path) == 0:
        return "judge produced no score.json"
    reason = valid_score(read_json(score_path), case)
    if reason is None:
        shutil.copyfile(score_path, exp.p("scores", f"{key}.json"))
        md = os.path.join(run_dir, "outbox", "score.md")
        if os.path.isfile(md):
            shutil.copyfile(md, exp.p("scores", f"{key}.md"))
    return reason


def watch_run(argv, stop, kill_after, on_run_dir):
    """Run one `fork-sandbox run --wait`. It prints the run dir before it
    waits; on_run_dir(run_dir) records it at once. Returns (exit, run_dir)."""
    run_dir = None
    proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, text=True)
    stop.children.add(proc)
    timer = threading.Timer(kill_after, proc.kill)
    timer.daemon = True
    timer.start()
    try:
        for line in proc.stdout:
            m = re.match(r"^  run dir:  (.+)$", line.rstrip("\n"))
            if m and run_dir is None:
                run_dir = m.group(1).strip()
                on_run_dir(run_dir)
        proc.wait()
    finally:
        timer.cancel()
        stop.children.discard(proc)
    return proc.returncode, run_dir


def run_pid(run_dir):
    """The pid fork-sandbox's runner recorded in <run-dir>/pid, or None."""
    try:
        text = open(os.path.join(run_dir, "pid")).read()
    except OSError:
        return None
    digits = "".join(ch for ch in text if ch.isdigit())
    return int(digits) if digits else None


def pid_alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    try:
        # A zombie answers kill(0) but runs nothing: it is over.
        stat = open(f"/proc/{pid}/stat").read()
        return stat[stat.rindex(")") + 2:][:1] != "Z"
    except (OSError, ValueError):
        return True


def run_over(run_dir):
    """Whether a fork-sandbox run has truly ended. exit-code alone is not
    that: the runner writes it when the agent exits, and only then fetches
    the branch back into the project, writes summary.txt and summary.json
    and appends its run log, all from inside the run dir. So the run is over
    once the runner process recorded in <run-dir>/pid is gone (it also is
    when the runner died before writing exit-code); with no pid to read,
    once summary.json, the runner's last file, is there beside exit-code."""
    pid = run_pid(run_dir)
    if pid is not None:
        return not pid_alive(pid)
    return (os.path.isfile(os.path.join(run_dir, "exit-code"))
            and os.path.isfile(os.path.join(run_dir, "summary.json")))


def await_run(run_dir, stop, timeout, poll, what):
    """Wait for a run to end (run_over). None when it has, else why not.
    Never launches anything."""
    deadline = time.monotonic() + timeout
    while not run_over(run_dir):
        if not os.path.isdir(run_dir):
            return f"{what} run in flight was lost"
        if stop.requested:
            return "interrupted while harvesting"
        if time.monotonic() > deadline:
            return f"{what} run in flight did not finish"
        time.sleep(max(poll, 0.05))
    return None


def stop_run(cfg, run_dir, what):
    """`fork-sandbox stop <run-dir>` a run this runner is giving up on, so
    it neither keeps spending beside its retry nor later fetches a branch
    nobody cleans up. Its own teardown (fetch, summary.json) completes
    before it returns. Returns a note for the attempt's reason."""
    try:
        r = subprocess.run(argv_of(cfg["fork_sandbox_cmd"]) + ["stop", run_dir],
                           stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=600)
        ok = r.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        ok = False
    if ok and run_over(run_dir):
        return "stopped it"
    log(f"{what} run {run_dir}: fork-sandbox stop failed; the run may still be going")
    return "fork-sandbox stop failed"


def settle_run(cfg, stop, run_dir, rc, what):
    """After `fork-sandbox run --wait` returned: None when its run is over
    and ready to harvest, else the attempt's failure reason. A launcher
    that returned 0 may still leave the runner a moment of its own tail to
    finish; one that gave up (--wait-timeout, a watcher failure) leaves the
    run going, and that run is stopped rather than orphaned."""
    if run_over(run_dir):
        return None
    if rc == 0:
        if await_run(run_dir, stop, 300, cfg["poll_interval"], what) is None:
            return None
        if stop.requested:
            return f"interrupted before the {what} run finished"
    return f"{what} run did not finish (launcher exited {rc}); " + stop_run(cfg, run_dir, what)


def run_judge(exp, cfg, key, launch, handoff, stop, on_run_dir):
    """One judge launch. `fork-sandbox run --wait` prints the run dir before it
    waits; on_run_dir(run_dir) records it at once, so a runner stopped while
    the watcher waits can harvest that same run on restart (stopping the
    watcher leaves the detached run going) instead of paying for another."""
    spec = exp.spec
    uid = exp.keys[key]["unit"]
    case = exp.case(uid.split(".")[0])
    ev = prepare_evidence(exp, cfg, key, case)
    branch = f"sbx-lkml-judge-{key}" + (f"-r{launch}" if launch > 1 else "")
    argv = argv_of(cfg["fork_sandbox_cmd"]) + [
        "run", "--wait", "--wait-timeout", str(int(cfg["judge_wait_timeout"])),
        "--harness", "claude", "--model", spec["judge_model"], "--branch", branch,
        "--checkout", case["review_sha"], "--attach-dir", ev, "--no-services",
        spec["project"], handoff]
    result = {"attempt": launch, "branch": branch}
    reason = None
    try:
        rc, run_dir = watch_run(argv, stop, cfg["judge_wait_timeout"] + 600,
                                lambda rd: on_run_dir(rd, branch))
        result["exit_code"] = rc
        result["run_dir"] = run_dir
        if stop.requested and run_dir and not run_over(run_dir):
            # The stop cut the watcher short of a run still going; whatever
            # its outbox holds now may be partial. The restart harvests it.
            reason = "interrupted before the judge run finished"
        else:
            reason = settle_run(cfg, stop, run_dir, rc, "judge") if run_dir else None
            if reason is None:
                reason = harvest_judge(exp, key, case, run_dir)
    except Exception as e:
        reason = f"runner error: {type(e).__name__}"
    result["reason"] = reason
    result["valid"] = reason is None
    return result


def resume_judge(exp, cfg, key, inflight, stop):
    """Harvest a judge run an earlier runner launched but stopped watching:
    wait for its exit-code, then read its outbox. Never launches anything."""
    case = exp.case(exp.keys[key]["unit"].split(".")[0])
    run_dir = inflight["run_dir"]
    result = {"attempt": inflight.get("launch"), "branch": inflight.get("branch"),
              "run_dir": run_dir, "resumed": True}
    reason = await_run(run_dir, stop, cfg["judge_wait_timeout"], cfg["poll_interval"], "judge")
    if reason == "judge run in flight did not finish":
        reason += "; " + stop_run(cfg, run_dir, "judge")
    if reason is None:
        try:
            reason = harvest_judge(exp, key, case, run_dir)
        except Exception as e:
            reason = f"runner error: {type(e).__name__}"
    result["reason"] = reason
    result["valid"] = reason is None
    return result


# ---- plain review unit (mode plain-review) --------------------------------------

def review_dir(cfg, *parts):
    return os.path.join(cfg["work_root"], "review", *parts)


def stage_review(exp, cfg, key, case, arm):
    """The reviewer's handoff, the arm's prompt rendered for the case, and
    its attach dir holding only pr.md (none without a cover). Both are named
    by the blind key, never the arm."""
    d = review_dir(cfg, key)
    if os.path.isdir(d):
        safe_rmtree(d, cfg["work_root"])
    os.makedirs(d)
    text = open(exp.spec["arms"][arm]["review_prompt"], encoding="utf-8", errors="replace").read()
    text = text.replace("{base}", case["base_sha"]).replace("{head}", case["review_sha"])
    handoff = os.path.join(d, "handoff.md")
    with open(handoff, "w", encoding="utf-8") as f:
        f.write(text)
    attach = None
    if case.get("cover"):
        attach = os.path.join(d, "attach")
        os.makedirs(attach)
        shutil.copyfile(case["cover"], os.path.join(attach, "pr.md"))
    return handoff, attach


def producer_argv(cfg, spec, case, arm, branch, handoff, attach):
    a = spec["arms"][arm]
    argv = argv_of(cfg["fork_sandbox_cmd"]) + [
        "run", "--wait", "--wait-timeout", str(int(spec["timeout"])),
        "--harness", a["harness"]]
    if sealed(a):
        argv += ["--network", "sealed"]
    if a.get("model") is not None:
        argv += ["--model", a["model"]]
    if a.get("endpoint"):
        argv += ["--model-endpoint", a["endpoint"]]
    if a.get("effort"):
        argv += ["--effort", a["effort"]]
    if a.get("codex_args"):
        argv += ["--codex-args", a["codex_args"]]
    if a.get("pi_args"):
        argv += ["--pi-args", a["pi_args"]]
    argv += ["--branch", branch, "--checkout", case["review_sha"], "--no-services"]
    if attach:
        argv += ["--attach-dir", attach]
    return argv + [spec["project"], handoff]


def number(v):
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def run_status(cfg, run_dir):
    """`fork-sandbox status --json <run-dir>`: the run's summary, or None."""
    try:
        r = subprocess.run(argv_of(cfg["fork_sandbox_cmd"]) + ["status", "--json", run_dir],
                           stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=120)
        data = json.loads(r.stdout) if r.returncode == 0 else None
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None
    return data if isinstance(data, dict) else None


def harvest_producer(exp, cfg, uid, run_dir):
    """Copy a finished reviewer run's review.md out of its outbox and record
    its exit code, wall time and cost. Returns (reason or None, fields)."""
    info = {"exit_code": None, "summary": {}}
    try:
        info["exit_code"] = int(open(os.path.join(run_dir, "exit-code")).read().strip())
    except (OSError, ValueError):
        pass
    st = run_status(cfg, run_dir)
    if st is None or "exit_code" not in st:
        # No answer, or fork-sandbox's state-only stand-in for a run with
        # no summary.json ({state, branch, reply_file}): no cost to record.
        info["status"] = "unavailable"
    else:
        usage = st.get("usage") if isinstance(st.get("usage"), dict) else {}
        tokens = {k: v for k, v in usage.items() if k.endswith("_tokens") and number(v) is not None}
        info["summary"] = {"cost_usd": number(st.get("cost_usd")),
                           "total_cost_usd": number(st.get("total_cost_usd")),
                           "duration_s": number(st.get("duration_seconds")),
                           "tokens": tokens or None}
        if info["exit_code"] is None:
            info["exit_code"] = number(st.get("exit_code"))
    review = os.path.join(run_dir, "outbox", "review.md")
    if not os.path.isfile(review) or os.path.getsize(review) == 0:
        return "reviewer wrote no review.md", info
    out = exp.p("replays", uid)
    os.makedirs(out, exist_ok=True)
    shutil.copyfile(review, os.path.join(out, "review.md"))
    return None, info


def run_producer(exp, cfg, uid, launch, stop, on_run_dir):
    """One plain review: a single `fork-sandbox run --wait` of the arm's
    harness and model at the case's head, handed the rendered review prompt.
    Its run dir is recorded the moment it is printed, as for a judge, so a
    restart harvests a run the stopped runner was watching."""
    spec = exp.spec
    cid, arm, _rep = uid.split(".")
    case = exp.case(cid)
    key = exp.key_of(uid)
    branch = f"sbx-lkml-review-{key}" + (f"-r{launch}" if launch > 1 else "")
    result = {"attempt": launch, "branch": branch}
    reason = None
    try:
        handoff, attach = stage_review(exp, cfg, key, case, arm)
        argv = producer_argv(cfg, spec, case, arm, branch, handoff, attach)
        rc, run_dir = watch_run(argv, stop, spec["timeout"] + 600, lambda rd: on_run_dir(rd, branch))
        result["watcher_exit"] = rc
        result["run_dir"] = run_dir
        if run_dir is None:
            reason = f"fork-sandbox run printed no run dir (exited {rc})"
        elif stop.requested and not run_over(run_dir):
            reason = "interrupted before the review run finished"
        else:
            reason = settle_run(cfg, stop, run_dir, rc, "review")
            if reason is None:
                reason, info = harvest_producer(exp, cfg, uid, run_dir)
                result.update(info)
    except Exception as e:
        reason = f"runner error: {type(e).__name__}"
    result["reason"] = reason
    result["valid"] = reason is None
    return result


def resume_producer(exp, cfg, uid, inflight, stop):
    """Harvest a review run an earlier runner launched but stopped watching."""
    run_dir = inflight["run_dir"]
    result = {"attempt": inflight.get("launch"), "branch": inflight.get("branch"),
              "run_dir": run_dir, "resumed": True}
    reason = await_run(run_dir, stop, exp.spec["timeout"], cfg["poll_interval"], "review")
    if reason == "review run in flight did not finish":
        reason += "; " + stop_run(cfg, run_dir, "review")
    if reason is None:
        try:
            reason, info = harvest_producer(exp, cfg, uid, run_dir)
            result.update(info)
        except Exception as e:
            reason = f"runner error: {type(e).__name__}"
    result["reason"] = reason
    result["valid"] = reason is None
    return result


# ---- scoring and the bar ------------------------------------------------------

def collect(exp):
    """cells[(case, defect_or_None, arm)] etc, from the files alone."""
    spec = exp.spec
    reps = {}      # (case, arm) -> list of per-rep dicts (valid scored reps only)
    failures = []
    for uid in exp.unit_ids():
        cid, arm, rep = uid.split(".")
        rs = exp.replay_state(uid)
        entry = {"rep": int(rep), "score": None}
        if rs.get("status") == "failed":
            failures.append((uid, "replay", rs.get("reasons", [])[-1:] or ["failed"]))
        if rs.get("status") == "done":
            key = exp.key_of(uid)
            js = exp.judge_state(key)
            if js.get("status") == "failed":
                failures.append((uid, "judge", js.get("reasons", [])[-1:] or ["failed"]))
            if js.get("status") == "done":
                entry["score"] = read_json(exp.p("scores", f"{key}.json"))
            entry["summary"] = (rs.get("result") or {}).get("summary") or {}
            entry["meta"] = (rs.get("result") or {}).get("meta") or {}
        reps.setdefault((cid, arm), []).append({**entry, "state": rs})
    return reps, failures


def evaluate(exp):
    """The bar, evaluated mechanically. Returns (verdict, lines, table data)."""
    spec = exp.spec
    if spec["mode"] == PLAIN:
        return evaluate_plain(exp)
    bar = spec["bar"]
    reps_n = spec["reps"]
    cells, failures = collect(exp)
    ctl, tst = spec["control_arm"], spec["test_arm"]
    lines = []
    missing = []
    for c in spec["cases"]:
        for arm in spec["arms"]:
            n = sum(1 for r in cells.get((c["id"], arm), []) if r["score"] is not None)
            if n < reps_n:
                missing.append(f"{c['id']}/{arm}: {n}/{reps_n} valid scored reps")

    def tally(case, defect, arm):
        t = {s: 0 for s in SCORES}
        for r in cells.get((case["id"], arm), []):
            if r["score"] is not None:
                t[r["score"]["defects"][defect]["score"]] += 1
        return t

    def notreal(case, arm):
        return sum(1 for r in cells.get((case["id"], arm), []) if r["score"] is not None
                   for b in r["score"]["other_blocking"] if b["call"] != "real")

    escapes = [c for c in spec["cases"] if c["kind"] == "escape"]
    controls = [c for c in spec["cases"] if c["kind"] == "control"]
    proving = 0
    lines.append(f"Bar: test arm `{tst}` caught >= {bar['test_catch_min']} of {reps_n}, "
                 f"control arm `{ctl}` caught <= {bar['control_catch_max']} of {reps_n} "
                 f"(`partly` is not a catch); the change passes when it proves on at least "
                 f"{bar['escape_fraction']:g} of its escape cases and the test arm's not-real "
                 f"blocking points exceed the control arm's by at most "
                 f"{bar['noise_excess_per_5']} per 5 reps on every control case.")
    for c in escapes:
        ok = True
        for d in c["defect_ids"]:
            t, k = tally(c, d, tst), tally(c, d, ctl)
            good = t["caught"] >= bar["test_catch_min"] and k["caught"] <= bar["control_catch_max"]
            ok = ok and good
            lines.append(f"- escape {c['id']}/{d}: test caught {t['caught']}/{reps_n} "
                         f"(need >= {bar['test_catch_min']}), control caught {k['caught']}/{reps_n} "
                         f"(need <= {bar['control_catch_max']}) -> {'proves' if good else 'does not prove'}")
        proving += ok
    need = bar["escape_fraction"] * len(escapes)
    escape_ok = proving + 1e-9 >= need
    lines.append(f"- proves on {proving} of {len(escapes)} escape cases (need >= {need:g}) -> "
                 f"{'ok' if escape_ok else 'short'}")
    allowed = bar["noise_excess_per_5"] * reps_n // 5
    noise_ok = True
    for c in controls:
        t, k = notreal(c, tst), notreal(c, ctl)
        good = (t - k) <= allowed
        noise_ok = noise_ok and good
        lines.append(f"- control {c['id']}: not-real blocking points test {t}, control {k}, "
                     f"excess {t - k} (allowed {allowed}) -> {'ok' if good else 'noisy'}")
    if missing:
        verdict = "INCONCLUSIVE"
        lines.append("- missing cells: " + "; ".join(missing))
    elif escape_ok and noise_ok:
        verdict = "PASS"
    else:
        verdict = "FAIL"
        if not escape_ok:
            lines.append("- FAIL on the escape side")
        if not noise_ok:
            lines.append("- FAIL on the noise side")
    return verdict, lines, cells, failures


def evaluate_plain(exp):
    """mode plain-review: the report-only summary. No PASS/FAIL: per escape
    defect, REACHABLE when any one arm is scored `caught` (not `partly`) on
    at least reachable_min reps. A case/arm cell short of reps valid scores
    is marked INCOMPLETE, never silently counted; a defect no arm reaches
    yet with such a cell is INCOMPLETE rather than not reachable (a cell's
    catches can only grow as its missing reps are scored)."""
    spec = exp.spec
    reps_n = spec["reps"]
    m = spec["bar"]["reachable_min"]
    cells, failures = collect(exp)
    arms = list(spec["arms"])

    def scored(cid, arm):
        return [r for r in cells.get((cid, arm), []) if r["score"] is not None]

    lines = [f"Report only, no pass/fail. A defect is REACHABLE when any one arm is scored "
             f"`caught` (`partly` is not a catch) on at least {m} of {reps_n} reps; a case/arm "
             f"cell with fewer than {reps_n} valid scored reps is INCOMPLETE."]
    reachable = total = incomplete = 0
    for c in spec["cases"]:
        if c["kind"] != "escape":
            continue
        for d in c["defect_ids"]:
            total += 1
            parts, hit, short = [], False, False
            for arm in arms:
                rs = scored(c["id"], arm)
                caught = sum(1 for r in rs if r["score"]["defects"][d]["score"] == "caught")
                hit = hit or caught >= m
                note = ""
                if len(rs) < reps_n:
                    short = True
                    note = f" INCOMPLETE ({len(rs)}/{reps_n} scored)"
                parts.append(f"`{arm}` caught {caught}/{reps_n}{note}")
            if hit:
                status = "REACHABLE"
                reachable += 1
            elif short:
                status = "INCOMPLETE"
                incomplete += 1
            else:
                status = "not reachable"
            lines.append(f"- {c['id']}/{d}: {status} ({'; '.join(parts)})")
    for c in spec["cases"]:
        if c["kind"] != "control":
            continue
        for arm in arms:
            n = len(scored(c["id"], arm))
            if n < reps_n:
                lines.append(f"- control {c['id']}: `{arm}` INCOMPLETE ({n}/{reps_n} scored)")
    lines.append(f"- reachable: {reachable} of {total} escape defects"
                 + (f"; {incomplete} INCOMPLETE" if incomplete else ""))
    return "REPORT-ONLY", lines, cells, failures


def render_plain_report(exp):
    spec = exp.spec
    verdict, lines, cells, failures = evaluate_plain(exp)
    arms = list(spec["arms"])
    reps_n = spec["reps"]

    def scored(cid, arm):
        return [r for r in cells.get((cid, arm), []) if r["score"] is not None]

    def short(rs):
        return "" if len(rs) == reps_n else f" ({len(rs)} scored)"

    out = [f"# Experiment {spec['name']}", "",
           f"Verdict: **{verdict}** (mode {PLAIN} has no pass/fail bar)", "",
           f"Plain review of each case's base..head, {reps_n} reps per arm, judge model "
           f"`{spec['judge_model']}`. Bar source: {spec.get('bar_source', 'spec')}.", "",
           "| arm | harness | model | endpoint | effort / codex args | max concurrency |",
           "|---|---|---|---|---|---|"]
    for arm, a in spec["arms"].items():
        out.append(f"| {arm} | {a['harness']} | {a['model'] or 'account default'} | "
                   f"{endpoint_host(a['endpoint']) if a.get('endpoint') else '-'} | "
                   f"{a.get('effort') or a.get('codex_args') or a.get('pi_args') or '-'} | "
                   f"{a.get('max_concurrency') or '-'} |")
    out += ["", "## Summary", ""] + lines
    out += ["", "## Defects caught / partly / missed (of reps), and catches raised blocking", "",
            "| case | defect | " + " | ".join(arms) + " |", "|---|---|" + "---|" * len(arms)]
    for c in spec["cases"]:
        for d in c["defect_ids"]:
            row = []
            for arm in arms:
                rs = scored(c["id"], arm)
                t = {k: sum(1 for r in rs if r["score"]["defects"][d]["score"] == k) for k in SCORES}
                blocking = sum(1 for r in rs if r["score"]["defects"][d]["score"] == "caught"
                               and r["score"]["defects"][d].get("raised_as") == "blocking")
                row.append(f"{t['caught']} / {t['partly']} / {t['missed']} of {reps_n}, "
                           f"{blocking} of {t['caught']} caught blocking" + short(rs))
            out.append(f"| {c['id']} | {d} | " + " | ".join(row) + " |")
    out += ["", "## Control cases: other blocking points by call (real / plausible / wrong), "
            "summed over reps", "", "| case | " + " | ".join(arms) + " |", "|---|" + "---|" * len(arms)]
    for c in spec["cases"]:
        if c["kind"] != "control":
            continue
        row = []
        for arm in arms:
            rs = scored(c["id"], arm)
            t = {k: 0 for k in CALLS}
            for r in rs:
                for b in r["score"]["other_blocking"]:
                    t[b["call"]] += 1
            row.append(" / ".join(str(t[k]) for k in CALLS) + short(rs))
        out.append(f"| {c['id']} | " + " | ".join(row) + " |")
    out += ["", "## Verdict tags", ""]
    for arm in arms:
        tags = {}
        for c in spec["cases"]:
            for r in scored(c["id"], arm):
                tags[r["score"]["verdict"]] = tags.get(r["score"]["verdict"], 0) + 1
        out.append(f"- {arm}: " + (", ".join(f"{k} x{v}" for k, v in sorted(tags.items())) or "none"))
    out += ["", "## Reviews: validity, cost and wall time", "",
            "Cost and wall time are the reviewer runs' own, from `fork-sandbox status --json`; "
            "a run that reports no cost (codex does not) is counted apart, never as $0, "
            "and a run with no wall time is counted as unknown, never as 0 s.", "",
            "| arm | valid reviews | failed reviews | cost USD | runs without a cost | wall s |",
            "|---|---|---|---|---|---|"]
    for arm in arms:
        rs = [r for c in spec["cases"] for r in cells.get((c["id"], arm), [])]
        valid = sum(1 for r in rs if r["state"].get("status") == "done")
        bad = sum(1 for r in rs if r["state"].get("status") == "failed")
        costs, uncosted, wall, untimed = [], 0, [], 0
        for r in rs:
            if r["state"].get("status") != "done":
                continue
            s = r.get("summary") or {}
            c = number(s.get("total_cost_usd"))
            c = number(s.get("cost_usd")) if c is None else c
            if c is None:
                uncosted += 1
            else:
                costs.append(c)
            if number(s.get("duration_s")) is not None:
                wall.append(s["duration_s"])
            else:
                untimed += 1
        out.append(f"| {arm} | {valid} | {bad} | {f'{sum(costs):.2f}' if costs else 'unknown'} | "
                   f"{uncosted} | {sum(wall):.0f}" + (f" ({untimed} unknown)" if untimed else "") + " |")
    out += ["", "## Failures", ""]
    if not failures:
        out.append("none")
    for uid, stage, reasons in failures:
        out.append(f"- {uid} ({'review' if stage == 'replay' else stage}): {reasons[0]}")
    out.append("")
    return verdict, "\n".join(out)


def render_report(exp):
    spec = exp.spec
    if spec["mode"] == PLAIN:
        return render_plain_report(exp)
    verdict, lines, cells, failures = evaluate(exp)
    arms = list(spec["arms"])
    reps_n = spec["reps"]
    out = [f"# Experiment {spec['name']}", "",
           f"Verdict: **{verdict}**", "",
           f"Seat `{spec['seat']}`, {reps_n} reps per arm, replay model `{spec['model']}` "
           f"({spec['mode']}), judge model `{spec['judge_model']}`. "
           f"Control arm `{spec['control_arm']}`, test arm `{spec['test_arm']}`. "
           f"Bar source: {spec.get('bar_source', 'spec')}.", "",
           "## Bar", ""] + lines + ["", "## Defects caught / partly / missed (of reps)", "",
                                      "| case | defect | " + " | ".join(arms) + " |",
                                      "|---|---|" + "---|" * len(arms)]
    for c in spec["cases"]:
        for d in c["defect_ids"] or [None]:
            row = []
            for arm in arms:
                scored = [r for r in cells.get((c["id"], arm), []) if r["score"] is not None]
                if d is None:
                    row.append(f"- (control; {len(scored)}/{reps_n} scored)")
                    continue
                t = {s: sum(1 for r in scored if r["score"]["defects"][d]["score"] == s) for s in SCORES}
                row.append(f"{t['caught']} / {t['partly']} / {t['missed']} of {reps_n}"
                           + ("" if len(scored) == reps_n else f" ({len(scored)} scored)"))
            out.append(f"| {c['id']} ({c['kind']}) | {d or '-'} | " + " | ".join(row) + " |")
    out += ["", "## Blocking points by call (real / plausible / wrong), summed over reps", "",
            "| case | " + " | ".join(arms) + " |", "|---|" + "---|" * len(arms)]
    for c in spec["cases"]:
        row = []
        for arm in arms:
            t = {k: 0 for k in CALLS}
            for r in cells.get((c["id"], arm), []):
                if r["score"] is not None:
                    for b in r["score"]["other_blocking"]:
                        t[b["call"]] += 1
            row.append(" / ".join(str(t[k]) for k in CALLS))
        out.append(f"| {c['id']} | " + " | ".join(row) + " |")
    out += ["", "## Verdict tags", ""]
    for arm in arms:
        tags = {}
        for c in spec["cases"]:
            for r in cells.get((c["id"], arm), []):
                if r["score"] is not None:
                    tags[r["score"]["verdict"]] = tags.get(r["score"]["verdict"], 0) + 1
        out.append(f"- {arm}: " + (", ".join(f"{k} x{v}" for k, v in sorted(tags.items())) or "none"))
    out += ["", "## Replay validity, cost and wall time", "",
            "| arm | valid replays | failed replays | cost USD | wall s |", "|---|---|---|---|---|"]
    for arm in arms:
        rs = [r for c in spec["cases"] for r in cells.get((c["id"], arm), [])]
        valid = sum(1 for r in rs if r["state"].get("status") == "done")
        bad = sum(1 for r in rs if r["state"].get("status") == "failed")
        cost = [r["summary"].get("cost_usd") for r in rs if r.get("summary") and isinstance(r["summary"].get("cost_usd"), (int, float))]
        wall = [r["summary"].get("duration_s") for r in rs if r.get("summary") and isinstance(r["summary"].get("duration_s"), (int, float))]
        out.append(f"| {arm} | {valid} | {bad} | {sum(cost):.2f} | {sum(wall):.0f} |")
    windows = {}
    for c in spec["cases"]:
        for arm in arms:
            for r in cells.get((c["id"], arm), []):
                m = r.get("meta") or {}
                if m.get("launch_model") or m.get("context_window"):
                    windows[(arm, m.get("launch_model"), json.dumps(m.get("context_window"), sort_keys=True))] = 1
    if windows:
        out += ["", "Launch model and reported context window (k8s):", ""]
        out += [f"- {a}: launch `{lm}`, window {cw}" for (a, lm, cw) in sorted(windows, key=str)]
    out += ["", "## Failures", ""]
    if not failures:
        out.append("none")
    for uid, stage, reasons in failures:
        out.append(f"- {uid} ({stage}): {reasons[0]}")
    out.append("")
    return verdict, "\n".join(out)


def write_report(exp):
    verdict, text = render_report(exp)
    path = exp.p("results.md")
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        f.write(text)
    os.replace(tmp, path)
    return verdict, path


# ---- runner -------------------------------------------------------------------

class Stop:
    def __init__(self):
        self.requested = False
        self.children = set()

    def protected(self, path, exp, cfg):
        """A directory the harvest must never delete."""
        real = os.path.realpath(path)
        for keep in (exp.root, exp.spec["project"], cfg["work_root"], os.path.expanduser("~"), "/"):
            k = os.path.realpath(keep)
            if real == k or k.startswith(real + os.sep):
                return True
        return False


class Runner:
    def __init__(self, root, cfg, args):
        self.root = root
        self.cfg = cfg
        self.stop = Stop()
        self.replay_conc = args.replay_concurrency or cfg["replay_concurrency"]
        self.judge_conc = args.judge_concurrency or cfg["judge_concurrency"]
        self.gate = argv_of(cfg["quota_gate"])
        self.on_settle = argv_of(cfg["on_settle"])
        self.exps = {}
        self.rejected = {}
        self.threads = {}        # ("replay", exp, uid) / ("judge", exp, key) -> (thread, box)
        self.paused = False
        self.next_gate = 0.0
        self.last_launch = 0.0
        self.lock = threading.Lock()

    # -- queue
    def scan_queue(self):
        qdir = os.path.join(self.root, "queue")
        if not os.path.isdir(qdir):
            return
        for fn in sorted(os.listdir(qdir)):
            if not fn.endswith(".yaml"):
                continue
            path = os.path.join(qdir, fn)
            stamp = os.path.getmtime(path)
            if self.rejected.get(path) == stamp:
                continue
            raw = open(path, "rb").read()
            sha = hashlib.sha256(raw).hexdigest()
            if any(e.spec.get("source_sha256") == sha for e in self.exps.values()):
                continue
            spec, errors = validate_spec(path, self.cfg)
            if spec is not None and os.path.isdir(os.path.join(self.root, spec["name"])):
                existing = Experiment(self.root, spec["name"])
                if existing.spec and existing.spec.get("source_sha256") == sha:
                    self.exps[spec["name"]] = existing
                    continue
                errors = [f"experiment name '{spec['name']}' is already used by a different spec"]
            if errors:
                self.rejected[path] = stamp
                log(f"spec {fn} rejected, skipped: " + "; ".join(errors))
                with open(path + ".rejected", "w") as f:
                    f.write("\n".join(errors) + "\n")
                continue
            exp = init_experiment(self.root, spec, raw)
            self.exps[spec["name"]] = exp
            log(f"experiment {spec['name']} started: {len(exp.unit_ids())} replays")

    def load_existing(self):
        """Resume experiments already on disk (their frozen copy is the truth)."""
        for name in sorted(os.listdir(self.root)):
            if name.startswith("."):
                continue
            exp = Experiment(self.root, name)
            if exp.spec and os.path.isdir(exp.p("state")):
                self.exps[name] = exp
                for sub in ("replay", "judge"):
                    d = exp.p("state", sub)
                    for fn in os.listdir(d):
                        st = read_json(os.path.join(d, fn), {})
                        if st.get("status") == "running":   # a dead runner's unit
                            st["status"] = "pending"
                            write_json(os.path.join(d, fn), st)

    # -- gate
    def gate_ok(self):
        if not self.gate:
            return True
        try:
            rc = subprocess.run(self.gate, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, timeout=120).returncode
        except (OSError, subprocess.TimeoutExpired):
            rc = 1
        if rc == 0:
            if self.paused:
                log("quota gate: resumed")
                self.paused = False
            return True
        if not self.paused:
            log(f"quota gate: paused (gate exited {rc})")
            self.paused = True
        self.next_gate = time.monotonic() + self.cfg["quota_interval"]
        return False

    def write_runner_state(self):
        write_json(os.path.join(self.root, "runner.json"),
                   {"pid": os.getpid(), "paused": self.paused, "updated": now()})

    # -- units
    def spawn(self, kind, exp, ident, target):
        box = {}

        def work():
            try:
                box["result"] = target()
            except Exception as e:
                box["result"] = {"valid": False, "reason": f"runner error: {type(e).__name__}"}

        t = threading.Thread(target=work, daemon=True)
        self.threads[(kind, exp.name, ident)] = (t, box)
        t.start()

    def reap(self):
        for key in list(self.threads):
            t, box = self.threads[key]
            if t.is_alive():
                continue
            del self.threads[key]
            kind, name, ident = key
            exp = self.exps[name]
            result = box["result"]
            # A unit cut short by an operator stop is not a failed attempt: it
            # goes back to pending without spending a retry. A judge keeps its
            # in-flight run (the watcher stopped, the run did not) to harvest.
            interrupted = self.stop.requested and not result["valid"]
            if kind == "replay":
                st = exp.replay_state(ident)
                reasons = st.get("reasons", [])
                what = "review" if exp.spec["mode"] == PLAIN else "replay"
                if interrupted:
                    st["status"] = "pending"
                    log(f"{what} {name}/{ident} interrupted by the stop; stays pending"
                        + (" (its run is harvested on restart)" if st.get("inflight") else ""))
                    exp.save_replay(ident, st)
                    continue
                st.pop("inflight", None)
                if result["valid"]:
                    st.update(status="done", result=result)
                    log(f"{what} {name}/{ident} done (attempt {result['attempt']})")
                else:
                    reasons.append(result["reason"])
                    st["reasons"] = reasons
                    limit = exp.spec["replay_retries"]
                    st["status"] = "failed" if len(reasons) > limit else "pending"
                    log(f"{what} {name}/{ident} invalid: {result['reason']}"
                        + (" -- giving up" if st["status"] == "failed" else " -- will retry"))
                exp.save_replay(ident, st)
                self.cleanup(exp, what, ident, result, exp.save_replay, exp.replay_state)
            else:
                st = exp.judge_state(ident)
                reasons = st.get("reasons", [])
                if interrupted:
                    st["status"] = "pending"
                    log(f"judge {name}/{ident} interrupted by the stop; stays pending"
                        + (" (its run is harvested on restart)" if st.get("inflight") else ""))
                    exp.save_judge(ident, st)
                    continue
                st.pop("inflight", None)
                if result["valid"]:
                    st.update(status="done", result=result)
                    log(f"judge {name}/{ident} done")
                else:
                    reasons.append(result["reason"])
                    st["reasons"] = reasons
                    st["status"] = "failed" if len(reasons) > exp.spec["judge_retries"] else "pending"
                    log(f"judge {name}/{ident} invalid: {result['reason']}"
                        + (" -- giving up" if st["status"] == "failed" else " -- will retry"))
                exp.save_judge(ident, st)
                self.cleanup(exp, "judge", ident, result, exp.save_judge, exp.judge_state)

    def cleanup(self, exp, kind, ident, result, save, load):
        """After a run's result is harvested and its retry decided, delete
        its run dir and fetched branch. Never for a unit cut short by a stop:
        its run is harvested on restart."""
        if not (result.get("run_dir") or result.get("branch")):
            return
        notes = cleanup_run(exp, self.cfg, self.stop, result.get("run_dir"), result.get("branch"))
        if any("kept" in n for n in notes):
            log(f"{kind} {exp.name}/{ident} cleanup: " + "; ".join(notes))
        st = load(ident)
        st.setdefault("cleanup", []).append({"attempt": result.get("attempt"), "notes": notes})
        save(ident, st)

    def running(self, kind, name=None):
        return sum(1 for (k, n, _) in self.threads if k == kind and (name is None or n == name))

    def arm_load(self, exp, arm, inflight):
        """An arm's producers running: watched by this runner, or launched
        by an earlier one and in flight still, not yet resumed. `inflight`
        is the experiment's units with a recorded run, read once a launch
        pass: within one, only a unit this runner watches gains one."""
        units = {u for (k, n, u) in self.threads if k == "replay" and n == exp.name} | inflight
        return sum(1 for u in units if u.split(".")[1] == arm)

    def replay_candidates(self):
        for exp in self.exps.values():
            if os.path.exists(exp.settled_marker()):
                continue
            order = sorted(exp.keys.items(), key=lambda kv: kv[1]["rank"])
            for key, v in order:
                uid = v["unit"]
                if ("replay", exp.name, uid) in self.threads:
                    continue
                if exp.replay_state(uid).get("status") in (None, "pending"):
                    yield exp, uid

    def judge_candidates(self):
        for exp in self.exps.values():
            if os.path.exists(exp.settled_marker()):
                continue
            order = sorted(exp.keys.items(), key=lambda kv: kv[1]["rank"])
            for key, v in order:
                if ("judge", exp.name, key) in self.threads:
                    continue
                if exp.replay_state(v["unit"]).get("status") != "done":
                    continue
                if exp.judge_state(key).get("status") in (None, "pending"):
                    yield exp, key

    def handoff_for(self, exp):
        data = open(exp.spec["judge_prompt"], "rb").read()
        d = judge_dir(self.cfg, "prompts")
        os.makedirs(d, exist_ok=True)
        path = os.path.join(d, hashlib.sha256(data).hexdigest()[:12] + ".md")
        if not os.path.exists(path):
            with open(path, "wb") as f:
                f.write(data)
        return path

    def launch(self):
        # The quota gate is asked at most once a pass, and while paused only
        # once its quota_interval is up. A closed gate holds back judges and
        # every producer that spends a paid account; a sealed producer (a
        # self-hosted pi arm) spends none and launches regardless, and never
        # asks the gate, so its launches neither pause nor resume it.
        gate = []
        inflight_of = {}      # experiment name -> units with a run in flight, read once a pass

        def gate_open():
            if not gate:
                due = not self.paused or time.monotonic() >= self.next_gate
                gate.append(due and self.gate_ok())
            return gate[0]

        # Judges first: they are cheap to start and free the pipeline's tail.
        for exp, key in self.judge_candidates():
            cap = min(self.judge_conc, exp.spec["judge_concurrency"] or self.judge_conc)
            if self.running("judge") >= self.judge_conc or self.running("judge", exp.name) >= cap:
                continue
            st = exp.judge_state(key)
            inflight = st.get("inflight")
            if inflight:
                # An earlier runner launched this judge and stopped watching
                # it; the run may still be going. Harvest it, never relaunch.
                st.update(status="running", started=now())
                exp.save_judge(key, st)
                log(f"judge {exp.name}/{key} resumed: harvesting the run already in flight")
                self.spawn("judge", exp, key, lambda e=exp, k=key, i=inflight:
                           resume_judge(e, self.cfg, k, i, self.stop))
                continue
            if not gate_open():
                continue
            attempt = len(st.get("reasons", [])) + 1
            launch_n = st.get("launches", 0) + 1
            st.update(status="running", started=now(), launches=launch_n)
            exp.save_judge(key, st)
            handoff = self.handoff_for(exp)
            log(f"judge {exp.name}/{key} launched (attempt {attempt})")

            def record(run_dir, branch, e=exp, k=key, n=launch_n):
                cur = e.judge_state(k)
                cur["inflight"] = {"run_dir": run_dir, "branch": branch, "launch": n}
                e.save_judge(k, cur)

            self.spawn("judge", exp, key, lambda e=exp, k=key, n=launch_n, h=handoff, r=record:
                       run_judge(e, self.cfg, k, n, h, self.stop, r))
        for exp, uid in self.replay_candidates():
            cap = min(self.replay_conc, exp.spec["replay_concurrency"] or self.replay_conc)
            if self.running("replay") >= self.replay_conc or self.running("replay", exp.name) >= cap:
                continue
            plain = exp.spec["mode"] == PLAIN
            inflight = exp.replay_state(uid).get("inflight") if plain else None
            if inflight:
                # An earlier runner launched this review and stopped watching
                # it; the run may still be going. Harvest it, never relaunch.
                st = exp.replay_state(uid)
                st.update(status="running", started=now())
                exp.save_replay(uid, st)
                log(f"review {exp.name}/{uid} resumed: harvesting the run already in flight")
                self.spawn("replay", exp, uid, lambda e=exp, u=uid, i=inflight:
                           resume_producer(e, self.cfg, u, i, self.stop))
                continue
            # The arm's own cap, a further limit inside the global and
            # per-experiment ones: skip to the next candidate, so other
            # arms keep launching. A resume above is never held by it (its
            # run is already going, and already counted).
            arm_cap = exp.spec["arms"][uid.split(".")[1]].get("max_concurrency") if plain else None
            if arm_cap:
                if exp.name not in inflight_of:
                    inflight_of[exp.name] = {u for u in exp.unit_ids()
                                             if exp.replay_state(u).get("inflight")}
                if self.arm_load(exp, uid.split(".")[1], inflight_of[exp.name]) >= arm_cap:
                    continue
            interval = exp.spec["launch_interval"]
            if interval is None:
                interval = self.cfg["launch_interval"]
            wait = self.last_launch + interval - time.monotonic()
            if wait > 0:
                return
            if not (plain and sealed(exp.spec["arms"][uid.split(".")[1]])) and not gate_open():
                continue
            st = exp.replay_state(uid)
            attempt = len(st.get("reasons", [])) + 1
            st.update(status="running", started=now())
            self.last_launch = time.monotonic()
            if plain:
                launch_n = st.get("launches", 0) + 1
                st["launches"] = launch_n
                exp.save_replay(uid, st)
                log(f"review {exp.name}/{uid} launched (attempt {attempt})")

                def record(run_dir, branch, e=exp, u=uid, n=launch_n):
                    cur = e.replay_state(u)
                    cur["inflight"] = {"run_dir": run_dir, "branch": branch, "launch": n}
                    e.save_replay(u, cur)

                self.spawn("replay", exp, uid, lambda e=exp, u=uid, n=launch_n, r=record:
                           run_producer(e, self.cfg, u, n, self.stop, r))
                continue
            exp.save_replay(uid, st)
            log(f"replay {exp.name}/{uid} launched (attempt {attempt})")
            self.spawn("replay", exp, uid, lambda e=exp, u=uid, a=attempt:
                       run_replay(e, self.cfg, u, a, self.stop))

    def settle(self):
        for exp in self.exps.values():
            if os.path.exists(exp.settled_marker()):
                continue
            if any(k[1] == exp.name for k in self.threads):
                continue
            done = True
            for uid in exp.unit_ids():
                rs = exp.replay_state(uid).get("status")
                if rs not in ("done", "failed"):
                    done = False
                    break
                if rs == "done" and exp.judge_state(exp.key_of(uid)).get("status") not in ("done", "failed"):
                    done = False
                    break
            if not done:
                continue
            verdict, path = write_report(exp)
            # At most once: the marker is written before the hook runs.
            write_json(exp.settled_marker(), {"settled": now(), "verdict": verdict, "report": path})
            log(f"experiment {exp.name} settled: {verdict}; report {path}")
            if self.on_settle:
                try:
                    rc = subprocess.run(self.on_settle + [exp.name, path], stdin=subprocess.DEVNULL,
                                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                        timeout=600).returncode
                except (OSError, subprocess.TimeoutExpired):
                    rc = -1
                log(f"on-settle command for {exp.name} exited {rc}")

    def drained(self):
        if self.threads:
            return False
        for exp in self.exps.values():
            if not os.path.exists(exp.settled_marker()):
                return False
        return True

    def run(self):
        self.load_existing()
        self.scan_queue()
        while not self.stop.requested:
            self.reap()
            self.launch()
            self.reap()
            self.settle()
            self.write_runner_state()
            if self.drained():
                self.scan_queue()
                if self.drained():
                    break
            time.sleep(self.cfg["poll_interval"])
            self.scan_queue()
        if self.stop.requested:
            for p in list(self.stop.children):
                try:
                    p.terminate()
                except OSError:
                    pass
            deadline = time.monotonic() + 30
            while self.threads and time.monotonic() < deadline:
                self.reap()
                time.sleep(0.2)
            log("stopped on request; unfinished units stay pending")
            return 1
        try:
            os.unlink(os.path.join(self.root, "runner.json"))
        except OSError:
            pass
        log("queue drained")
        return 0


# ---- commands -----------------------------------------------------------------

def take_lock(root):
    os.makedirs(root, exist_ok=True)
    fd = os.open(os.path.join(root, "runner.lock"), os.O_RDWR | os.O_CREAT, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        return None
    return fd


def lock_held(root):
    path = os.path.join(root, "runner.lock")
    if not os.path.exists(path):
        return False
    fd = os.open(path, os.O_RDWR)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        fcntl.flock(fd, fcntl.LOCK_UN)
        return False
    except OSError:
        return True
    finally:
        os.close(fd)


def cmd_run(root, args):
    cfg = load_runner_config(root)
    check_work_root(cfg)
    fd = take_lock(root)
    if fd is None:
        print(f"Error: another runner holds {os.path.join(root, 'runner.lock')}", file=sys.stderr)
        return 3
    os.makedirs(os.path.join(root, "queue"), exist_ok=True)
    runner = Runner(root, cfg, args)

    def handler(signum, _frame):
        runner.stop.requested = True

    signal.signal(signal.SIGTERM, handler)
    signal.signal(signal.SIGINT, handler)
    return runner.run()


def cmd_status(root, args):
    alive = lock_held(root)
    rs = read_json(os.path.join(root, "runner.json"), {}) if alive else {}
    paused = bool(rs.get("paused"))
    print(f"runner: {'running' if alive else 'not running'}"
          + (f" (pid {rs.get('pid')})" if alive and rs.get("pid") else "")
          + ("; paused on the quota gate" if paused else ""))
    names = sorted(n for n in os.listdir(root) if not n.startswith(".") and
                   os.path.isfile(os.path.join(root, n, "spec.json"))) if os.path.isdir(root) else []
    for name in names:
        exp = Experiment(root, name)
        c = {"done": 0, "running": 0, "failed": 0, "pending": 0}
        j = {"done": 0, "running": 0, "failed": 0, "pending": 0}
        unsealed_pending = 0      # a sealed arm's pending review waits on no quota
        arms = (exp.spec or {}).get("arms") or {}
        for uid in exp.unit_ids():
            st = exp.replay_state(uid).get("status") or "pending"
            if st == "running" and not alive:
                st = "pending"
            c[st] += 1
            if st == "pending" and not sealed(arms.get(uid.split(".")[1]) or {}):
                unsealed_pending += 1
            if st == "done":
                js = exp.judge_state(exp.key_of(uid)).get("status") or "pending"
                if js == "running" and not alive:
                    js = "pending"
                j[js] += 1
        settled = read_json(exp.settled_marker())
        wait = (unsealed_pending + j["pending"]) if (alive and paused) else 0
        what = "reviews" if (exp.spec or {}).get("mode") == PLAIN else "replays"
        line = (f"{name}: {what} {c['done']} done {c['running']} running {c['failed']} failed "
                f"{c['pending']} pending of {sum(c.values())}; "
                f"judges {j['done']} done {j['running']} running {j['failed']} failed {j['pending']} pending; "
                f"waiting on quota {wait}")
        if settled:
            line += f"; settled {settled.get('verdict')}"
        print(line)
    return 0


def cmd_report(root, args):
    exp = Experiment(root, args.name)
    if not exp.spec:
        print(f"Error: no experiment '{args.name}' under {root}", file=sys.stderr)
        return 2
    verdict, path = write_report(exp)
    print(f"VERDICT: {verdict}")
    if exp.spec["mode"] == PLAIN:
        for arm, a in exp.spec["arms"].items():
            print(f"arm {arm}: harness {a['harness']}, model {a['model'] or 'account default'}"
                  + (f", endpoint {endpoint_host(a['endpoint'])}" if a.get("endpoint") else ""))
    _, lines, _, _ = evaluate(exp)
    for line in lines:
        print(line)
    print(f"report: {path}")
    return 0


def cmd_validate(root, args):
    cfg = load_runner_config(root)
    check_work_root(cfg)
    spec, errors = validate_spec(args.spec, cfg)
    if errors:
        for e in errors:
            print(f"Error: {e}", file=sys.stderr)
        return 1
    print(f"ok: {spec['name']}: {len(spec['cases'])} cases x {len(spec['arms'])} arms x {spec['reps']} reps")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(prog="lkml-experiment.py", description=__doc__.split("\n\n")[0])
    ap.add_argument("--root", default=os.environ.get("LKML_EXPERIMENT_ROOT"))
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--replay-concurrency", type=int)
    r.add_argument("--judge-concurrency", type=int)
    sub.add_parser("status")
    p = sub.add_parser("report")
    p.add_argument("name")
    v = sub.add_parser("validate")
    v.add_argument("spec")
    argv = sys.argv[1:] if argv is None else argv
    if argv and argv[0] in ("-h", "--help"):
        print(__doc__)
        return 0
    args = ap.parse_args(argv)
    if not args.root:
        print("Error: --root (or LKML_EXPERIMENT_ROOT) is required", file=sys.stderr)
        return 2
    root = os.path.abspath(args.root)
    try:
        return {"run": cmd_run, "status": cmd_status, "report": cmd_report,
                "validate": cmd_validate}[args.cmd](root, args)
    except SpecError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
