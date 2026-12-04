# Replay one panel seat

`scripts/lkml-replay.sh` asks the fork-sandbox postmaster to replay one
seat on a mail thread frozen at a chosen message. It uses the postmaster's
handoff writer and renderer, so the seat sees the same prompt construction as
a live wake. The script substitutes only the persona and prompt files from an
lkml-review commit. It does not compare or score replies.

Export a thread with `fork-sandbox mail export <thread-id> --json`, then run:

```sh
scripts/lkml-replay.sh --export thread.json --cut 3 --seat core \
    --personas-ref <lkml-review-commit> --project <local-project-path> \
    --fork-sandbox <deployed-fork-sandbox-checkout> \
    --model <live-model> --thinking <live-thinking>
```

`--cut` is the arrival sequence of the message that should wake the seat.
Only messages through that sequence are seeded. The cut must address the seat
directly in To or Cc. The last stdout line is the harvested `.msg` reply path;
exit 0 means exactly one reply from that seat was harvested. The work directory
is retained and contains the local mail store, postmaster handoff and thread
snapshot, run directory, postmaster log, and `replay.json`. Use `--work-dir`
to choose it, or let the script make a fresh directory under
`/var/tmp/claude-scratch`. An explicit work directory must be empty and under
that scratch root, outside `forks/`, because fork-sandbox validates handoff
paths there. `--timeout` defaults to 3600 seconds, the wake's own default.
`--claude-credentials FILE` pins the claude account the wake runs on, through
fork-sandbox's `claude.env`; without it the wake uses fork-sandbox's default.
`replay.json` records the path as `claude_credentials`.
`--prepare-only` writes the store, fleet, config and `replay.json`, prints the
work directory, and launches nothing. The record marks `prepared: true`.

For a pod wake, add `--k8s --k8s-env <operator-k8s.env> --seat-image
<pinned-image-ref>`. Both values are required. The image must have a
`sha-<hex>` tag or `@sha256:` digest; an untagged or `latest` image is
refused. The script copies the k8s env file into its isolated config and
sets the pinned image there. The fleet selects `backend: k8s` without a
grant, skills or extra mounts. `replay.json` records the env file path and
image ref, never their contents. Use `--prepare-only` to inspect the files
before launching a paid run.

The pod entrypoint gives the long context window only to the bare aliases
`opus`, `sonnet` and `fable`; a full model id runs at the short window
while a live seat configured with the alias runs at the long one. So
`--k8s` refuses any other `--model` unless `--allow-unmapped-k8s-model`
says the short window is intended; the run then warns on stderr.
`replay.json` records `model_window_override: true` only when such a model
ran.

Kubernetes Job and Secret names include the thread id's first eight hex
digits. A k8s replay assigns a fresh thread id with a different prefix and
keys the seeded session by that id, so a replay cannot collide with the live
thread's cluster objects. `replay.json` records `source_thread` and `thread`.
The id is drawn afresh on every invocation, so a `--prepare-only` run's id
is not the id a later launch uses. Each invocation prints
`Replay thread: <id> (source <id>)` on stderr before any wake; give that id to
whoever watches the namespace, since the Job names carry its first eight
digits.

`--model` and `--thinking` are required. Pass the values the live fleet used;
fleet configuration can override persona frontmatter. The record stores those
values, the full persona commit, and the
fork-sandbox commit. A staged fork-sandbox copy without `.git` cannot reveal
its commit; pass `--fork-sandbox-ref <full-sha>` (the commit it was staged
from) in that case. For a git checkout the flag must match its HEAD, or the
replay refuses with exit 2. Without either, `FORK_SANDBOX_COMMIT` is read,
and failing that the record says `unknown`.

`--personas-overlay <dir>` copies that directory's `*.md` persona files over
the extracted ref files before the run. A same-name site file wins, and a
site-only name is added.
`replay.json` records the overlay directory, copied names, and SHA-256 hashes
of every persona and prompt file presented to the postmaster.

Exports contain attachment names and sizes, not bytes. Pass
`--attachments-dir` to supply them. Missing attachments stop the replay with
exit 2 and a name list. `--allow-missing-attachments` permits the run, prints
a warning, and records the missing names. Supplied files must match the
exported sizes.

