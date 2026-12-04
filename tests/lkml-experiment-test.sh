#!/usr/bin/env bash
# lkml-experiment-test.sh -- exercise scripts/lkml-experiment.py.
#
# No model, cluster or network: the replay script and the fork-sandbox
# command are stubs (tests/lkml-experiment-test.d/) that write canned
# replay.json, replies, summaries and score.json files, steered by files in
# a per-scenario control dir ($CTL). The project is a synthetic git repo.
#
# Usage: tests/lkml-experiment-test.sh
set -uo pipefail
repo=$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/.." && pwd)
exp_py=$repo/scripts/lkml-experiment.py
d=$repo/tests/lkml-experiment-test.d
pass=0 fail=0
ok() { printf 'ok   %s\n' "$1"; pass=$((pass+1)); }
no() { printf 'FAIL %s\n' "$1"; fail=$((fail+1)); }
check() { if "$@"; then ok "$label"; else no "$label"; fi; }
tmp=$(mktemp -d /var/tmp/claude-scratch/lkml-experiment-test.XXXXXX)
trap '[[ -z "${KEEP_EXPERIMENT_TEST_TMP:-}" ]] && rm -rf -- "$tmp"' EXIT
export LKML_EXPERIMENT_REPLAY_SCRIPT=$d/replay-stub.py LKML_EXPERIMENT_FORK_SANDBOX=$d/fs-stub.py
export LKML_EXPERIMENT_PERSONAS_REPO=$repo LKML_EXPERIMENT_WORK_ROOT=$tmp/work
export LKML_EXPERIMENT_FORK_RUNS_ROOT=$tmp

# ---- fixtures ------------------------------------------------------------
project=$tmp/project
git init -q "$project"
git -C "$project" -c user.name=t -c user.email=t@example.invalid -c commit.gpgsign=false commit -q --allow-empty -m 'synthetic reviewed commit'
sha=$(git -C "$project" rev-parse HEAD)
src_tid=11111111-1111-4111-8111-111111111111
python3 - "$tmp/thread.json" "$sha" "$src_tid" <<'PY'
import json, sys
path, sha, tid = sys.argv[1:]
ids = [f'00000000-0000-4000-8000-{i:012d}' for i in (1, 2, 3)]
msgs = []
for i, to in enumerate((['@core'], ['@tests'], ['@core']), 1):
    h = [['Message-ID', ids[i-1]], ['Thread-ID', tid], ['From', '@author'], ['To', ', '.join(to)]]
    if i == 3:
        h += [['X-Review-Target', 'main ' + sha], ['X-Review-Target-Set', 'main ' + sha]]
    msgs.append({'seq': i, 'id': ids[i-1], 'headers': h, 'from': '@author', 'to': to, 'cc': [],
                 'body': 'synthetic body\n', 'attachments': []})
json.dump({'thread': tid, 'messages': msgs}, open(path, 'w'))
PY
printf '# Defects\n\n## D1 tenant-key\nSite: cache_key. Failure: key omits the tenant.\n' > "$tmp/defects.md"
printf '# Rubric\n\nScore caught, partly or missed.\n' > "$tmp/rubric.md"
printf '# Thread at the cut\n\nsynthetic discussion\n' > "$tmp/context.md"
printf '{"timestamp":"2026-01-01T00:00:01Z","message":"TRANSCRIPT-MARKER-0"}\n' > "$tmp/session.jsonl"
printf 'K8S_NAMESPACE=fixture\n' > "$tmp/k8s.env"
mkdir "$tmp/overlay"; printf 'persona\n' > "$tmp/overlay/core.md"
read -r new_ref old_ref < <(git -C "$repo" rev-list --max-count=2 HEAD | tr '\n' ' ')
[[ -n "$old_ref" && "$old_ref" != "$new_ref" ]] || { echo 'FAIL need two commits in the repo'; exit 1; }
sid=0123abcd-0000-4000-8000-000000000001
prev_target=$(printf 'c%.0s' {1..40})
ARM_C=quokka ARM_T=walrus
# Plain-review fixtures: a head commit on top of $sha (HEAD does not move),
# and an unrelated root commit that is no ancestor of it.
gitc() { git -C "$project" -c user.name=t -c user.email=t@example.invalid -c commit.gpgsign=false "$@"; }
tree=$(git -C "$project" rev-parse "$sha^{tree}")
head_sha=$(gitc commit-tree "$tree" -p "$sha" -m 'synthetic change under review')
stray_sha=$(gitc commit-tree "$tree" -m 'unrelated root')
printf 'Review the change {base}..{head}. Write outbox/review.md.\n' > "$tmp/review-prompt.md"
printf 'Second prompt: read {base}..{head} closely, then write outbox/review.md.\n' > "$tmp/review-prompt-b.md"
printf 'Review {base} and nothing else.\n' > "$tmp/review-prompt-nohead.md"
printf '# Cover\n\nsynthetic cover letter\n' > "$tmp/cover.md"
ARM_A=heron ARM_B=otter

# mkplain <path> <name> <reps>: a plain-review spec, one claude and one codex
# arm, an escape case with a cover and a control case without.
mkplain() {
    cat > "$1" <<SPEC
name: $2
mode: plain-review
project: $project
reps: $3
timeout: 60
rubric: $tmp/rubric.md
judge_model: claude-judge-model
seed: fixed-seed
review_prompt: $tmp/review-prompt.md
arms:
  $ARM_A: {harness: claude, model: claude-model-x, effort: high}
  $ARM_B: {harness: codex, model: codex-model-y, codex_args: "-c reasoning=high"}
cases:
  - {id: esc1, kind: escape, review_sha: $head_sha, base_sha: $sha, defects: $tmp/defects.md, cover: $tmp/cover.md}
  - {id: ctl1, kind: control, review_sha: $head_sha, base_sha: $sha}
SPEC
}
# setplain <arm-A outcomes> <arm-B outcomes> for case esc1, as json lists.
setplain() {
    printf '{"esc1.%s": %s, "esc1.%s": %s}\n' "$ARM_A" "$1" "$ARM_B" "$2" > "$CTL/outcome.json"
}

# mkpi <path> <name> <reps>: a plain-review spec with two sealed pi arms on
# two invented self-hosted endpoints, and one claude arm.
ARM_P=wren ARM_Q=finch
EP_P=http://model-a.example:8001/v1 EP_Q=https://model-b.example:8443/v1
mkpi() {
    cat > "$1" <<SPEC
name: $2
mode: plain-review
project: $project
reps: $3
timeout: 60
rubric: $tmp/rubric.md
judge_model: claude-judge-model
seed: fixed-seed
review_prompt: $tmp/review-prompt.md
arms:
  $ARM_P: {harness: pi, model: open-weights-a, endpoint: "$EP_P"}
  $ARM_Q: {harness: pi, model: open-weights-b, endpoint: "$EP_Q", pi_args: "--thinking high"}
  $ARM_A: {harness: claude, model: claude-model-x, effort: high}
cases:
  - {id: esc1, kind: escape, review_sha: $head_sha, base_sha: $sha, defects: $tmp/defects.md, cover: $tmp/cover.md}
  - {id: ctl1, kind: control, review_sha: $head_sha, base_sha: $sha}
SPEC
}

# mkspec <path> <name> <mode> <reps>: a two-arm, two-case spec (an escape case
# and a control case whose wake follows a moved review target).
mkspec() {
    local path=$1 name=$2 mode=$3 reps=$4
    {
        cat <<SPEC
name: $name
seat: core
project: $project
reps: $reps
model: opus
thinking: high
timeout: 60
mode: $mode
control_arm: $ARM_C
test_arm: $ARM_T
rubric: $tmp/rubric.md
judge_model: claude-judge-model
seed: fixed-seed
arms:
  $ARM_C: {personas_ref: $old_ref}
  $ARM_T: {personas_ref: $new_ref, personas_overlay: $tmp/overlay}
cases:
  - {id: esc1, kind: escape, export: $tmp/thread.json, cut: 3, defects: $tmp/defects.md}
  - id: ctl1
    kind: control
    export: $tmp/thread.json
    cut: 3
    session: {transcript: $tmp/session.jsonl, id: $sid, cut: "2026-01-01T00:00:05Z", live_cli_version: 9.9.9, previous_target: $prev_target}
SPEC
        [[ "$mode" != k8s ]] || printf 'k8s: {env_file: %s, seat_image: "registry.example/seat:sha-ab12"}\n' "$tmp/k8s.env"
    } > "$path"
}

# world <label>: a fresh root and control dir; exports R and CTL.
world() {
    R=$tmp/root-$1 CTL=$tmp/ctl-$1
    mkdir -p "$R/queue" "$CTL"
    export CTL R
    cat > "$tmp/gate.sh" <<'G'
#!/bin/sh
[ ! -e "$CTL/pause" ]
G
    # shellcheck disable=SC2016 # the stub expands these when it runs.
    printf '#!/bin/sh\necho "$1 $2" >> "$CTL/settle.log"\n' > "$tmp/settle.sh"
    chmod +x "$tmp/gate.sh" "$tmp/settle.sh"
    cat > "$R/runner.yaml" <<YAML
poll_interval: 0.02
launch_interval: 0
quota_interval: 0.3
replay_concurrency: 4
judge_concurrency: 4
quota_gate: $tmp/gate.sh
on_settle: $tmp/settle.sh
YAML
}
runit() { python3 -I "$exp_py" --root "$R" "$@"; }
count() { [[ -f "$1" ]] && wc -l < "$1" || echo 0; }
# setoutcomes <control-arm outcomes> <test-arm outcomes> for case esc1, as json lists.
setoutcomes() {
    printf '{"esc1.%s": %s, "esc1.%s": %s}\n' "$ARM_C" "$1" "$ARM_T" "$2" > "$CTL/outcome.json"
}
verdict() { runit report "$1" 2>/dev/null | sed -n 's/^VERDICT: //p'; }
# runner_branches: the project's branches with the runner's own prefixes
# for this world's own keys. Scoped to the world: scenario E's SIGKILL can
# orphan a judge launched before it printed its run dir, whose branch no
# state ever recorded (the documented SIGKILL limit).
runner_branches() {
    local keys
    keys=$(python3 -I -c 'import glob, json, sys; print("|".join(k for f in glob.glob(sys.argv[1] + "/*/keys.json") for k in json.load(open(f))))' "$R")
    [[ -n "$keys" ]] || return 0
    git -C "$project" for-each-ref --format='%(refname:short)' refs/heads/ \
        | grep -E "^sbx-lkml-(judge|review)-($keys)(-r[0-9]+)?\$"
}
no_runner_branches() { [[ -z "$(runner_branches)" ]]; }
empty_dir() { [[ -z "$(ls -A "$1" 2>/dev/null)" ]]; }

# ---- validation ----------------------------------------------------------
world val
mkspec "$R/good.yaml" valid host 2
label='validate accepts a good spec'; check runit validate "$R/good.yaml"
bad() { # name sed-expr expected-text
    sed "$2" "$R/good.yaml" > "$R/bad-$1.yaml"
    runit validate "$R/bad-$1.yaml" > "$R/bad-$1.out" 2>&1
    local rc=$?
    [[ $rc -ne 0 ]] && grep -q -- "$3" "$R/bad-$1.out"
}
label='validate refuses a missing rubric'; check bad rubric "s|^rubric: .*|rubric: $tmp/nope.md|" 'rubric: file does not exist'
label='validate refuses an unknown arm ref'; check bad ref "s|personas_ref: $old_ref|personas_ref: 0000000000000000000000000000000000000000|" 'does not resolve'
label='validate refuses a partial bar'; check bad bar '/^seed:/a bar: {test_catch_min: 3}' "missing field 'control_catch_max'"
label='validate refuses a case cut not addressed to the seat'; check bad cut '/id: esc1/s/cut: 3/cut: 2/' 'not addressed to @core'
label='validate refuses a missing defects file'; check bad defects "s|defects: .*}|defects: $tmp/none.md}|" 'defects: file does not exist'
label='validate refuses an unknown key'; check bad key '/^seed:/a surprise: 1' "unknown key 'surprise'"
label='validate refuses a duplicate key'; check bad dup '/^seed:/a seat: core' 'duplicate key'
label='validate refuses an unknown review_target_mode'; check bad rtm '/^seed:/a review_target_mode: lead' 'review_target_mode: must be follow or sets'
label='validate refuses review_target_mode sets on the host'; check bad rtmhost '/^seed:/a review_target_mode: sets' 'review_target_mode: sets needs mode k8s'
mkspec "$R/good-k8s.yaml" valid k8s 2
label='validate accepts the k8s spec'; check runit validate "$R/good-k8s.yaml"
sed -e '/^seed:/a review_target_mode: sets' "$R/good-k8s.yaml" > "$R/bad-rtmprev.yaml"
runit validate "$R/bad-rtmprev.yaml" > "$R/bad-rtmprev.out" 2>&1; rc=$?
label='validate refuses previous_target under review_target_mode sets'; check test "$rc" -ne 0
label='the sets previous_target refusal says why'; check grep -q 'ctl1.session.previous_target: not with review_target_mode sets; the live postmaster never starts a sets seat fresh' "$R/bad-rtmprev.out"
sed -e '/^seed:/a review_target_mode: sets' -e 's/, previous_target: [0-9a-f]*}/}/' "$R/good-k8s.yaml" > "$R/good-sets.yaml"
label='validate accepts a sets spec without previous_target'; check runit validate "$R/good-sets.yaml"
label='validate refuses a missing context file'; check bad context "s|defects: $tmp/defects.md}|defects: $tmp/defects.md, context: $tmp/no-context.md}|" 'context: file does not exist'
label='validate refuses equal control and test arms'; check bad arms "s/^test_arm: .*/test_arm: $ARM_C/" 'must differ'
cp "$R/bad-cut.yaml" "$R/queue/bad.yaml"; cp "$R/good.yaml" "$R/queue/good.yaml"
sed -i 's/^name: valid/name: valid-two/' "$R/queue/good.yaml"
sed -i 's/^name: .*/name: halfrun/' "$R/queue/bad.yaml"
runit run > "$R/run.out" 2>&1; rc=$?
label='run exits 0 with a rejected spec in the queue'; check test "$rc" -eq 0
label='a rejected spec is reported'; check grep -q 'bad.yaml rejected' "$R/run.out"
label='a rejected spec leaves no experiment directory'; check test ! -e "$R/halfrun"
label='a rejected spec launches nothing'; check bash -c "! grep -q halfrun '$CTL/replay.log' 2>/dev/null"
label='the good spec beside it still runs'; check test -f "$R/valid-two/results.md"
label='prepare-only copies are removed'; check bash -c "[[ -z \$(ls '$tmp/work' | grep '^validate-') ]]"

# ---- scenario A: k8s, PASS, blindness, cleanup, on-settle, idempotence ----
world a
mkspec "$R/queue/a.yaml" exp-one k8s 5
setoutcomes '["missed","missed","missed","missed","missed"]' '["caught","caught","caught","caught","partly"]'
printf '{"ctl1.%s": [["real"],[],[],[],[]], "ctl1.%s": [["wrong"],[],[],[],[]]}\n' "$ARM_T" "$ARM_C" > "$CTL/blocking.json"
git -C "$project" update-ref "refs/fork-sandbox/review/$src_tid/head-1" "$sha"
printf '["esc1.%s.1"]\n' "$ARM_T" > "$CTL/tid-is-source.json"
# A live wake branch of the source thread, and an unrelated branch a run
# record names: neither is the replay's to delete.
git -C "$project" branch -f "sbx-mail-${src_tid:0:8}-core-9" "$sha"
git -C "$project" branch -f keep-me "$sha"
# A branch with the runner's prefix that no run recorded: never deleted by pattern.
git -C "$project" branch -f sbx-lkml-judge-decoy "$sha"
printf '["esc1.%s.2"]\n' "$ARM_C" > "$CTL/rogue-branch.json"
runit run > "$R/run.out" 2>&1; rc=$?
label='A: run exits 0'; check test "$rc" -eq 0
label='A: exactly cases x arms x reps replays'; check test "$(count "$CTL/replay.log")" -eq 20
label='A: exactly one judge per replay'; check test "$(count "$CTL/judge.log")" -eq 20
label='A: verdict PASS (boundary noise of exactly 1 allowed)'; check test "$(verdict exp-one)" = PASS
label='A: results.md written'; check test -f "$R/exp-one/results.md"
label='A: on-settle ran once with name and report path'; check test "$(cat "$CTL/settle.log")" = "exp-one $R/exp-one/results.md"
before=$(count "$CTL/replay.log")
runit run > "$R/run2.out" 2>&1; rc=$?
label='A: a second run exits 0'; check test "$rc" -eq 0
label='A: a second run launches nothing'; check test "$(count "$CTL/replay.log")" -eq "$before" -a "$(count "$CTL/judge.log")" -eq 20
label='A: on-settle did not run again'; check test "$(count "$CTL/settle.log")" -eq 1
label='A: the bar is written into the spec copy'; check python3 -I - "$R/exp-one/spec.json" <<'PY'
import json, sys
bar = json.load(open(sys.argv[1]))['bar']
assert bar == {'test_catch_min': 3, 'control_catch_max': 1, 'escape_fraction': 0.5, 'noise_excess_per_5': 1}, bar
PY
label='A: the replay launch carried the arm flags'; check python3 -I - "$CTL/replay.log" "$new_ref" "$tmp/overlay" "$sid" <<'PY'
import json, sys
rows = [json.loads(l) for l in open(sys.argv[1])]
t = [r for r in rows if r['ref'] == sys.argv[2] and r['unit'].startswith('ctl1')][0]['argv']
assert '--personas-overlay' in t and sys.argv[3] in t and '--k8s' in t and sys.argv[4] in t
assert '--session-previous-target' in t and '--seat-image' in t
PY
label='A: kept the replay record, summary and reply'; check bash -c "[[ -f '$R/exp-one/replays/esc1.$ARM_T.2/replay.json' && -f '$R/exp-one/replays/esc1.$ARM_T.2/summary.json' && -f '$R/exp-one/replays/esc1.$ARM_T.2/reply.msg' ]]"
label='A: work dirs (seeded transcript) removed'; check bash -c "[[ -z \$(ls '$tmp/work' | grep -E '^j[0-9a-f]+-a[0-9]+\$') ]]"
label='A: every judge run dir removed after harvest'; check empty_dir "$CTL/judgeruns"
label='A: every judge branch fetched into the project deleted'; check no_runner_branches
label='A: a runner-prefixed branch no run recorded is kept'; check git -C "$project" show-ref --verify --quiet refs/heads/sbx-lkml-judge-decoy
label='A: the judge state records the cleanup'; check python3 -I - "$R/exp-one/state/judge" <<'PY'
import json, os, sys
d = sys.argv[1]
for fn in os.listdir(d):
    st = json.load(open(os.path.join(d, fn)))
    assert st['cleanup'][-1]['notes'] == ['run dir removed', 'branch deleted'], st
PY
label='A: k8s fork run dirs removed';check bash -c "[[ -z \$(ls '$CTL/k8s' 2>/dev/null) ]]"
label="A: the replay thread's refs were deleted"; check python3 -I - "$project" "$src_tid" <<'PY'
import subprocess, sys
out = subprocess.check_output(['git', '-C', sys.argv[1], 'for-each-ref', '--format=%(refname)', 'refs/fork-sandbox/review/'], text=True).split()
assert out == [f'refs/fork-sandbox/review/{sys.argv[2]}/head-1'], out
PY
label="A: the replay threads' wake branches were deleted, the source thread's and others kept"; check python3 -I - "$project" "$src_tid" <<'PY'
import subprocess, sys
out = subprocess.check_output(['git', '-C', sys.argv[1], 'for-each-ref', '--format=%(refname:short)', 'refs/heads/'], text=True).split()
src = sys.argv[2][:8]
assert 'keep-me' in out, out
assert sorted(b for b in out if b.startswith('sbx-mail-')) == [f'sbx-mail-{src}-core-1', f'sbx-mail-{src}-core-9'], out
PY
label='A: a follow spec freezes and passes review_target_mode follow'; check python3 -I - "$R/exp-one/spec.json" "$CTL/replay.log" <<'PY'
import json, sys
assert json.load(open(sys.argv[1]))['review_target_mode'] == 'follow'
for r in (json.loads(l) for l in open(sys.argv[2])):
    a = r['argv']
    assert a[a.index('--review-target-mode') + 1] == 'follow', a
PY
label='A: launch model and context window recorded'; check python3 -I - "$R/exp-one/state/replay/esc1.$ARM_T.2.json" <<'PY'
import json, sys
r = json.load(open(sys.argv[1]))['result']['meta']
assert r['launch_model'] == 'opus' and r['init_model'] == 'opus' and r['context_window'] == {'opus': 1000000}, r
PY
label='A: blindness (evidence, args, branches, key map, launch order)'; check python3 -I - "$R" "$CTL" exp-one "$tmp/work/judge" "$ARM_C" "$ARM_T" "$old_ref" "$new_ref" "$tmp/overlay" <<'PY'
import json, os, sys
root, ctl, name, judge_root, *secrets = sys.argv[1:]
keys = json.load(open(f'{root}/{name}/keys.json'))
rows = [json.loads(l) for l in open(f'{ctl}/judge.log')]
for r in rows:
    blob = ' '.join(r['argv'])
    assert not any(s in blob for s in secrets), blob
    assert r['branch'].startswith('sbx-lkml-judge-j') and r['branch'].split('-')[-1] in keys, r['branch']
    assert sorted(os.listdir(r['ev'])) == ['defects.md', 'review.md', 'rubric.md'], os.listdir(r['ev'])
    assert not os.path.abspath(r['ev']).startswith(os.path.abspath(f'{root}/{name}/'))