The replay gives the postmaster only the selected persona as a runnable seat.
Other names on the cut resolve through fleet lists to that seat, so the
postmaster deduplicates them into one wake without rewriting the message or
flagging an unknown name. This also works for operator and external mail.
The last message through the cut with `X-Review-Target-Set` sets the frozen
review commit and its `X-Version`, as it does live; a seat's reply carries
`X-Review-Target` only to say what it reviewed, and never moves the target.
`replay.json` records the setting message's sequence as `review_target_seq`. If none carries a target, replay refuses unless
`--no-review-target` is passed. That flag reviews `--project` HEAD and records
`review_target: null` and `review_target_seq: null`.
The postmaster may put only the triggering
message in the handoff and put earlier messages in the mounted thread snapshot;
both are its live behavior.

`replay.json` also records `launcher`, `stopped_runs`, and `stop_failures`.
It records `handoff_path` and `handoff_sha256`, plus `thread_snapshot_path`
and `thread_snapshot_sha256`, for the files the postmaster wrote. A nonstandard
launcher produces a warning. On failure, replay stops every unfinished wake;
stop failures appear on stderr and in `stop_failures`.

## Resuming the live conversation

A live claude seat is one conversation per thread: the postmaster creates a
session at the seat's first wake and resumes it on every later wake there.
To replay that seat rather than a fresh one, pass the live session:

```sh
scripts/lkml-replay.sh ... \
    --session-transcript <session-id>.jsonl --session-id <session-id> \
    --session-cut <replayed-wake-spawned_at> --live-cli-version <version>
```

The transcript is the claude JSONL file from the live seat's session store,
copied by the operator; a sibling directory of the same name next to it
(subagent transcripts) is picked up too. `--session-cut` is the replayed
wake's `spawned_at`, an ISO-8601 UTC time. The three options go together;
any one alone is refused with exit 2. `--live-cli-version` is the version
in the live wake's init line; a resumed replay without it is refused with
exit 2. Only claude seats can resume; a seat
whose persona names another harness is refused.

Only entries strictly before the cut are kept: the file is cut before its
first entry stamped at or after the cut, so the reply being tested never
reaches the seat. Untimestamped lines are kept only ahead of that point.
Entries after the cut may be slightly out of order among themselves; a
later line stamped before the cut means the file is not in order, and the
replay refuses (exit 2). Subagent transcripts are cut the
same way; other files in the sibling directory are copied as they are.

The cut file is placed where the postmaster's own resume path finds it: the
seat's session store, under the claude project key of the wake's working
directory (`/work/clone` for k8s), with the id in the postmaster's sessions record. The
transcript's content, including its recorded working directory, is not
rewritten. The replay passes no resume flag of its own.

claude starts fresh when a resume fails and still replies, so after the
harvest the replay reads the wake's init event. If its session id is not
`--session-id`, the replay records `resumed: false` and exits 3. A resumed
replay records `resumed: true`.
It then scans entries written by the replayed wake for a `thinking_drop`
attachment. If found, `replay.json` records `faithful: false` and only the
drop's reason, reason counts and block count; exit 4 means do not score the
run. A resumed run records `faithful: true` only when it may be scored:
no drop and the live CLI version; a fresh run records `faithful: null`.

`replay.json` records the transcript's path and SHA-256, the seeded file's
path and SHA-256, the cut, entries kept and dropped, the session id, the id
the wake reported (`init_session_id`) and `cli_version`, from the init event
or else the launcher's `claude --version`. A different version on a resumed
run records both, records `faithful: false` and exits 5; a fresh run given
`--live-cli-version` only warns. A resumed run under
`--allow-unmapped-k8s-model` ran at a different window from the live wake:
it records `faithful: false` and exits 6. Transcript text is
never recorded: a live transcript can hold anything the seat read, including
credentials.

`--session-previous-target SHA` replays a postmaster that starts a follow
seat fresh when its review target moves. The seeded session is recorded as
the seat's review of SHA, so the wake must not resume it and must stage it
at `/thread/previous-transcript.jsonl`. A wake that resumes exits 3; one
whose postmaster logged no `previous-transcript ... staged=yes` event exits
7. Otherwise the run records `faithful: true`; the resume checks above do
not apply. It is refused (exit 2) with `--review-target-mode sets`, and the
experiment spec refuses `previous_target` under `review_target_mode: sets`:
the live postmaster never starts a `sets` seat fresh, it always resumes.