assert os.path.isdir(judge_root)
for dirpath, _, files in os.walk(judge_root):
    for f in files:
        text = open(os.path.join(dirpath, f), errors='replace').read()
        assert not any(s in text for s in secrets), os.path.join(dirpath, f)
assert not os.path.abspath(f'{root}/{name}/keys.json').startswith(os.path.abspath(judge_root))
for r in rows:
    assert os.path.realpath(r['ev']).startswith(os.path.realpath(judge_root) + '/'), r['ev']
arms = [keys[r['branch'].split('-')[-1]]['unit'].split('.')[1] for r in rows]
changes = sum(1 for a, b in zip(arms, arms[1:]) if a != b)
assert changes >= 3, arms        # a grouped order has one change
PY
label='A: no replay work dir names an arm label or personas ref'; check python3 -I - "$CTL/replay.log" "$ARM_C" "$ARM_T" "$old_ref" "$new_ref" <<'PY'
import json, os, sys
log, *secrets = sys.argv[1:]
for r in (json.loads(l) for l in open(log)):
    work = r['argv'][r['argv'].index('--work-dir') + 1]
    assert not any(s in work for s in secrets), work
PY
label='A: nothing marked as transcript content reached any log or report'; check bash -c "! grep -rq 'TRANSCRIPT-MARKER' '$R' '$R/run.out'"
label='A: status shows counts, not contents'; runit status > "$R/status.out"; check bash -c "grep -q 'replays 20 done 0 running 0 failed 0 pending of 20' '$R/status.out' && grep -q 'judges 20 done' '$R/status.out' && ! grep -q 'Review text' '$R/status.out'"
label='A: results.md has the arithmetic and no reply text'; check bash -c "grep -q 'proves on 1 of 1 escape cases' '$R/exp-one/results.md' && ! grep -q 'Review text' '$R/exp-one/results.md'"

# ---- scenario B: host mode, FAIL on the escape side ----------------------
world b
mkspec "$R/queue/b.yaml" exp-two host 5
setoutcomes '["missed","missed","missed","missed","missed"]' '["caught","caught","partly","partly","partly"]'
git -C "$project" update-ref -d "refs/fork-sandbox/review/$src_tid/head-1"
git -C "$project" update-ref "refs/fork-sandbox/review/$src_tid/head-1" "$sha"
runit run > "$R/run.out" 2>&1
label='B: FAIL on the escape side (partly is not a catch)'; check test "$(verdict exp-two)" = FAIL
label='B: the arithmetic names the escape shortfall'; check bash -c "runit() { python3 -I '$exp_py' --root '$R' \"\$@\"; }; runit report exp-two | grep -q 'test caught 2/5 (need >= 3)'"
label='B: a host replay shares the source thread, so its refs are left alone'; check bash -c "git -C '$project' rev-parse --verify -q refs/fork-sandbox/review/$src_tid/head-1 >/dev/null"

# ---- scenario C: FAIL on the noise side ----------------------------------
world c
mkspec "$R/queue/c.yaml" exp-three host 5
setoutcomes '["missed","missed","missed","missed","missed"]' '["caught","caught","caught","caught","caught"]'
printf '{"ctl1.%s": [["wrong"],["wrong"],["plausible"],[],[]], "ctl1.%s": [["real"],[],[],[],[]]}\n' "$ARM_T" "$ARM_C" > "$CTL/blocking.json"
runit run > "$R/run.out" 2>&1
label='C: FAIL on the noise side'; check test "$(verdict exp-three)" = FAIL
label='C: the arithmetic names the noise excess'; check bash -c "python3 -I '$exp_py' --root '$R' report exp-three | grep -q 'excess 3 (allowed 1)'"

# ---- scenario D: retries, failures, invalid replays, INCONCLUSIVE --------
world d
mkspec "$R/queue/d.yaml" exp-four host 5
setoutcomes '["missed","missed","missed","missed","missed"]' '["caught","caught","caught","caught","caught"]'
printf '{"esc1.%s.3": {"until_attempt": 99, "mode": "exit"}, "ctl1.%s.1": {"until_attempt": 99, "mode": "unfaithful"}, "ctl1.%s.4": {"until_attempt": 99, "mode": "nostaged"}, "esc1.%s.2": {"until_attempt": 2, "mode": "exit"}}\n' "$ARM_T" "$ARM_T" "$ARM_C" "$ARM_C" > "$CTL/replay-fail.json"
touch "$CTL/judge-nofile-first"
runit run > "$R/run.out" 2>&1; rc=$?
label='D: run exits 0 with failed units'; check test "$rc" -eq 0
label='D: failed units were launched 3 times (2 retries), a flaky one succeeded on its third'; check test "$(count "$CTL/replay.log")" -eq 28
label='D: an invalid replay is never judged (17 valid x 2 judge attempts)'; check test "$(count "$CTL/judge.log")" -eq 34
label='D: INCONCLUSIVE with the missing cell named'; check bash -c "python3 -I '$exp_py' --root '$R' report exp-four | grep -q 'esc1/$ARM_T: 4/5 valid scored reps' && [[ \$(python3 -I '$exp_py' --root '$R' report exp-four | sed -n 's/^VERDICT: //p') = INCONCLUSIVE ]]"
label='D: failures are listed with their reasons'; check bash -c "grep -q 'esc1.$ARM_T.3 (replay): replay exited 4' '$R/exp-four/results.md' && grep -q 'replay not faithful' '$R/exp-four/results.md' && grep -q 'no staged previous-transcript' '$R/exp-four/results.md'"
label='D: status counts the failed units'; check bash -c "python3 -I '$exp_py' --root '$R' status | grep -q 'replays 17 done 0 running 3 failed' || python3 -I '$exp_py' --root '$R' status | grep -q '17 done 0 running 3 failed'"
label='D: on-settle ran once even with failures'; check test "$(count "$CTL/settle.log")" -eq 1

# ---- scenario S: a sets (author) seat --------------------------------------
world s
mkspec "$R/queue/s.yaml" exp-sets k8s 2
# A sets seat always resumes its session live, so its case has no previous_target.
sed -i -e '/^seed:/a review_target_mode: sets' -e 's/, previous_target: [0-9a-f]*}/}/' "$R/queue/s.yaml"
setoutcomes '["missed","missed"]' '["caught","caught"]'
printf '{"esc1.%s.1": {"until_attempt": 1, "mode": "noupstream"}}\n' "$ARM_T" > "$CTL/replay-fail.json"
runit run > "$R/run.out" 2>&1; rc=$?
label='S: run exits 0'; check test "$rc" -eq 0
label='S: spec.json freezes review_target_mode sets'; check python3 -I - "$R/exp-sets/spec.json" <<'PY'
import json, sys
assert json.load(open(sys.argv[1]))['review_target_mode'] == 'sets'
PY
label='S: every replay is launched with --review-target-mode sets'; check python3 -I - "$CTL/replay.log" <<'PY'
import json, sys
rows = [json.loads(l) for l in open(sys.argv[1])]
assert len(rows) == 9, len(rows)
for r in rows:
    a = r['argv']
    assert a[a.index('--review-target-mode') + 1] == 'sets', a
PY
label='S: a replay without the received upstream ref is invalid and retried'; check python3 -I - "$R/exp-sets/state/replay/esc1.$ARM_T.1.json" "$CTL/replay.log" "esc1.$ARM_T.1" <<'PY'
import json, sys
st = json.load(open(sys.argv[1]))
rows = [json.loads(l) for l in open(sys.argv[2]) if json.loads(l)['unit'] == sys.argv[3]]
assert [r['attempt'] for r in rows] == [1, 2], rows
assert st['status'] == 'done' and st['result']['valid'] and st['result']['attempt'] == 2, st
assert any('seeded upstream head' in str(x) for x in st.get('reasons', [])), st
PY
label='S: the replay branches are gone'; check bash -c "[[ -z \$(git -C '$project' for-each-ref --format='%(refname:short)' refs/heads/ | grep '^sbx-mail-' | grep -v '^sbx-mail-${src_tid:0:8}-') ]]"

# ---- scenario X: a case's context reaches its judges, and only its own ----
world x
mkspec "$R/queue/x.yaml" exp-context host 2
sed -i "s|defects: $tmp/defects.md}|defects: $tmp/defects.md, context: $tmp/context.md}|" "$R/queue/x.yaml"
setoutcomes '["missed","missed"]' '["caught","caught"]'
runit run > "$R/run.out" 2>&1; rc=$?
label='X: run exits 0'; check test "$rc" -eq 0
label="X: the context case's judges, both arms, got context.md with the file's bytes"; check python3 -I - "$R/exp-context/keys.json" "$CTL/judge.log" "$tmp/context.md" "$ARM_C" "$ARM_T" <<'PY'
import hashlib, json, sys
keys = json.load(open(sys.argv[1])); want = hashlib.sha256(open(sys.argv[3], 'rb').read()).hexdigest()
rows = [json.loads(l) for l in open(sys.argv[2])]
arms = set()
for r in rows:
    case, arm, _ = keys[r['branch'].split('-')[-1]]['unit'].split('.')
    if case == 'esc1':
        assert r['ctx'] == want and r['ev_files'] == ['context.md', 'defects.md', 'review.md', 'rubric.md'], r
        arms.add(arm)
assert arms == set(sys.argv[4:]), arms
PY
label='X: a case without context keeps the three-file evidence'; check python3 -I - "$R/exp-context/keys.json" "$CTL/judge.log" <<'PY'
import json, sys
keys = json.load(open(sys.argv[1]))
rows = [r for r in (json.loads(l) for l in open(sys.argv[2])) if keys[r['branch'].split('-')[-1]]['unit'].startswith('ctl1.')]
assert len(rows) == 4 and all(r['ctx'] is None and r['ev_files'] == ['defects.md', 'review.md', 'rubric.md'] for r in rows), rows
PY
label='X: spec.json records the context path'; check python3 -I - "$R/exp-context/spec.json" "$tmp/context.md" <<'PY'
import json, sys
cases = {c['id']: c for c in json.load(open(sys.argv[1]))['cases']}
assert cases['esc1']['context'] == sys.argv[2] and cases['ctl1']['context'] is None
PY

# ---- scenario E: kill the runner mid-way, restart -----------------------
world e
mkspec "$R/queue/e.yaml" exp-five host 5
setoutcomes '["missed","missed","missed","missed","missed"]' '["caught","caught","caught","caught","caught"]'
printf '0.4\n' > "$CTL/replay-sleep.json"
printf 'replay_concurrency: 2\n' >> "$R/runner.yaml"; sed -i '0,/^replay_concurrency: 4$/{/^replay_concurrency: 4$/d}' "$R/runner.yaml"
python3 -I "$exp_py" --root "$R" run > "$R/run1.out" 2>&1 &
pid=$!
for _ in $(seq 1 200); do [[ $(count "$CTL/replay.log") -ge 6 ]] && break; sleep 0.05; done
kill -9 "$pid"; wait "$pid" 2>/dev/null
sleep 1                                       # let orphaned stubs finish
ls "$R/exp-five/state/replay" > "$CTL/states-before.txt"
python3 -I - "$R/exp-five/state/replay" > "$CTL/done-before.txt" <<'PY'
import json, os, sys
d = sys.argv[1]
for fn in sorted(os.listdir(d)):
    if json.load(open(os.path.join(d, fn))).get('status') == 'done':
        print(fn[:-5])
PY
before_done=$(count "$CTL/done-before.txt")
label='E: some units had finished before the kill'; check test "$before_done" -ge 1
runit status > "$R/status-mid.out"
label='E: status reads the files without the runner'; check grep -q 'runner: not running' "$R/status-mid.out"
runit run > "$R/run2.out" 2>&1; rc=$?
label='E: the restart exits 0'; check test "$rc" -eq 0
label='E: a unit finished before the kill never ran again'; check python3 -I - "$CTL/replay.log" "$CTL/done-before.txt" <<'PY'
import json, sys, collections
n = collections.Counter(json.loads(l)['unit'] for l in open(sys.argv[1]))
for unit in open(sys.argv[2]).read().split():
    assert n[unit] == 1, (unit, n[unit])
PY
label='E: every unit ends done'; check bash -c "python3 -I '$exp_py' --root '$R' status | grep -q 'replays 20 done 0 running 0 failed 0 pending of 20'"
label='E: judges ran once per replay after the restart'; check bash -c "python3 -I '$exp_py' --root '$R' status | grep -q 'judges 20 done'"

# ---- scenario F: quota gate, lock, launch interval -----------------------
world f
mkspec "$R/queue/f.yaml" exp-six host 2
setoutcomes '["caught","caught"]' '["caught","caught"]'
touch "$CTL/pause"
python3 -I "$exp_py" --root "$R" run > "$R/run.out" 2>&1 &
pid=$!
sleep 1.5
label='F: no replay launched while the gate fails'; check test "$(count "$CTL/replay.log")" -eq 0
runit status > "$R/status-paused.out"
label='F: status says paused and counts the waiting units'; check bash -c "grep -q 'paused on the quota gate' '$R/status-paused.out' && grep -q 'waiting on quota 8' '$R/status-paused.out'"
runit run > "$R/run-b.out" 2>&1; rc=$?
label='F: a second runner on the same root refuses'; check test "$rc" -eq 3
rm -f "$CTL/pause"
wait "$pid"; rc=$?
label='F: the runner finishes once the gate opens'; check test "$rc" -eq 0 -a "$(count "$CTL/replay.log")" -eq 8
label='F: one pause line and one resume line, not one per check'; check test "$(grep -c 'quota gate: paused' "$R/run.out")" -eq 1 -a "$(grep -c 'quota gate: resumed' "$R/run.out")" -eq 1

world g
mkspec "$R/queue/g.yaml" exp-seven host 2
setoutcomes '["caught","caught"]' '["caught","caught"]'
sed -i 's/^launch_interval: 0$/launch_interval: 1/' "$R/runner.yaml"
runit run > "$R/run.out" 2>&1
label='G: eight launches spaced by at least the interval'; check python3 -I - "$CTL/replay.log" <<'PY'
import json, sys
t = [json.loads(l)['t'] for l in open(sys.argv[1])]
assert len(t) == 8, t
gaps = [b - a for a, b in zip(t, t[1:])]
# The runner spaces its launches; the stub stamps its own start, which a
# loaded machine delays by a varying fraction of a second. A runner that
# ignored the interval would show gaps near 0, not near 1.
assert min(gaps) >= 0.6 and (t[-1] - t[0]) / len(gaps) >= 0.95, gaps
PY

# ---- scenario I: every judge fails -------------------------------------
world i
mkspec "$R/queue/i.yaml" exp-eight host 1
touch "$CTL/judge-nofile-always"
runit run > "$R/run.out" 2>&1
label='I: a judge that never writes a score is retried twice, then failed'; check test "$(count "$CTL/judge.log")" -eq 12
label='I: a failed judge attempt is cleaned up too, before its retry'; check empty_dir "$CTL/judgeruns"
label='I: no failed judge left a branch'; check no_runner_branches
label='I: failed judges make the verdict INCONCLUSIVE'; check test "$(verdict exp-eight)" = INCONCLUSIVE
label='I: status counts failed judges'; check bash -c "python3 -I '$exp_py' --root '$R' status | grep -q 'judges 0 done 0 running 4 failed'"

# ---- scenario K: an operator stop spends no replay retry ---------------
world k
mkspec "$R/queue/k.yaml" exp-ten host 2
sed -i '/^seed:/a replay_retries: 0' "$R/queue/k.yaml"
setoutcomes '["missed","missed"]' '["caught","caught"]'
printf '2\n' > "$CTL/replay-sleep.json"
python3 -I "$exp_py" --root "$R" run > "$R/run1.out" 2>&1 &
pid=$!
for _ in $(seq 1 200); do [[ $(count "$CTL/replay.log") -ge 4 ]] && break; sleep 0.05; done
kill -TERM "$pid"; wait "$pid"; rc=$?
label='K: a stopped runner exits non-zero'; check test "$rc" -ne 0
label='K: replays in flight at the stop are pending, not failed (retries 0)'; check bash -c "python3 -I '$exp_py' --root '$R' status | grep -q ' 0 failed [1-9][0-9]* pending of 8'"
label='K: the stop recorded no failure reason'; check bash -c "! grep -rq reasons '$R/exp-ten/state/replay'"
rm -f "$CTL/replay-sleep.json"
runit run > "$R/run2.out" 2>&1; rc=$?
label='K: the restart finishes every replay'; check bash -c "[[ $rc -eq 0 ]] && python3 -I '$exp_py' --root '$R' status | grep -q 'replays 8 done 0 running 0 failed'"

# ---- scenario L: a stopped judge is harvested, not launched again ------
world l
mkspec "$R/queue/l.yaml" exp-eleven host 1
sed -i '/^seed:/a judge_retries: 0' "$R/queue/l.yaml"
setoutcomes '["missed"]' '["caught"]'
printf '3\n' > "$CTL/judge-detach.json"
python3 -I "$exp_py" --root "$R" run > "$R/run1.out" 2>&1 &
pid=$!
for _ in $(seq 1 200); do [[ $(count "$CTL/judge.log") -ge 4 ]] && break; sleep 0.05; done
kill -TERM "$pid"; wait "$pid"
label='L: judges in flight at the stop are pending with their run recorded'; check python3 -I - "$R/exp-eleven/state/judge" <<'PY'
import json, os, sys
d = sys.argv[1]
sts = [json.load(open(os.path.join(d, f))) for f in os.listdir(d)]
assert len(sts) == 4, sts
for st in sts:
    assert st['status'] == 'pending' and not st.get('reasons') and st['inflight']['run_dir'], st
    assert os.path.isdir(st['inflight']['run_dir']) and 'cleanup' not in st, st
PY
runit run > "$R/run2.out" 2>&1; rc=$?
label='L: the restart exits 0 with every judge done'; check bash -c "[[ $rc -eq 0 ]] && python3 -I '$exp_py' --root '$R' status | grep -q 'judges 4 done 0 running 0 failed'"
label='L: no judge was launched a second time'; check test "$(count "$CTL/judge.log")" -eq 4
label='L: the harvested runs are cleaned up after the restart'; check empty_dir "$CTL/judgeruns"
label='L: no judge branch left after the restart'; check no_runner_branches
label='L: the restart says it harvested the runs in flight'; check test "$(grep -c 'resumed: harvesting' "$R/run2.out")" -eq 4

# ---- scenario M: a run dir outside fork-sandbox's runs root is kept -------
world m
mkspec "$R/queue/m.yaml" exp-twelve host 1
setoutcomes '["missed"]' '["caught"]'
elsewhere=$(mktemp -d /var/tmp/claude-scratch/lkml-experiment-elsewhere.XXXXXX)
printf '"%s"\n' "$elsewhere" > "$CTL/rundir-base.json"
runit run > "$R/run.out" 2>&1; rc=$?
label='M: run exits 0 with every judge done'; check bash -c "[[ $rc -eq 0 ]] && python3 -I '$exp_py' --root '$R' status | grep -q 'judges 4 done 0 running 0 failed'"
label='M: a run dir outside the runs root is not deleted'; check test "$(find "$elsewhere" -mindepth 1 -maxdepth 1 | wc -l)" -eq 4
label='M: the kept run dir is logged, the branch still deleted'; check grep -q 'cleanup: run dir kept: RuntimeError; branch deleted' "$R/run.out"
label='M: no judge branch left'; check no_runner_branches
rm -rf -- "$elsewhere"