A host resume can change the conversation prefix because its working path,
OS and injected project context differ from the live pod. Claude may then
drop earlier thinking blocks with `prefix_mismatch`; use a k8s wake in the
live image and require `faithful: true` before treating its reply as evidence.

The earlier turns of a resumed conversation were written under whatever
persona and prompt text ran at those live wakes. A persona arm therefore
measures the new text deployed mid-thread at the cut, not a seat that had it
from its first wake.

## Upstream-head state

The replay marks every message before the cut as routed, so the postmaster
never sees their `X-Upstream-Head` headers. A live postmaster would have
written the thread's upstream-head file when it routed them, and a seat that
pushes code reads it. So before the wake the replay applies the staged
postmaster's own `pm_record_upstream_head` to messages `1..cut` in order (the
cut message included): a non-fleet sender's well-formed header writes
`$MAIL_ROOT/.postmaster/upstream-head/<thread>.env`, the last accepted one
wins, a fleet sender's or malformed header is ignored, and a thread with no
header gets no file. The postmaster's fleet test reads the replay's one-seat
registry, which would call every other seat a non-fleet sender, so a shim
answers for it: a sender is a fleet sender when the replayed ref (plus overlay)
has a persona file of that name. `replay.json` records `upstream_head_seeded`:
`{headers_seen, ignored, state, review_target, consumed_by_wake}`, `state`
being the seeded branch, sha and message id, or `null` when nothing was
seeded.

What reads the seed depends on the seat's review-target mode, which the
operator states: `--review-target-mode follow|sets` (default `follow`). The
replay cannot read the live site's fleet config, so it never guesses.

With `follow` the seed is recorded, not used: the postmaster reads the
upstream-head file only for a `sets` seat or to re-freeze an orphaned target,
which cannot happen when the review sha is in the project. `replay.json` says
so with `review_target: "follow"` and `consumed_by_wake: false`. Do not read a
non-null `state` as evidence that the wake saw it.

## Replaying the author seat: `--review-target-mode sets`

Live, the author seat (the one that writes the code and posts each version)
is registered `review-target: sets`. With `sets` the replay's one-seat
registry says so too, and the staged postmaster runs its own `sets` paths on
the seeded file; the replay rebuilds none of them:

- the upstream-head fetch gate: the seeded sha must be in `--project` (the
  postmaster fetches the branch from `origin` and waits its fetch window
  first); while it is absent the seat is not woken, and the replay times out;
- `--extra-ref upstream=<sha>` on the seat's k8s launch;
- the review-target checkout, which a `sets` seat takes only until it has a
  lineage branch on the thread (a replay thread never has one);
- the harvest: a `Version:` reply moves the review target, and an ordinary
  reply is stamped with the current `X-Version`.

`sets` requires `--k8s`. The staged postmaster hands a local `sets` seat no
`upstream` ref on a thread with an upstream-head file (it logs
`upstream-head-local-seat` instead) and no prior-head refs, so a host replay
would run a different wake from the live one; it is refused with exit 2.