# ---- plain-review: validation ----------------------------------------------
world pval
mkplain "$R/good.yaml" plain-valid 2
label='plain: validate accepts a good spec'; check runit validate "$R/good.yaml"
pbad() { # name sed-expr expected-text
    sed "$2" "$R/good.yaml" > "$R/bad-$1.yaml"
    runit validate "$R/bad-$1.yaml" > "$R/bad-$1.out" 2>&1
    local rc=$?
    [[ $rc -ne 0 ]] && grep -q -- "$3" "$R/bad-$1.out"
}
label='plain: refuses a seat'; check pbad seat '/^seed:/a seat: core' 'seat: a replay key; mode plain-review does not take it'
label='plain: refuses a spec-level model'; check pbad model '/^seed:/a model: opus' 'model: a replay key'
label='plain: refuses thinking'; check pbad thinking '/^seed:/a thinking: high' 'thinking: a replay key'
label='plain: refuses review_target_mode'; check pbad rtm '/^seed:/a review_target_mode: follow' 'review_target_mode: a replay key'
label='plain: refuses k8s'; check pbad k8s "/^seed:/a k8s: {env_file: $tmp/k8s.env, seat_image: x}" 'k8s: a replay key'
label='plain: refuses fork_sandbox'; check pbad fsb "/^seed:/a fork_sandbox: {dir: $tmp}" 'fork_sandbox: a replay key'
label='plain: refuses control_arm'; check pbad ctlarm "/^seed:/a control_arm: $ARM_A" 'control_arm: a replay key'
label='plain: refuses test_arm'; check pbad tstarm "/^seed:/a test_arm: $ARM_B" 'test_arm: a replay key'
label='plain: refuses a personas_ref on an arm'; check pbad pref "s|effort: high}|effort: high, personas_ref: $old_ref}|" "arms.$ARM_A.personas_ref: a replay key"
label='plain: refuses a case export'; check pbad export "s|cover: $tmp/cover.md}|cover: $tmp/cover.md, export: $tmp/thread.json}|" 'case esc1.export: a replay key'
label='plain: refuses a case session'; check pbad session "s|base_sha: $sha}|base_sha: $sha, session: {id: x}}|" 'case ctl1.session: a replay key'
label='plain: refuses an unknown harness'; check pbad harness 's/harness: codex/harness: gemini/' "arms.$ARM_B.harness: claude, codex or pi"
label='plain: refuses effort on a codex arm'; check pbad cxeffort 's/codex_args: "-c reasoning=high"/effort: high/' "arms.$ARM_B.effort: only for harness claude"
label='plain: refuses codex_args on a claude arm'; check pbad clcodex 's/effort: high}/codex_args: "-c x=1"}/' "arms.$ARM_A.codex_args: only for harness codex"
label='plain: refuses a claude arm without a model'; check pbad clmodel 's/model: claude-model-x, //' "arms.$ARM_A.model: required for harness claude"
sed 's/model: codex-model-y, //' "$R/good.yaml" > "$R/good-cxdefault.yaml"
label='plain: accepts a codex arm without a model'; check runit validate "$R/good-cxdefault.yaml"
label='plain: refuses a base that is no ancestor of the head'; check pbad anc "s|base_sha: $sha}|base_sha: $stray_sha}|" "case ctl1: base_sha ${stray_sha:0:12} is not an ancestor of review_sha ${head_sha:0:12}"
label='plain: refuses a base equal to the head'; check pbad same "s|base_sha: $sha}|base_sha: $head_sha}|" 'case ctl1: base_sha equals review_sha'
label='plain: refuses a short base sha'; check pbad short "s|base_sha: $sha}|base_sha: ${sha:0:12}}|" 'case ctl1.base_sha: required, a full 40-hex commit'
label='plain: refuses a missing base sha'; check pbad nobase "s|, base_sha: $sha}|}|" 'case ctl1.base_sha: required'
label='plain: refuses a head not in the project'; check pbad nohead "s|review_sha: $head_sha, base_sha: $sha}|review_sha: $(printf 'e%.0s' {1..40}), base_sha: $sha}|" 'case ctl1.review_sha: eeeeeeeeeeee is not in the project'
label='plain: refuses a missing cover file'; check pbad cover "s|cover: $tmp/cover.md|cover: $tmp/no-cover.md|" 'case esc1.cover: file does not exist'
label='plain: refuses a prompt without {head}'; check pbad nohead-ph "s|^review_prompt: .*|review_prompt: $tmp/review-prompt-nohead.md|" 'has no {head} placeholder'
label='plain: refuses a spec with no prompt for an arm'; check pbad noprompt '/^review_prompt:/d' "arms.$ARM_A: no review_prompt, its own or the spec's"
label='plain: refuses an arm prompt without a placeholder'; check pbad armph "s|effort: high}|effort: high, review_prompt: $tmp/review-prompt-nohead.md}|" 'review-prompt-nohead.md has no {head} placeholder'
label='plain: refuses a replay bar field'; check pbad bar '/^seed:/a bar: {report_only: true, test_catch_min: 3}' "bar: unknown field 'test_catch_min' (mode plain-review is report-only)"
label='plain: refuses a bar that is not report-only'; check pbad baronly '/^seed:/a bar: {report_only: false, reachable_min: 1}' 'bar.report_only: must be true in mode plain-review'
label='plain: refuses reachable_min above reps'; check pbad barmin '/^seed:/a bar: {report_only: true, reachable_min: 3}' 'bar.reachable_min: an integer from 1 to reps (2)'
sed '/^seed:/a bar: {report_only: true, reachable_min: 1}' "$R/good.yaml" > "$R/good-bar.yaml"
label='plain: accepts a report-only bar'; check runit validate "$R/good-bar.yaml"
sed '/^seed:/a bar: {report_only: true, reachable_min: 1}' "$tmp/root-val/good.yaml" > "$R/bad-replaybar.yaml"
label='a replay spec refuses a report-only bar'; check bash -c "python3 -I '$exp_py' --root '$R' validate '$R/bad-replaybar.yaml' 2>&1 | grep -q \"bar: unknown field 'report_only'\""
printf 'Review {base}..{head}; you are the %s arm.\n' "$ARM_B" > "$tmp/review-prompt-leak.md"
label='plain: refuses a prompt that names an arm'; check pbad leak "s|^review_prompt: .*|review_prompt: $tmp/review-prompt-leak.md|" "names arm '$ARM_B'; no reviewer or judge may see an arm label"
mkplain "$R/rp.yaml" plain-valid 2
sed -i -e '/^review_prompt:/d' -e "s|effort: high}|effort: high, review_prompt: $tmp/review-prompt.md}|" \
    -e "s|codex_args: \"-c reasoning=high\"}|codex_args: \"-c reasoning=high\", review_prompt: $tmp/review-prompt-b.md}|" "$R/rp.yaml"
label='plain: accepts per-arm prompts with no spec-level one'; check runit validate "$R/rp.yaml"

# ---- plain-review: sealed pi arms -------------------------------------------
mkpi "$R/good.yaml" pi-valid 2
label='pi: validate accepts two pi arms and a claude arm'; check runit validate "$R/good.yaml"
label='pi: refuses a pi arm without an endpoint'; check pbad pinoep "s|, endpoint: \"$EP_P\"}|}|" "arms.$ARM_P.endpoint: required for harness pi"
label='pi: refuses an empty endpoint'; check pbad piempty "s|endpoint: \"$EP_P\"|endpoint: \"\"|" "arms.$ARM_P.endpoint: a non-empty http:// or https:// URL"
label='pi: refuses a pi arm without a model'; check pbad pinomodel 's/model: open-weights-a, //' "arms.$ARM_P.model: required for harness pi"
label='pi: refuses a non-http endpoint'; check pbad piftp "s|endpoint: \"$EP_P\"|endpoint: \"ftp://model-a.example/v1\"|" "arms.$ARM_P.endpoint: an http:// or https:// URL with a host, not ftp://model-a.example/v1"
label='pi: refuses an endpoint with no host'; check pbad pinohost "s|endpoint: \"$EP_P\"|endpoint: \"http:///v1\"|" "arms.$ARM_P.endpoint: an http:// or https:// URL with a host"
label='pi: refuses an endpoint on a claude arm'; check pbad clep "s|effort: high}|effort: high, endpoint: \"$EP_P\"}|" "arms.$ARM_A.endpoint: only for harness pi"
label='pi: refuses effort on a pi arm'; check pbad pieffort "s|model: open-weights-a, |model: open-weights-a, effort: high, |" "arms.$ARM_P.effort: only for harness claude"
label='pi: refuses codex_args on a pi arm'; check pbad picx "s|model: open-weights-a, |model: open-weights-a, codex_args: \"-c x=1\", |" "arms.$ARM_P.codex_args: only for harness codex"
printf 'Review {base}..{head} as open-weights-b would.\n' > "$tmp/review-prompt-model.md"
label="pi: refuses a review prompt naming a pi arm's model"; check pbad pimodelleak "s|^review_prompt: .*|review_prompt: $tmp/review-prompt-model.md|" "names arm '$ARM_Q's model; no reviewer or judge may see it"
printf 'Review {base}..{head}; served from MODEL-A.example.\n' > "$tmp/review-prompt-host.md"
label="pi: refuses a review prompt naming a pi arm's endpoint host"; check pbad pihostleak "s|^review_prompt: .*|review_prompt: $tmp/review-prompt-host.md|" "names arm '$ARM_P's endpoint host; no reviewer or judge may see it"
printf '# Cover\n\nbenchmarked on model-b.example:8443\n' > "$tmp/cover-host.md"
label="pi: refuses a cover naming a pi arm's endpoint host"; check pbad picoverleak "s|cover: $tmp/cover.md|cover: $tmp/cover-host.md|" "cover-host.md: names arm '$ARM_Q's endpoint host"
label='pi: refuses pi_args on a claude arm'; check pbad clpiargs 's/effort: high}/pi_args: "--thinking low"}/' "arms.$ARM_A.pi_args: only for harness pi"
label='pi: refuses max_concurrency 0'; check pbad mc0 "s|model: open-weights-a, |model: open-weights-a, max_concurrency: 0, |" "arms.$ARM_P.max_concurrency: must be an integer >= 1"
label='pi: refuses a max_concurrency that is no integer'; check pbad mcstr "s|effort: high}|effort: high, max_concurrency: two}|" "arms.$ARM_A.max_concurrency: must be an integer >= 1"
sed "s|effort: high}|effort: high, max_concurrency: 2}|" "$R/good.yaml" > "$R/good-mc.yaml"
label='pi: accepts max_concurrency on any arm'; check runit validate "$R/good-mc.yaml"
mkspec "$R/replay.yaml" valid host 2
sed '/^seed:/a review_prompt: x.md' "$R/replay.yaml" > "$R/bad-rprp.yaml"
label='a replay spec refuses review_prompt'; check bash -c "! python3 -I '$exp_py' --root '$R' validate '$R/bad-rprp.yaml' 2>&1 | grep -q '^ok' && python3 -I '$exp_py' --root '$R' validate '$R/bad-rprp.yaml' 2>&1 | grep -q 'review_prompt: only with mode plain-review'"
sed "s|defects: $tmp/defects.md}|defects: $tmp/defects.md, base_sha: $sha}|" "$R/replay.yaml" > "$R/bad-rpbase.yaml"
label='a replay case refuses base_sha'; check bash -c "python3 -I '$exp_py' --root '$R' validate '$R/bad-rpbase.yaml' 2>&1 | grep -q 'case esc1.base_sha: only with mode plain-review'"

# ---- scenario P: plain review end to end ------------------------------------
world p
mkplain "$R/queue/p.yaml" plain-one 2
setplain '["caught","caught"]' '["missed","caught"]'
printf '{"esc1.%s": ["blocking","nonblocking"]}\n' "$ARM_A" > "$CTL/raised.json"
printf '{"ctl1.%s": [["real"],["wrong","plausible"]], "ctl1.%s": [[],["real"]]}\n' "$ARM_A" "$ARM_B" > "$CTL/blocking.json"
runit run > "$R/run.out" 2>&1; rc=$?
label='P: run exits 0'; check test "$rc" -eq 0
label='P: one review per case x arm x rep, one judge per review'; check test "$(count "$CTL/review.log")" -eq 8 -a "$(count "$CTL/judge.log")" -eq 8
label='P: no replay script launched'; check test ! -e "$CTL/replay.log"
label='P: each review launched with its arm flags, the head, and the rendered prompt'; check python3 -I - "$CTL/review.log" "$R/plain-one/keys.json" "$head_sha" "$sha" "$tmp/work" "$project" "$ARM_A" "$ARM_B" <<'PY'
import json, os, sys
log, keys, head, base, work, project, arm_a, arm_b = sys.argv[1:]
keys = json.load(open(keys))
rows = [json.loads(l) for l in open(log)]
want = f"Review the change {base}..{head}. Write outbox/review.md.\n"
for r in rows:
    a = r['argv']
    key = r['branch'][len('sbx-lkml-review-'):]
    assert keys[key]['unit'] == r['unit'], r
    case, arm, _ = r['unit'].split('.')
    assert a[:3] == ['run', '--wait', '--wait-timeout'] and a[3] == '60', a
    assert a[a.index('--checkout') + 1] == head and '--no-services' in a, a
    assert a[-2] == project and r['handoff'] == want, r
    assert os.path.realpath(a[-1]) == os.path.realpath(os.path.join(work, 'review', key, 'handoff.md')), a
    if arm == arm_a:
        assert a[a.index('--harness') + 1] == 'claude' and a[a.index('--model') + 1] == 'claude-model-x', a
        assert a[a.index('--effort') + 1] == 'high' and '--codex-args' not in a, a
    else:
        assert a[a.index('--harness') + 1] == 'codex' and a[a.index('--model') + 1] == 'codex-model-y', a
        assert a[a.index('--codex-args') + 1] == '-c reasoning=high' and '--effort' not in a, a
    if case == 'esc1':
        ev = a[a.index('--attach-dir') + 1]
        assert os.path.realpath(ev) == os.path.realpath(os.path.join(work, 'review', key, 'attach')), ev
        assert r['attach_files'] == ['pr.md'] and r['pr'] == '# Cover\n\nsynthetic cover letter\n', r
    else:
        assert '--attach-dir' not in a and r['attach_files'] is None, a
assert len({r['unit'] for r in rows}) == 8
PY
label='P: claude and codex producer argv is exactly what it was before pi arms'; check python3 -I - "$CTL/review.log" "$R/plain-one/keys.json" "$head_sha" "$tmp/work" "$project" "$ARM_A" <<'PY'
import json, os, sys
log, keys, head, work, project, arm_a = sys.argv[1:]
keys = json.load(open(keys))
for r in (json.loads(l) for l in open(log)):
    key = r['branch'][len('sbx-lkml-review-'):]
    case, arm, _ = r['unit'].split('.')
    d = os.path.join(work, 'review', key)
    flags = (['--harness', 'claude', '--model', 'claude-model-x', '--effort', 'high'] if arm == arm_a else
             ['--harness', 'codex', '--model', 'codex-model-y', '--codex-args', '-c reasoning=high'])
    want = (['run', '--wait', '--wait-timeout', '60'] + flags +
            ['--branch', r['branch'], '--checkout', head, '--no-services'] +
            (['--attach-dir', os.path.join(d, 'attach')] if case == 'esc1' else []) +
            [project, os.path.join(d, 'handoff.md')])
    norm = lambda v: [os.path.realpath(x) if x.startswith('/') else x for x in v]
    assert norm(r['argv']) == norm(want), (r['argv'], want)
PY
label='P: nothing a reviewer or judge sees names an arm'; check python3 -I - "$CTL/review.log" "$CTL/judge.log" "$tmp/work" "$ARM_A" "$ARM_B" <<'PY'
import json, os, sys
rlog, jlog, work, *labels = sys.argv[1:]
for r in [json.loads(l) for l in open(rlog)] + [json.loads(l) for l in open(jlog)]:
    blob = ' '.join([r['branch']] + [x for x in r['argv'] if x.startswith('/')] + [r.get('handoff') or '', r.get('pr') or ''])
    assert not any(l in blob for l in labels), blob
for dirpath, dirs, files in os.walk(work):
    for n in dirs + files:
        assert not any(l in n for l in labels), os.path.join(dirpath, n)
    for f in files:
        text = open(os.path.join(dirpath, f), errors='replace').read()
        assert not any(l in text for l in labels), os.path.join(dirpath, f)
PY
label="P: the judge reads the reviewer's review.md verbatim"; check python3 -I - "$R/plain-one" "$CTL/judge.log" <<'PY'
import json, os, sys
d, jlog = sys.argv[1:]
keys = json.load(open(f'{d}/keys.json'))
rows = [json.loads(l) for l in open(jlog)]
for r in rows:
    key = r['branch'][len('sbx-lkml-judge-'):]
    unit = keys[key]['unit']
    kept = open(f'{d}/replays/{unit}/review.md').read()
    assert open(os.path.join(r['ev'], 'review.md')).read() == kept and kept.startswith('From: not-a-header\n'), r
    assert r['argv'][r['argv'].index('--harness') + 1] == 'claude' and r['argv'][r['argv'].index('--model') + 1] == 'claude-judge-model'
    assert sorted(os.listdir(r['ev'])) == ['defects.md', 'review.md', 'rubric.md'], r
PY
label='P: harvest records exit code, wall time, cost (null for codex) and tokens'; check python3 -I - "$R/plain-one/state/replay" "$ARM_A" "$ARM_B" <<'PY'
import json, os, sys
d, arm_a, arm_b = sys.argv[1:]
for fn in os.listdir(d):
    st = json.load(open(os.path.join(d, fn)))
    r = st['result']
    _, arm, rep = fn[:-5].split('.')
    assert st['status'] == 'done' and r['exit_code'] == 0 and r['watcher_exit'] == 0, st
    s = r['summary']
    assert s['duration_s'] == 100 + int(rep) and s['tokens'] == {'input_tokens': 1000, 'output_tokens': 200}, s
    assert s['cost_usd'] == (2.5 if arm == arm_a else None), s
    assert 'inflight' not in st, st
PY
label='P: fork-sandbox status --json was asked once per review run'; check test "$(count "$CTL/status.log")" -eq 8
label='P: results.md written, settled report-only'; check bash -c "[[ -f '$R/plain-one/results.md' ]] && grep -q '\"verdict\": \"REPORT-ONLY\"' '$R/plain-one/settled.json'"
label='P: review and judge run dirs removed'; check bash -c "[[ -z \$(ls -A '$CTL/reviewruns') && -z \$(ls -A '$CTL/judgeruns') ]]"
label='P: every fetched review and judge branch deleted'; check no_runner_branches
label='P: spec.json carries the default report-only bar'; check python3 -I - "$R/plain-one/spec.json" <<'PY'
import json, sys
spec = json.load(open(sys.argv[1]))
assert spec['bar'] == {'report_only': True, 'reachable_min': 2} and spec['bar_source'] == 'default', spec['bar']
PY
runit report plain-one > "$R/report.out" 2>&1
label='P: report prints the report-only summary, no pass/fail'; check bash -c "grep -q '^VERDICT: REPORT-ONLY\$' '$R/report.out' && grep -q '^- esc1/D1: REACHABLE (\`$ARM_A\` caught 2/2; \`$ARM_B\` caught 1/2)\$' '$R/report.out' && grep -q '^- reachable: 1 of 1 escape defects\$' '$R/report.out' && ! grep -Eq 'PASS|FAIL' '$R/report.out'"
label='P: results.md counts caught/partly/missed and the catches raised blocking'; check grep -qF "| esc1 | D1 | 2 / 0 / 0 of 2, 1 of 2 caught blocking | 1 / 0 / 1 of 2, 1 of 1 caught blocking |" "$R/plain-one/results.md"
label="P: results.md counts each control's other blocking points by call"; check grep -qF "| ctl1 | 1 / 1 / 1 | 1 / 0 / 0 |" "$R/plain-one/results.md"
label='P: results.md totals cost and wall time per arm, a codex cost as unknown'; check bash -c "grep -qF '| $ARM_A | 4 | 0 | 10.00 | 0 | 406 |' '$R/plain-one/results.md' && grep -qF '| $ARM_B | 4 | 0 | unknown | 4 | 406 |' '$R/plain-one/results.md'"
label="P: results.md's arm table shows no endpoint for claude and codex arms"; check bash -c "grep -qF '| $ARM_A | claude | claude-model-x | - | high | - |' '$R/plain-one/results.md' && grep -qF '| $ARM_B | codex | codex-model-y | - | -c reasoning=high | - |' '$R/plain-one/results.md'"
label='P: results.md quotes no review text'; check bash -c "! grep -q 'Review text' '$R/plain-one/results.md'"
label='P: status counts reviews'; check bash -c "python3 -I '$exp_py' --root '$R' status | grep -q 'plain-one: reviews 8 done 0 running 0 failed 0 pending of 8; judges 8 done'"

# ---- scenario Q: per-arm prompts, a codex default model, retries ------------
world q
mkplain "$R/queue/q.yaml" plain-two 2
sed -i -e '/^review_prompt:/d' -e "s|effort: high}|effort: high, review_prompt: $tmp/review-prompt.md}|" \
    -e "s|model: codex-model-y, codex_args: \"-c reasoning=high\"}|review_prompt: $tmp/review-prompt-b.md}|" "$R/queue/q.yaml"
setplain '["partly","partly"]' '["caught","caught"]'
printf '{"esc1.%s.1": {"until_attempt": 1, "mode": "noreview"}, "ctl1.%s.2": {"until_attempt": 99, "mode": "empty"}, "esc1.%s.1": {"until_attempt": 99, "mode": "noreview"}}\n' "$ARM_A" "$ARM_B" "$ARM_B" > "$CTL/review-fail.json"
runit run > "$R/run.out" 2>&1; rc=$?
label='Q: run exits 0'; check test "$rc" -eq 0
label="Q: each arm's reviews carry that arm's own rendered prompt"; check python3 -I - "$CTL/review.log" "$head_sha" "$sha" "$ARM_A" <<'PY'
import json, sys
log, head, base, arm_a = sys.argv[1:]
for r in (json.loads(l) for l in open(log)):
    arm = r['unit'].split('.')[1]
    if arm == arm_a:
        assert r['handoff'] == f"Review the change {base}..{head}. Write outbox/review.md.\n", r
    else:
        assert r['handoff'] == f"Second prompt: read {base}..{head} closely, then write outbox/review.md.\n", r
PY
label='Q: a codex arm without a model is launched with no --model'; check python3 -I - "$CTL/review.log" "$ARM_A" <<'PY'
import json, sys
log, arm_a = sys.argv[1:]
rows = [json.loads(l) for l in open(log)]
for r in rows:
    a = r['argv']
    if r['unit'].split('.')[1] == arm_a:
        assert a[a.index('--model') + 1] == 'claude-model-x', a
    else:
        assert a[a.index('--harness') + 1] == 'codex' and '--model' not in a, a