`replay.json` records `review_target_mode` and `upstream_ref`:
`{expected_sha, received, received_sha, launches, local_seat_event,
matches_seed}`, read from the launch the postmaster wrote (each k8s wake
dir's `fs-argv`) and `postmaster.log`, against the seeded file.
`expected_sha` is `null` when no upstream head was announced before the cut;
the live postmaster then passes no `upstream` ref, nor does the replay, and
`matches_seed` is true. For `sets`, `upstream_head_seeded.consumed_by_wake`
is true when the seeded sha reached the launch. A `sets` wake that was not
launched with exactly the seeded sha records `faithful: false` and exits 8:
do not score it.

## Differences from a live wake

- No grants are seeded, so preview and other granted environments are absent.
- Host mode uses a local bwrap sandbox; `--k8s` uses a pod.
- Live persona and prompt text depend on what was deployed when the wake spawned; pass the ref and overlay live at that time.
- A model alias such as `opus` resolves through the CLI version in the live image; pass a full model ID when known.
- Postmaster refreezes that move a target after a force push without a header cannot be reproduced.
- A seat is replayed as review-target `follow` unless `--review-target-mode sets` says otherwise; a `sets` (author) seat replayed as `follow` gets no `upstream` extra ref and freezes no new version (see Upstream-head state).
- A live `sets` seat past its first wake checks out its own lineage branch; a replayed one checks out the review target, as a first wake does. The two match when the seat's last version set the target to its branch's tip.
- A composed (pipeline) `sets` seat is not reproduced: the replay registers no pipeline.
- A replay whose seat stays silent ends there; a live seat set to `on-silence: retry` is woken again.
- A live claude or codex seat resumes its own conversation from its earlier wakes on the thread. Without the session options a replay starts the seat fresh, so read that result as what a fresh seat does at the cut.

The replay sets both `FORK_SANDBOX_MAIL_ROOT` and `FORK_SANDBOX_CONFIG_DIR`
under its work directory and never calls `--remote`. The local postmaster and
mail commands use those paths. The remote mail client runs only with the
explicit `--remote` verb; a caller's remote mail environment is cleared.

Run the synthetic integration suite with a fork-sandbox checkout:

```sh
tests/lkml-replay-test.sh /path/to/fork-sandbox
```

Without a checkout argument, the suite runs the refusal cases and prints a
SKIP line for postmaster-dependent checks. It replaces the model launcher
with a stub, while using the real postmaster, fleet resolver, mail store and
renderer.

## Experiments: `lkml-experiment.py`

One replay says little; a change to a seat's persona or protocol text is
proven by many. `scripts/lkml-experiment.py` runs a pre-registered
experiment unattended: N replays per arm per case through `lkml-replay.sh`,
one blind judge per valid replay, scoring, and a verdict against a bar
written before the run. It uses only `lkml-replay.sh`'s and `fork-sandbox
run`'s command lines, both configurable.

### Layout and running it

Everything lives under one root (`--root DIR` or `$LKML_EXPERIMENT_ROOT`):

```
<root>/runner.yaml       optional runner config
<root>/queue/*.yaml      one spec per experiment
<root>/<name>/           spec.json (frozen copy, bar included), state/,
                         replays/, scores/, keys.json, results.md
```

Replay work dirs and judge staging live under the work root (`work_root` in
the runner config, default `/var/tmp/claude-scratch/lkml-experiment`):

```
<work_root>/<key>-a<n>/      one replay attempt, named by its blind key
<work_root>/judge/<key>/     judge evidence: rubric, defects, review body only
<work_root>/judge/prompts/   the judge handoff
```

`fork-sandbox run` takes an `--attach-dir` and a handoff only from under
`/var/tmp/claude-scratch/`, so `run` and `validate` refuse a work root
outside it. The root can live anywhere. A work dir is named by the blind key
rather than the case and arm because in host mode the seat's clone sits under
it: its absolute path is in the seat's prompt, and a review that quotes it
would hand the judge the arm.

```sh
scripts/lkml-experiment.py --root ~/experiments validate spec.yaml   # check before queueing
cp spec.yaml ~/experiments/queue/
setsid nohup scripts/lkml-experiment.py --root ~/experiments run > ~/experiments/run.log 2>&1 &
scripts/lkml-experiment.py --root ~/experiments status
scripts/lkml-experiment.py --root ~/experiments report <name>
```

`run` is one long-lived process: it works the queue until every experiment
is settled, writes each `results.md`, runs the on-settle command once per
experiment, and exits 0. It is not a daemon; detach it yourself. A second
`run` on the same root refuses (exit 3, a file lock). To resume after a crash,
a kill or a lost pod, run it again: units with a valid result are never
re-run, units that were in flight go again. Stopping the runner (SIGTERM or
SIGINT) stops its children and returns every unit cut short to pending
without spending a retry. A judge is different: stopping `fork-sandbox run
--wait` stops only the watcher, and the run itself goes on. The runner
records each judge's run dir as soon as the launcher prints it, and on
restart it waits for that run to end and harvests its outbox. It does not
launch a second, paid judge for the same key. "End" is not `exit-code`
alone: fork-sandbox writes that when the agent exits, and only then fetches
the branch back and writes `summary.json`. The runner waits for the run's
own process (`<run-dir>/pid`) to be gone, or, with no pid to read, for
`summary.json`, and never harvests or deletes a run dir before then. A unit that exhausted its
retries is `failed` and stays so; to retry it, delete its file under
`<name>/state/replay/` (and its experiment's `settled.json`).

### Spec

Relative paths resolve against the spec file's directory. Unknown keys and
duplicate keys are refused. The whole spec is validated before anything
runs: every file exists, every arm ref resolves in the lkml-review repo
(`personas_repo` in the runner config), every case's cut is addressed to the
seat, and `lkml-replay.sh --prepare-only` succeeds once per case and arm (its
work dirs are deleted). A spec that fails is reported in the run log, left in
the queue with a `.rejected` file naming the reasons, and never half-run.

```yaml
name: tenant-key-2026          # experiment dir name
seat: core
project: /path/to/project      # local clone replays and judges run against
reps: 5                        # replays per arm per case (default 5)
model: opus                    # replay model; k8s runs accept opus, sonnet, fable
thinking: xhigh
timeout: 3600                  # seconds per replay (default 3600)
mode: k8s                      # k8s | host
# review_target_mode: sets     # the live seat's review-target: follow (default) | sets; sets needs mode k8s
k8s:                           # mode k8s only
  env_file: /path/to/k8s.env
  seat_image: registry.example/seat:sha-0123abc
fork_sandbox:                  # optional: checkout lkml-replay.sh uses, and its commit
  dir: /path/to/fork-sandbox
  ref: 0123456789abcdef0123456789abcdef01234567
claude_credentials: /path/to/credentials.json   # optional
control_arm: current           # the text that ran live
test_arm: proposed             # the text under test
arms:                          # label -> persona text, the two ways lkml-replay.sh takes
  current: {personas_ref: 0123456789abcdef0123456789abcdef01234567}
  proposed:
    personas_ref: 0123456789abcdef0123456789abcdef01234567
    personas_overlay: overlays/proposed        # optional directory of persona files
cases:
  - id: esc1
    kind: escape               # escape: a defect found after sign-off
    export: threads/series.json
    cut: 42                    # message that woke the seat
    attachments_dir: threads/series-attachments
    defects: defects/esc1.md   # `## <id> ...` per defect: site and failure
    context: threads/esc1-at-cut.md   # optional, any case: the thread as it stood at the cut;
                               # the judge gets it as context.md, read-only, never scored
    # review_sha: <40-hex>     # judge checkout; default: the cut message's X-Review-Target
    session:                   # optional: resume or fresh-wake as in the live wake
      transcript: sessions/live.jsonl
      id: 0123abcd-0000-4000-8000-000000000001
      cut: "2026-01-01T00:00:05Z"
      live_cli_version: 2.1.100
      previous_target: 0123456789abcdef0123456789abcdef01234567   # fresh-wake case
  - id: ctl1
    kind: control              # control: no defects; measures noise
    export: threads/other.json
    cut: 17
rubric: rubric.md              # see docs/experiment/rubric-example.md
judge_model: claude-opus-5-5
# judge_prompt: judge-prompt.md   # default docs/experiment/judge-prompt.md
bar:                           # optional; all four fields or none
  test_catch_min: 3            # default ceil(0.6 * reps)
  control_catch_max: 1         # default floor(0.2 * reps)
  escape_fraction: 0.5
  noise_excess_per_5: 1
# seed: any-string             # shuffle seed, default the name
# replay_concurrency, judge_concurrency, launch_interval,
# replay_retries (2), judge_retries (2)   # per-spec overrides
```

The `session` block maps one-for-one onto `lkml-replay.sh`'s
`--session-*` and `--live-cli-version` flags. A replay with a session counts
only if `replay.json` says `faithful: true`; with `previous_target` it also
needs the postmaster log's staged-transcript event and a wake that did not
resume. With `review_target_mode: sets` every replay is launched with
`--review-target-mode sets`, and counts only if `replay.json` records that
mode and an `upstream_ref` whose wake was launched with the seeded upstream
head (or with none, when none was announced before the cut).
A replay that exited non-zero, or whose record does not say what its
case requires, is invalid: it is retried (default 2 retries), then marked
failed with its reason, and never judged or scored. For k8s the launch model
and the context window the wake reported are recorded per replay.

### The bar

The bar is part of the spec and is copied, with defaults filled in, into the
experiment's frozen `spec.json` at start, so it cannot drift. Defaults:

- an escape case **proves** when the test arm is scored `caught` in at least
  ceil(0.6 x reps) reps and the control arm in at most floor(0.2 x reps); a
  `partly` is not a catch. With several defect ids in one case, every id must
  meet both thresholds;
- the change **passes** when it proves on at least `escape_fraction` of its
  escape cases AND on every control case the test arm's blocking points
  called not `real` exceed the control arm's by no more than
  `noise_excess_per_5` per 5 reps (summed over reps);
- any case/arm cell with fewer valid scored reps than `reps` makes the
  verdict **INCONCLUSIVE**, with the missing cells named, whatever the rest
  says.

### Blind judging

Each valid replay gets one `fork-sandbox run --wait` against the project at
the review sha (`--checkout`), `--no-services`, the judge model pinned. Its
evidence dir (`<work_root>/judge/<key>/`, attached with `--attach-dir`) holds
exactly `rubric.md`, `defects.md` (a control case's says there is nothing to
score) and `review.md`, the reply with mail headers stripped, plus
`context.md` when the case gives `context` (the same bytes for every arm's
judge; the prompt has the judge check the review's claims about the thread
against it and never score text found only there). Units get
opaque keys from a seeded shuffle; the key-to-arm map is
`<name>/keys.json`, outside every evidence dir; judge branches are
`sbx-lkml-judge-<key>`; judges launch in the shuffled order. A judge whose
outbox has no valid `score.json` is retried (default 2), then failed.
`score.json` must carry `defects` (every defect id with `caught`/`partly`/
`missed`), `verdict` and `other_blocking` (each point called `real`,
`plausible` or `wrong`; an entry may carry other fields too, such as
`raised_as`); `docs/experiment/judge-prompt.md` and
`rubric-example.md` are the generic prompt and rubric to start from.

### Runner config

`<root>/runner.yaml` (all optional):

```yaml
replay_script: /path/to/lkml-replay.sh   # default: the sibling script
fork_sandbox_cmd: fork-sandbox
personas_repo: /path/to/lkml-review      # where arm refs resolve
work_root: /var/tmp/claude-scratch/lkml-experiment   # replay work dirs, judge staging; must be under /var/tmp/claude-scratch/
replay_concurrency: 2
judge_concurrency: 4
launch_interval: 60       # minimum seconds between successive replay launches
quota_gate: /path/to/command   # exit 0 = go; run before every paid launch
quota_interval: 300       # seconds between re-checks while paused
on_settle: /path/to/command    # run once per experiment: <name> <report-path>
fork_runs_root: /var/tmp/claude-scratch/forks   # fork-sandbox run dirs are removed only inside this
```

`--replay-concurrency` and `--judge-concurrency` override the config; a spec
can only lower its own share. The launch interval exists because concurrent
launches share a host-side push slot cap, and a launch that waits too long
fails. The quota gate is any command: while it exits non-zero the runner
launches no judge, replay or paid reviewer, re-checks every
`quota_interval`, and logs one line on pausing and one on resuming. A
sealed plain-review arm (`harness: pi`, below) spends no paid account and
never asks the gate: its reviews launch while the gate is paused. With no
gate configured there is none. The
on-settle command runs at most once per experiment, after `results.md` is
written (a marker is written first, so a crash between the two skips the
hook rather than repeating it).

After each replay the runner keeps `replay.json`, the wake summary and the
reply under `<name>/replays/<unit>/`, then deletes the work dir (it holds the
seeded transcript), the k8s fork run dir, and, for k8s replays, the review
refs pinned under `refs/fork-sandbox/review/<replay thread>/`. Only that
thread's refs are touched: the thread id must differ from every source thread
in the spec and from the record's `source_thread`. A host replay shares its
source thread's id, so host mode deletes no refs; clean those after the last
one. A k8s wake's branch, `sbx-mail-<first 8 of the thread>-<seat>-<seq>`,
is fetched back into the project; the runner deletes the branches the
replay's own run records name, in that exact shape, with `git branch -D`
(which refuses a checked-out branch). A branch name carries only the
thread's first 8 hex, so nothing is deleted when that prefix matches any
source thread's. Logs, `status` and reports carry metadata only (ids, exit codes,
counts, paths, costs, verdicts), never message or transcript contents.

Judge runs, and the reviewer runs of a plain review (below), are cleaned up
in every mode once their result is harvested and their retry decided,
valid or not: the run dir (about half a gigabyte) is deleted, only inside
`fork_runs_root` and never a path the runner protects, and the branch the
run fetched into the project is deleted by the exact name recorded for
that attempt, only if it exists and starts with the runner's own
`sbx-lkml-judge-` or `sbx-lkml-review-`. Nothing is deleted by pattern.
A run cut short by a stop is kept for the restart to harvest. A run the
launcher gave up on (`--wait-timeout`, or a restart's wait that ran out) is
stopped with `fork-sandbox stop <run-dir>` before its retry, so it neither
spends beside the retry nor later fetches a branch nobody deletes; then it
is cleaned up like any other. A cleanup
failure is logged and noted in the unit's state file, and neither stops
the other cleanups nor fails the unit.

### Status and report

`status` prints the runner's state and, per experiment, replays and judges
done / running / failed / pending, how many units are waiting on the quota
gate, and the verdict once settled. `report <name>` rewrites
`<name>/results.md` and prints `VERDICT: PASS|FAIL|INCONCLUSIVE` with the bar's
arithmetic. The report has the case x arm table of caught / partly / missed
out of reps, blocking points by call per arm and case, the seat's verdict
tags, replay validity and failures, and cost and wall time from the wake
summaries.

### Plain review: `mode: plain-review`

Every replay experiment asks whether persona text makes a seat catch what
escaped the panel. A plain-review experiment asks the question before it:
how often does one ordinary, whole-PR review (one session told "review
this PR", the review developers run by hand) catch those same escaped
defects? If it does, the panel's target is reachable; if not, the escapes
come from something else.

Its unit is not a replay but one `fork-sandbox run --wait` per case, arm
and rep:

```
fork-sandbox run --wait --wait-timeout <timeout> --harness <h> [--network sealed]
    [--model <m>] [--model-endpoint <url>] [--effort <e> | --codex-args <a>]
    --branch sbx-lkml-review-<key>[-r<n>] --checkout <review_sha> --no-services
    [--attach-dir <dir with pr.md>] <project> <rendered prompt>
```

`--network sealed` and `--model-endpoint` are a pi arm's only: a sealed pi
session against the self-hosted OpenAI-compatible endpoint the arm names,
for that run only. Two pi arms in one experiment may point at two
different servers. Claude and codex arms' argv carries neither. A pi arm
needs a fork-sandbox whose `run` takes `--model-endpoint`; an older one
refuses the flag, and each such review fails as an attempt (no run dir)
until its retries run out. fork-sandbox, not this runner, probes the
endpoint's health.

The handoff is the arm's review prompt with `{base}` and `{head}` replaced
by the case's full shas, written to `<work_root>/review/<key>/handoff.md`;
the cover, when the case has one, is copied to
`<work_root>/review/<key>/attach/pr.md` and that dir, holding nothing else,
is attached. Both, and the branch, are named by the blind key, never the
arm. The result is the run's `outbox/review.md`: a run without a non-empty
one is a failed attempt, retried up to `replay_retries` and then failed.
Harvest keeps it as `<name>/replays/<unit>/review.md` and records the
run's exit code and, from `fork-sandbox status --json <run-dir>`, its wall
time, cost (`cost_usd`, null for codex, as reported for a sealed pi run:
zero or null, never invented) and token counts. The judge reads
that file verbatim as `review.md` (no mail headers to strip) beside the
rubric and the case's defects, exactly as for a replay.

The units go through the replay scheduler: the same concurrency, quota
gate, launch spacing and stop semantics, except that a pi arm's reviews do
not ask the quota gate. An arm's `max_concurrency` is a further cap inside
the global and per-experiment `replay_concurrency`: a unit whose arm
already has that many reviews running is skipped and the next candidate
considered, so other arms keep launching. A run an earlier runner left in
flight counts toward its arm's total from the restart on, before its
resume is reached; the resume itself is never held by the cap. Use it for
a server with fewer production slots than the global cap. As for a judge, a reviewer run's
dir is recorded the moment the launcher prints it, so a restart harvests
a run that finished, or is still going, while the runner was down rather
than paying for another.

```yaml
name: plain-baseline-2026
mode: plain-review
project: /path/to/project
reps: 5
timeout: 3600                  # seconds the launcher waits for one review
review_prompt: prompts/review.md   # must contain {base} and {head}
arms:                          # label -> reviewer; labels never reach a reviewer or judge
  first:  {harness: claude, model: claude-opus-5-5, effort: high}
  second: {harness: codex, codex_args: "-c model_reasoning_effort=high"}
  third:
    harness: codex
    model: some-codex-model
    review_prompt: prompts/review-terse.md   # this arm's own prompt, over the spec's
  fourth:                      # a sealed pi session against a self-hosted server
    harness: pi
    model: open-model-a        # passed verbatim as --model
    endpoint: http://model-a.example:8001/v1
    pi_args: "--thinking high" # optional, pi only: passed verbatim as --pi-args
    max_concurrency: 1         # optional, any arm: never more than 1 running
cases:
  - id: esc1
    kind: escape
    base_sha: 0123456789abcdef0123456789abcdef01234567   # full shas, base an ancestor of head
    review_sha: 89abcdef0123456789abcdef0123456789abcdef
    defects: defects/esc1.md
    cover: covers/esc1.md      # optional: handed to the reviewer as pr.md
  - id: ctl1
    kind: control
    base_sha: 0123456789abcdef0123456789abcdef01234567
    review_sha: fedcba9876543210fedcba9876543210fedcba98
rubric: rubric.md
judge_model: claude-opus-5-5
bar: {report_only: true, reachable_min: 3}   # optional; default ceil(0.6 * reps)
```

Validation, beyond the common keys:

- the replay-only keys are refused, so a spec mixed up between the modes
  fails loudly: `seat`, `model`, `thinking`, `k8s`, `fork_sandbox`,
  `review_target_mode`, `claude_credentials`, `allow_unmapped_k8s_model`,
  `control_arm` and `test_arm`; an arm's `personas_*`; a case's `export`,
  `cut`, `session`, `context`, `attachments_dir` and
  `allow_missing_attachments`. A replay spec refuses `review_prompt`, and
  a replay case `base_sha` and `cover`;
- an arm names `harness` (`claude`, `codex` or `pi`); `model` is required
  for claude and pi and passed through verbatim; a codex arm may leave it
  out, and is then launched with no `--model` so codex runs on the
  account's default (an account can refuse a pinned model). `effort` is
  for claude only, `codex_args` for codex only, `endpoint` for pi only and
  required there: an `http://` or `https://` URL with a host. `pi_args`,
  for pi only, is passed verbatim as `--pi-args` (e.g. `--thinking high`
  for a server that refuses pi's default reasoning effort);
- `max_concurrency`, on any arm, is an integer >= 1;
- an arm's own `review_prompt` overrides the spec's; every arm must end
  up with one, and every prompt an arm uses must contain both `{base}`
  and `{head}`;
- a case's `review_sha` and `base_sha` are full 40-hex commits in the
  project, different, the base an ancestor of the head;
- no arm label may appear, as a word, in a prompt, cover, rubric or
  defects file; nor, anywhere and in any case, a pi arm's endpoint host or
  model id. The endpoint and model reach only the launcher's flags, never
  the rendered prompt, attach dir, branch name or judge handoff.

The bar is report-only: no PASS or FAIL. `report` prints
`VERDICT: REPORT-ONLY` and the summary, in which each escape defect is
**REACHABLE** when any one arm is scored `caught` (not `partly`) on at
least `reachable_min` reps, with the count of reachable defects of all
escape defects. A case/arm cell with fewer valid scored reps than `reps`
is marked **INCOMPLETE** rather than counted, and a defect no arm has
reached yet with such a cell is INCOMPLETE, not "not reachable" (a cell's
catches can only grow as its missing reps are scored). `results.md` also
has, per case and defect, each arm's caught / partly / missed and how
many catches were raised `blocking` (the judge's `raised_as`); per
control case, each arm's other blocking points by call; and per arm, the
reviewer runs' cost and wall time totals, with runs that report no cost
counted apart rather than as $0. `results.md`'s arm table shows each
arm's harness, model, endpoint (host:port, a pi arm's only), effort or
codex args and `max_concurrency`; `report` prints each arm's harness and
model, and a pi arm's endpoint, before the summary. `status` counts this
mode's units as reviews, and a pi arm's pending reviews are not counted
as waiting on the quota gate.

Tests: `tests/lkml-experiment-test.sh` (stubs for the replay script and
`fork-sandbox`; no model, cluster or network).