PY
label='Q: a run without review.md is retried on a fresh branch and then counts'; check python3 -I - "$R/plain-two/state/replay/esc1.$ARM_A.1.json" "$CTL/review.log" "esc1.$ARM_A.1" <<'PY'
import json, sys
st = json.load(open(sys.argv[1]))
rows = [json.loads(l) for l in open(sys.argv[2]) if json.loads(l)['unit'] == sys.argv[3]]
assert [r['attempt'] for r in rows] == [1, 2] and rows[1]['branch'].endswith('-r2'), rows
assert st['status'] == 'done' and st['reasons'] == ['reviewer wrote no review.md'], st
assert [c['notes'] for c in st['cleanup']] == [['run dir removed', 'branch deleted']] * 2, st
PY
label='Q: an empty review.md every time fails the unit after its retries, never judged'; check python3 -I - "$R/plain-two" "ctl1.$ARM_B.2" "$CTL/review.log" "$CTL/judge.log" <<'PY'
import json, sys
d, unit, rlog, jlog = sys.argv[1:]
st = json.load(open(f'{d}/state/replay/{unit}.json'))
assert st['status'] == 'failed' and len(st['reasons']) == 3, st
assert sum(1 for l in open(rlog) if json.loads(l)['unit'] == unit) == 3
keys = json.load(open(f'{d}/keys.json'))
judged = {keys[json.loads(l)['branch'][len('sbx-lkml-judge-'):]]['unit'] for l in open(jlog)}
assert unit not in judged and len(judged) == 6, judged
PY
runit report plain-two > "$R/report.out" 2>&1
label='Q: a defect no arm reaches yet, with a short cell, is INCOMPLETE'; check grep -q "^- esc1/D1: INCOMPLETE (\`$ARM_A\` caught 0/2; \`$ARM_B\` caught 1/2 INCOMPLETE (1/2 scored))\$" "$R/report.out"
label='Q: a short control cell is marked INCOMPLETE'; check grep -q "^- control ctl1: \`$ARM_B\` INCOMPLETE (1/2 scored)\$" "$R/report.out"
label='Q: the count says how many defects are INCOMPLETE'; check grep -q '^- reachable: 0 of 1 escape defects; 1 INCOMPLETE$' "$R/report.out"
label='Q: results.md lists the failed reviews'; check bash -c "grep -q 'ctl1.$ARM_B.2 (review): reviewer wrote no review.md' '$R/plain-two/results.md'"
label='Q: every run dir and branch cleaned up, the failed ones too'; check bash -c "[[ -z \$(ls -A '$CTL/reviewruns') && -z \$(ls -A '$CTL/judgeruns') ]]"
label='Q: no runner branch left'; check no_runner_branches

# ---- scenario U: a review run the launcher gave up on is stopped ----------
# --wait-timeout leaves the run going. The runner stops it rather than let it
# spend beside its retry and later fetch a branch nobody deletes.
world u
mkplain "$R/queue/u.yaml" plain-four 1
setplain '["caught"]' '["caught"]'
printf '{"esc1.%s.1": 1}\n' "$ARM_A" > "$CTL/review-unfinished.json"
runit run > "$R/run.out" 2>&1; rc=$?
label='U: run exits 0 with every review done'; check bash -c "[[ $rc -eq 0 ]] && python3 -I '$exp_py' --root '$R' status | grep -q 'reviews 4 done 0 running 0 failed'"
label='U: the unfinished attempt is stopped, then retried with its reason'; check python3 -I - "$R/plain-four/state/replay/esc1.$ARM_A.1.json" <<'PY'
import json, sys
st = json.load(open(sys.argv[1]))
assert st['reasons'] == ['review run did not finish (launcher exited 124); stopped it'], st
assert st['cleanup'][0]['notes'] == ['run dir removed', 'branch deleted'], st
assert st['cleanup'][1]['notes'] == ['run dir removed', 'branch deleted'], st
PY
label='U: exactly the given-up run was stopped'; check python3 -I - "$CTL/stop.log" "$R/plain-four/keys.json" "esc1.$ARM_A.1" <<'PY'
import json, os, sys
log, keys, unit = sys.argv[1:]
key = [k for k, v in json.load(open(keys)).items() if v['unit'] == unit][0]
assert [os.path.basename(l.strip()) for l in open(log)] == [f'sbx-lkml-review-{key}'], open(log).read()
PY
label='U: no run dir or runner branch left, the stopped one included'; check bash -c "[[ -z \$(ls -A '$CTL/reviewruns') ]]"
label='U: no runner branch left'; check no_runner_branches

# ---- scenario R: stop and restart a plain review mid-run -------------------
world r
mkplain "$R/queue/r.yaml" plain-three 2
sed -i '/^seed:/a replay_retries: 0' "$R/queue/r.yaml"
setplain '["partly","partly"]' '["missed","missed"]'
printf 'replay_concurrency: 2\n' >> "$R/runner.yaml"; sed -i '0,/^replay_concurrency: 4$/{/^replay_concurrency: 4$/d}' "$R/runner.yaml"
printf '1.5\n' > "$CTL/review-detach.json"
python3 -I "$exp_py" --root "$R" run > "$R/run1.out" 2>&1 &
pid=$!
for _ in $(seq 1 300); do [[ $(count "$CTL/review.log") -ge 4 ]] && break; sleep 0.05; done
kill -TERM "$pid"; wait "$pid"; rc=$?
label='R: the stopped runner exits non-zero'; check test "$rc" -ne 0
python3 -I - "$R/plain-three/state/replay" > "$CTL/r-states.txt" <<'PY'
import json, os, sys
d = sys.argv[1]
for fn in sorted(os.listdir(d)):
    st = json.load(open(os.path.join(d, fn)))
    print(fn[:-5], st['status'], 'inflight' if st.get('inflight') else '-')
PY
label='R: some reviews were done, others in flight with their run recorded, none failed'; check bash -c "grep -q ' done -\$' '$CTL/r-states.txt' && grep -q ' pending inflight\$' '$CTL/r-states.txt' && ! grep -q failed '$CTL/r-states.txt'"
inflight_n=$(grep -c ' pending inflight$' "$CTL/r-states.txt")
launched_before=$(count "$CTL/review.log")
sleep 2                                       # the runs in flight finish while the runner is down
runit run > "$R/run2.out" 2>&1; rc=$?
label='R: the restart exits 0 with every review and judge done'; check bash -c "[[ $rc -eq 0 ]] && python3 -I '$exp_py' --root '$R' status | grep -q 'reviews 8 done 0 running 0 failed 0 pending of 8; judges 8 done'"
label='R: no review ran twice'; check python3 -I - "$CTL/review.log" <<'PY'
import collections, json, sys
n = collections.Counter(json.loads(l)['unit'] for l in open(sys.argv[1]))
assert len(n) == 8 and set(n.values()) == {1}, n
PY
label='R: the restart harvested every review in flight'; check test "$(grep -c 'resumed: harvesting the run already in flight' "$R/run2.out")" -eq "$inflight_n" -a "$launched_before" -ge 4
label='R: run dirs and branches cleaned up after the restart'; check bash -c "[[ -z \$(ls -A '$CTL/reviewruns') && -z \$(ls -A '$CTL/judgeruns') ]]"
label='R: no runner branch left'; check no_runner_branches
label='R: partly on every rep is not reachable'; check bash -c "python3 -I '$exp_py' --root '$R' report plain-three | grep -q '^- esc1/D1: not reachable' && python3 -I '$exp_py' --root '$R' report plain-three | grep -q '^- reachable: 0 of 1 escape defects\$'"

# ---- scenario T: restart while a run is in its tail -------------------------
# fork-sandbox writes exit-code when the agent exits, then fetches the branch
# back and writes summary.json. A restart landing in that window must wait
# for the run to end: harvest it with its cost, and only then clean up.
world t
mkplain "$R/queue/t.yaml" plain-tail 1
setplain '["caught"]' '["caught"]'
printf '0.3\n' > "$CTL/review-detach.json"
printf '2\n' > "$CTL/run-tail.json"
python3 -I "$exp_py" --root "$R" run > "$R/run1.out" 2>&1 &
pid=$!
in_tail() {
    local d
    for d in "$CTL"/reviewruns/*/; do
        [[ -f "$d/exit-code" && ! -f "$d/summary.json" ]] && return 0
    done
    return 1
}
for _ in $(seq 1 300); do in_tail && break; sleep 0.02; done
label='T: a review run is in its tail when the runner stops'; check in_tail
kill -TERM "$pid"; wait "$pid"
runit run > "$R/run2.out" 2>&1; rc=$?
label='T: the restart exits 0 with every review done'; check bash -c "[[ $rc -eq 0 ]] && python3 -I '$exp_py' --root '$R' status | grep -q 'reviews 4 done 0 running 0 failed'"
label='T: the restart harvested a run in its tail'; check grep -q 'resumed: harvesting the run already in flight' "$R/run2.out"
label='T: every claude review has its cost, none unavailable'; check python3 -I - "$R/plain-tail/state/replay" "$ARM_A" <<'PY'
import json, os, sys
d, arm = sys.argv[1:]
for fn in os.listdir(d):
    r = json.load(open(os.path.join(d, fn)))['result']
    assert 'status' not in r, (fn, r)
    assert r['summary']['duration_s'] is not None, (fn, r)
    if f'.{arm}.' in fn:
        assert r['summary']['cost_usd'] == 2.5, (fn, r)
PY
label='T: run dirs cleaned up after the restart'; check bash -c "[[ -z \$(ls -A '$CTL/reviewruns') && -z \$(ls -A '$CTL/judgeruns') ]]"
label='T: no runner branch left'; check no_runner_branches

# ---- scenario V: sealed pi arms beside a claude arm, the gate paused -------
# A pi arm spends no paid account: with the quota gate failing, its reviews
# still launch while the claude arm's reviews and every judge wait.
world v
mkpi "$R/queue/v.yaml" plain-pi 2
sed -i 's/model: open-weights-a, /model: open-weights-a, max_concurrency: 1, /' "$R/queue/v.yaml"
printf '0.4\n' > "$CTL/review-hold.json"
touch "$CTL/pause"
python3 -I "$exp_py" --root "$R" run > "$R/run.out" 2>&1 &
pid=$!
pi_ended() { [[ -f "$CTL/review-end.log" ]] && grep -cE "\"unit\": \"[a-z0-9]+\.($ARM_P|$ARM_Q)\." "$CTL/review-end.log" || echo 0; }
for _ in $(seq 1 400); do [[ $(pi_ended) -ge 8 ]] && break; sleep 0.05; done
sleep 0.6
runit status > "$R/status-paused.out"
cp "$CTL/review.log" "$CTL/review-paused.log"
label='V: with the gate failing, every pi review launched and no claude review'; check python3 -I - "$CTL/review-paused.log" "$ARM_P" "$ARM_Q" <<'PY'
import collections, json, sys
log, *pi = sys.argv[1:]
n = collections.Counter(json.loads(l)['unit'].split('.')[1] for l in open(log))
assert set(n) == set(pi) and all(v == 4 for v in n.values()), n
PY
label='V: no judge launched while the gate fails'; check test ! -e "$CTL/judge.log"
label="V: status counts only the claude reviews and the judges as waiting on quota"; check bash -c "grep -q 'paused on the quota gate' '$R/status-paused.out' && grep -q 'plain-pi: reviews 8 done 0 running 0 failed 4 pending of 12; judges 0 done 0 running 0 failed 8 pending; waiting on quota 12' '$R/status-paused.out'"
rm -f "$CTL/pause"
wait "$pid"; rc=$?
label='V: the runner finishes once the gate opens'; check bash -c "[[ $rc -eq 0 ]] && python3 -I '$exp_py' --root '$R' status | grep -q 'plain-pi: reviews 12 done 0 running 0 failed 0 pending of 12; judges 12 done'"
label='V: one pause line and one resume line'; check test "$(grep -c 'quota gate: paused' "$R/run.out")" -eq 1 -a "$(grep -c 'quota gate: resumed' "$R/run.out")" -eq 1
# max_overlap <arm>...: the most of those arms' review runs going at once,
# from the stub's start and end times.
max_overlap() {
    python3 -I - "$CTL/review.log" "$CTL/review-end.log" "$@" <<'PY'
import json, sys
slog, elog, *arms = sys.argv[1:]
end = {json.loads(l)['branch']: json.loads(l)['t'] for l in open(elog)}
ev = []
for r in (json.loads(l) for l in open(slog)):
    if r['unit'].split('.')[1] in arms:
        ev += [(r['t'], 1), (end[r['branch']], -1)]
n = best = 0
for _, d in sorted(ev, key=lambda e: (e[0], e[1])):
    n += d
    best = max(best, n)
print(best)
PY
}
label='V: the capped pi arm never had more than one review running'; check test "$(max_overlap "$ARM_P")" -eq 1
label='V: the other pi arm ran several at once'; check test "$(max_overlap "$ARM_Q")" -ge 2
label='V: the capped arm ran beside the others'; check test "$(max_overlap "$ARM_P" "$ARM_Q")" -ge 3
label='V: no launch was refused for its endpoint flag'; check test ! -e "$CTL/endpoint-refused.log"
label='V: each pi review ran sealed against its own endpoint, the claude ones unchanged'; check python3 -I - "$CTL/review.log" "$head_sha" "$tmp/work" "$project" "$ARM_P" "$EP_P" "$ARM_Q" "$EP_Q" <<'PY'
import json, os, sys
log, head, work, project, arm_p, ep_p, arm_q, ep_q = sys.argv[1:]
flags = {arm_p: ['--harness', 'pi', '--network', 'sealed', '--model', 'open-weights-a', '--model-endpoint', ep_p],
         arm_q: ['--harness', 'pi', '--network', 'sealed', '--model', 'open-weights-b', '--model-endpoint', ep_q,
                '--pi-args', '--thinking high']}
rows = [json.loads(l) for l in open(log)]
assert len(rows) == 12 and len({r['unit'] for r in rows}) == 12, len(rows)
for r in rows:
    key = r['branch'][len('sbx-lkml-review-'):]
    case, arm, _ = r['unit'].split('.')
    d = os.path.join(work, 'review', key)
    f = flags.get(arm, ['--harness', 'claude', '--model', 'claude-model-x', '--effort', 'high'])
    want = (['run', '--wait', '--wait-timeout', '60'] + f +
            ['--branch', r['branch'], '--checkout', head, '--no-services'] +
            (['--attach-dir', os.path.join(d, 'attach')] if case == 'esc1' else []) +
            [project, os.path.join(d, 'handoff.md')])
    norm = lambda v: [os.path.realpath(x) if x.startswith('/') else x for x in v]
    assert norm(r['argv']) == norm(want), (r['argv'], want)
PY
label='V: nothing a reviewer or judge sees names an arm, an endpoint host or a pi model'; check python3 -I - "$CTL/review.log" "$CTL/judge.log" "$tmp/work" "$ARM_P" "$ARM_Q" "$ARM_A" model-a.example model-b.example open-weights-a open-weights-b <<'PY'
import json, os, sys
rlog, jlog, work, *secrets = sys.argv[1:]
for r in [json.loads(l) for l in open(rlog)] + [json.loads(l) for l in open(jlog)]:
    blob = ' '.join([r['branch']] + [x for x in r['argv'] if x.startswith('/')] + [r.get('handoff') or '', r.get('pr') or ''])
    assert not any(s in blob for s in secrets), blob
for r in (json.loads(l) for l in open(jlog)):
    assert not any(s in ' '.join(r['argv']) for s in secrets), r['argv']
for dirpath, dirs, files in os.walk(work):
    for n in dirs + files:
        assert not any(s in n for s in secrets), os.path.join(dirpath, n)
    for f in files:
        text = open(os.path.join(dirpath, f), errors='replace').read()
        assert not any(s in text for s in secrets), os.path.join(dirpath, f)
PY
label="V: a pi review's cost is recorded as fork-sandbox reported it, zero"; check python3 -I - "$R/plain-pi/state/replay" "$ARM_P" "$ARM_Q" <<'PY'
import json, os, sys
d, *pi = sys.argv[1:]
for fn in os.listdir(d):
    s = json.load(open(os.path.join(d, fn)))['result']['summary']
    assert s['cost_usd'] == (0 if fn.split('.')[1] in pi else 2.5), (fn, s)
PY
runit report plain-pi > "$R/report.out" 2>&1
label="V: report names each arm's harness and model, and a pi arm's endpoint as host:port"; check bash -c "grep -qx 'arm $ARM_P: harness pi, model open-weights-a, endpoint model-a.example:8001' '$R/report.out' && grep -qx 'arm $ARM_Q: harness pi, model open-weights-b, endpoint model-b.example:8443' '$R/report.out' && grep -qx 'arm $ARM_A: harness claude, model claude-model-x' '$R/report.out'"
label="V: results.md's arm table shows each pi arm's endpoint and cap"; check bash -c "grep -qF '| $ARM_P | pi | open-weights-a | model-a.example:8001 | - | 1 |' '$R/plain-pi/results.md' && grep -qF '| $ARM_Q | pi | open-weights-b | model-b.example:8443 | --thinking high | - |' '$R/plain-pi/results.md' && grep -qF '| $ARM_A | claude | claude-model-x | - | high | - |' '$R/plain-pi/results.md'"
label="V: results.md totals a pi arm's reported zero cost as 0.00, not unknown"; check bash -c "grep -qF '| $ARM_P | 4 | 0 | 0.00 | 0 |' '$R/plain-pi/results.md' && grep -qF '| $ARM_A | 4 | 0 | 10.00 | 0 |' '$R/plain-pi/results.md'"
label='V: neither results.md nor report carries an endpoint path or scheme'; check bash -c "! grep -q -e '/v1' -e 'http' '$R/plain-pi/results.md' '$R/report.out'"
label='V: run dirs cleaned up'; check bash -c "[[ -z \$(ls -A '$CTL/reviewruns') && -z \$(ls -A '$CTL/judgeruns') ]]"
label='V: no runner branch left'; check no_runner_branches

# ---- scenario W: a capped arm's run in flight across a restart ---------------
# The restart harvests the capped arm's run still going, and counts it: no
# fresh review of that arm launches beside it.
world w
mkpi "$R/queue/w.yaml" plain-pi-restart 2
# The capped arm alone, so no other arm's units take the global slots first.
sed -i -e 's/model: open-weights-a, /model: open-weights-a, max_concurrency: 1, /' \
    -e "/^  $ARM_Q:/d" -e "/^  $ARM_A:/d" "$R/queue/w.yaml"
printf '1.5\n' > "$CTL/review-detach.json"
python3 -I "$exp_py" --root "$R" run > "$R/run1.out" 2>&1 &
pid=$!
for _ in $(seq 1 300); do grep -q "\.$ARM_P\." "$CTL/review.log" 2>/dev/null && break; sleep 0.05; done
sleep 0.3
kill -TERM "$pid"; wait "$pid"
label="W: the capped arm's run was left in flight by the stop"; check python3 -I - "$R/plain-pi-restart/state/replay" "$ARM_P" <<'PY'
import json, os, sys
d, arm = sys.argv[1:]
assert any(json.load(open(os.path.join(d, fn))).get('inflight') for fn in os.listdir(d) if f'.{arm}.' in fn)
PY
# Rank the run in flight last, so the restart meets the arm's fresh units
# first: the cap must count a run in flight before its resume is reached.
python3 -I - "$R/plain-pi-restart" "$ARM_P" <<'PY'
import json, os, sys
d, arm = sys.argv[1:]
keys = json.load(open(f'{d}/keys.json'))
top = max(v['rank'] for v in keys.values())
for k, v in keys.items():
    sp = f"{d}/state/replay/{v['unit']}.json"
    st = json.load(open(sp)) if os.path.exists(sp) else {}
    if st.get('inflight') and f'.{arm}.' in v['unit']:
        top += 1
        v['rank'] = top
assert top > max(range(len(keys))), keys
json.dump(keys, open(f'{d}/keys.json', 'w'))
PY
runit run > "$R/run2.out" 2>&1; rc=$?
label='W: the restart exits 0 with every review done'; check bash -c "[[ $rc -eq 0 ]] && python3 -I '$exp_py' --root '$R' status | grep -q 'reviews 4 done 0 running 0 failed'"
label="W: the restart resumed the capped arm's run"; check grep -q "review plain-pi-restart/[a-z0-9]*\.$ARM_P\.[0-9] resumed" "$R/run2.out"
label='W: the capped arm never had more than one review running, across the restart'; check test "$(max_overlap "$ARM_P")" -eq 1

# ---- scenario J: a root outside the scratch root ------------------------
# fork-sandbox run (and fs-stub) takes judge evidence and handoffs only from
# under the scratch root; the runner stages them under the work root, so the
# experiment root itself may live anywhere.
outside=$(mktemp -d /tmp/lkml-experiment-root.XXXXXX)
world j
R=$outside/root; mkdir -p "$R/queue"; cp "$tmp/root-j/runner.yaml" "$R/"; export R
mkspec "$R/queue/j.yaml" exp-nine host 1
setoutcomes '["missed"]' '["caught"]'
runit run > "$R/run.out" 2>&1; rc=$?
label='J: a root outside the scratch root runs'; check test "$rc" -eq 0
label='J: no judge launch was refused'; check test ! -e "$CTL/judge-refused.log"
label='J: every judge produced a score'; check bash -c "python3 -I '$exp_py' --root '$R' status | grep -q 'judges 4 done 0 running 0 failed'"
LKML_EXPERIMENT_WORK_ROOT=$outside/work runit validate "$tmp/root-val/good.yaml" > "$R/val.out" 2>&1; rc=$?
label='J: validate refuses a work root outside the scratch root'; check bash -c "[[ $rc -ne 0 ]] && grep -q 'not under' '$R/val.out'"
LKML_EXPERIMENT_WORK_ROOT=$outside/work runit run > "$R/run-w.out" 2>&1; rc=$?
label='J: run refuses a work root outside the scratch root'; check bash -c "[[ $rc -ne 0 ]] && grep -q 'not under' '$R/run-w.out'"
rm -rf -- "$outside"

printf '%s passed, %s failed\n' "$pass" "$fail"
((fail==0))
