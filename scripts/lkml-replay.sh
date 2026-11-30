#!/usr/bin/env bash
# Replay one fleet seat through fork-sandbox's local postmaster.
#
# With --session-transcript/--session-id/--session-cut (claude seats only)
# the wake resumes the live seat's conversation as it stood at the cut,
# seeded where the postmaster's own resume path finds it. A wake that does
# not resume that id exits 3 after recording; see docs/replay.md.
# Adding --session-previous-target SHA records that session as the seat's
# review of SHA, so a postmaster that starts follow seats fresh on a new
# review target must NOT resume it and must stage it at
# /thread/previous-transcript.jsonl; a wake that resumes exits 3, one that
# stages nothing exits 7. It is refused with --review-target-mode sets: the
# live postmaster never starts a sets seat fresh.
#
# --review-target-mode follow|sets states the live seat's `review-target`
# (default follow). `sets` is the author seat: the staged postmaster hands
# it the thread's seeded upstream head as `--extra-ref upstream=<sha>` on
# its k8s launch, and a local `sets` seat gets no such ref, so `sets`
# requires --k8s. A `sets` wake launched without the seeded upstream head
# (or with another sha) exits 8 after recording; do not score it.
set -euo pipefail

usage() { echo 'Usage: lkml-replay.sh --export JSON --cut SEQ --seat NAME --personas-ref SHA --project DIR --model M --thinking T [--personas-overlay DIR] [--no-review-target] [--review-target-mode follow|sets] [--attachments-dir DIR] [--allow-missing-attachments] [--fork-sandbox DIR] [--fork-sandbox-ref SHA] [--work-dir DIR] [--timeout SECONDS] [--claude-credentials FILE] [--session-transcript FILE --session-id ID --session-cut ISO-8601-UTC --live-cli-version V [--session-previous-target SHA]] [--live-cli-version V] [--k8s --k8s-env FILE --seat-image REF [--allow-unmapped-k8s-model]] [--prepare-only]'; }
die() { echo "Error: $*" >&2; exit 2; }
repo=$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/.." && pwd)
export_file='' cut='' seat='' ref='' project='' model='' thinking='' attachments_dir='' personas_overlay='' fork_sandbox='' work='' timeout=3600 allow_missing=0 no_review_target=0
fork_sandbox_ref='' session_transcript='' session_id='' session_cut='' live_cli_version='' claude_credentials=''
fresh_from='' review_target_mode=follow
k8s=0 k8s_env='' seat_image='' prepare_only=0 window_override=0
while (($#)); do
    case "$1" in
        --export|--cut|--seat|--personas-ref|--project|--model|--thinking|--attachments-dir|--personas-overlay|--fork-sandbox|--fork-sandbox-ref|--work-dir|--timeout|--session-transcript|--session-id|--session-cut|--session-previous-target|--live-cli-version|--claude-credentials|--k8s-env|--seat-image|--review-target-mode)
            (($# >= 2)) || die "$1 requires a value"
            case "$1" in
                --export) export_file=$2;; --cut) cut=$2;; --seat) seat=$2;; --personas-ref) ref=$2;; --project) project=$2;;
                --model) model=$2;; --thinking) thinking=$2;; --attachments-dir) attachments_dir=$2;;
                --personas-overlay) personas_overlay=$2;;
                --fork-sandbox) fork_sandbox=$2;; --fork-sandbox-ref) fork_sandbox_ref=$2;;
                --work-dir) work=$2;; --timeout) timeout=$2;;
                --session-transcript) session_transcript=$2;; --session-id) session_id=$2;;
                --session-cut) session_cut=$2;; --live-cli-version) live_cli_version=$2;;
                --session-previous-target) fresh_from=$2;;
                --claude-credentials) claude_credentials=$2;;
                --k8s-env) k8s_env=$2;; --seat-image) seat_image=$2;;
                --review-target-mode) review_target_mode=$2;;
            esac
            shift 2;;
        --allow-missing-attachments) allow_missing=1; shift;;
        --no-review-target) no_review_target=1; shift;;
        --k8s) k8s=1; shift;;
        --allow-unmapped-k8s-model) window_override=1; shift;;
        --prepare-only) prepare_only=1; shift;;
        -h|--help) usage; exit 0;;
        *) die "unknown option '$1'";;
    esac
done
[[ -f "$export_file" && -n "$cut" && -n "$seat" && -n "$ref" && -d "$project" ]] || { usage >&2; exit 2; }
[[ -n "$model" ]] || die '--model is required'
[[ -n "$thinking" ]] || die '--thinking is required'
[[ "$cut" =~ ^[1-9][0-9]*$ && "$timeout" =~ ^[1-9][0-9]*$ && "$seat" =~ ^[a-z][a-z0-9-]*$ ]] || die 'invalid cut, timeout or seat'
[[ -z "$fork_sandbox_ref" || "$fork_sandbox_ref" =~ ^[0-9a-f]{40}$ ]] || die '--fork-sandbox-ref must be a full 40-hex commit'
[[ "$review_target_mode" == follow || "$review_target_mode" == sets ]] || die "--review-target-mode takes follow or sets, not '$review_target_mode'"
# The staged postmaster passes the upstream head only on a k8s launch; a
# local `sets` seat on a thread with an upstream-head file gets nothing (its
# upstream-head-local-seat event), and no prior-head refs either. So a host
# replay of a `sets` seat would run a different wake from the live one.
if [[ "$review_target_mode" == sets ]] && ((!k8s)); then
    die '--review-target-mode sets requires --k8s: the postmaster hands a local sets seat no upstream ref, so a host replay cannot reproduce the live wake'
fi
if ((k8s)); then
    [[ -f "$k8s_env" && -n "$seat_image" ]] || die '--k8s requires --k8s-env FILE and --seat-image REF'
    [[ "$seat_image" =~ ^[A-Za-z0-9][A-Za-z0-9._:/@+-]*$ ]] || die 'invalid --seat-image reference'
    if [[ "$seat_image" == *@sha256:* ]]; then
        [[ "$seat_image" =~ @sha256:[0-9a-fA-F]{64}$ ]] || die 'invalid --seat-image digest'
    else
        [[ "$seat_image" =~ :sha-[0-9a-fA-F]+$ ]] || die '--seat-image must have a sha-<hex> tag or sha256 digest'
    fi
    # Must match the aliases fork-sandbox's k8s entrypoint gives the long
    # context window; any other model string runs at the short one.
    if [[ ! "$model" =~ ^(opus|sonnet|fable)$ ]]; then
        ((window_override)) || die "--k8s runs '$model' at a shorter context window than the live seat's bare alias; pass opus, sonnet or fable, or --allow-unmapped-k8s-model if that window is intended"
        echo "Warning: '$model' runs at a shorter context window than a live seat on the bare alias; do not score this replay against the live wake" >&2
    else
        window_override=0
    fi
    k8s_env=$(readlink -f "$k8s_env")
elif [[ -n "$k8s_env$seat_image" ]] || ((window_override)); then
    die '--k8s-env, --seat-image and --allow-unmapped-k8s-model require --k8s'
fi
export_file=$(readlink -f "$export_file")
project=$(readlink -f "$project")
resume=0
if [[ -n "$session_transcript" || -n "$session_id" || -n "$session_cut" ]]; then
    [[ -n "$session_transcript" && -n "$session_id" && -n "$session_cut" ]] \
        || die '--session-transcript, --session-id and --session-cut go together'
    [[ -n "$live_cli_version" ]] || die 'a resumed replay requires --live-cli-version (the live wake init line)'
    [[ -f "$session_transcript" ]] || die "session transcript missing: $session_transcript"
    # The shape the postmaster accepts for a session it resumes.
    [[ "$session_id" =~ ^[0-9a-f][0-9a-f-]{7,63}$ ]] || die 'invalid session id'
    [[ "$session_cut" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]+)?(Z|\+00:00)$ ]] \
        || die '--session-cut must be an ISO-8601 UTC time'
    session_transcript=$(readlink -f "$session_transcript")
    resume=1
fi
if [[ -n "$fresh_from" ]]; then
    ((resume)) || die '--session-previous-target requires --session-transcript, --session-id and --session-cut'
    [[ "$fresh_from" =~ ^[0-9a-f]{40}$ ]] || die '--session-previous-target must be a full 40-hex commit'
    # pm_seat_fresh_from returns early for any seat that is not `follow`:
    # the live postmaster always resumes a `sets` seat's session.
    [[ "$review_target_mode" == follow ]] \
        || die '--session-previous-target is refused with --review-target-mode sets: the live postmaster never starts a sets seat fresh, it always resumes its session'
fi
[[ -z "$attachments_dir" ]] || attachments_dir=$(readlink -f "$attachments_dir")
if [[ -n "$claude_credentials" ]]; then
    [[ -f "$claude_credentials" ]] || die "claude credentials missing: $claude_credentials"
    claude_credentials=$(readlink -f "$claude_credentials")
fi
if [[ -n "$personas_overlay" ]]; then
    [[ -d "$personas_overlay" ]] || die 'personas overlay directory missing'
    personas_overlay=$(readlink -f "$personas_overlay")
fi
ref=$(git -C "$repo" rev-parse --verify "$ref^{commit}") || die 'unknown personas ref'
if [[ -n "$fork_sandbox" ]]; then
    fork_sandbox=$(readlink -f "$fork_sandbox")
else
    fork_sandbox=$(dirname "$(dirname "$(readlink -f "$(command -v fork-sandbox)")")")
fi
[[ -x "$fork_sandbox/scripts/fork-sandbox-postmaster.sh" ]] || die 'fork-sandbox checkout missing'
fork_ref=$(git -C "$fork_sandbox" rev-parse HEAD 2>/dev/null || true)
if [[ -n "$fork_ref" && -n "$fork_sandbox_ref" && "$fork_ref" != "$fork_sandbox_ref" ]]; then
    die "--fork-sandbox-ref $fork_sandbox_ref does not match the checkout's HEAD $fork_ref"
fi
fork_ref=${fork_ref:-${fork_sandbox_ref:-${FORK_SANDBOX_COMMIT:-unknown}}}
if [[ -z "$work" ]]; then work=$(mktemp -d /var/tmp/claude-scratch/lkml-replay.XXXXXX); else mkdir -p -- "$work"; work=$(readlink -f "$work"); fi
[[ "$work" == /var/tmp/claude-scratch/* && "$work" != /var/tmp/claude-scratch/forks/* ]] || die 'work dir must be under /var/tmp/claude-scratch, outside forks'
[[ -z "$(ls -A "$work")" ]] || die 'work dir must be empty'
mkdir -p "$work/text" "$work/config" "$work/mail" "$work/hooks" "$work/runs" "$work/personas"
# fork-sandbox reads the credential pin from claude.env in its config dir.
[[ -z "$claude_credentials" ]] || printf 'CLAUDE_CREDENTIALS=%s\n' "$claude_credentials" > "$work/config/claude.env"
if ((k8s)); then
    python3 - "$k8s_env" "$work/config/k8s.env" "$seat_image" <<'PY'
import pathlib,sys
source,dest,image=pathlib.Path(sys.argv[1]),pathlib.Path(sys.argv[2]),sys.argv[3]
lines=source.read_text().splitlines()
lines=[line for line in lines if not line.startswith(('K8S_IMAGE=','K8S_PROJECT_IMAGES='))]
dest.write_text('\n'.join([*lines,'K8S_IMAGE='+image,'K8S_PROJECT_IMAGES='])+'\n')
PY
fi
git -C "$repo" archive "$ref" fleet/personas fleet/prompts | tar -x -C "$work/text" || die 'could not extract persona text'
overlay_files=()
if [[ -n "$personas_overlay" ]]; then
    for persona_file in "$personas_overlay"/*.md; do
        [[ -f "$persona_file" ]] || continue
        cp -- "$persona_file" "$work/text/fleet/personas/$(basename "$persona_file")"
        overlay_files+=("$(basename "$persona_file")")
    done
fi
[[ -f "$work/text/fleet/personas/$seat.md" ]] || die "unknown seat '$seat' at ref"
cp -- "$work/text/fleet/personas/$seat.md" "$work/personas/$seat.md"
export FORK_SANDBOX_MAIL_ROOT="$work/mail" FORK_SANDBOX_CONFIG_DIR="$work/config"
export FORK_SANDBOX_PERSONAS_DIR="$work/personas" FORK_SANDBOX_PROMPTS_DIR="$work/text/fleet/prompts"
export FORK_SANDBOX_FLEET_FILE="$work/config/fleet.yaml" FORK_SANDBOX_HOOKS_DIR="$work/hooks"
export FORK_SANDBOX_POSTMASTER_DEBOUNCE=0 FORK_SANDBOX_POSTMASTER_LAUNCHER="${FORK_SANDBOX_POSTMASTER_LAUNCHER:-$fork_sandbox/scripts/fork-sandbox.sh}"
if ((k8s)); then export FORK_SANDBOX_POSTMASTER_K8S_WAKE_ROOT="$work/runs"; fi
[[ "$FORK_SANDBOX_POSTMASTER_LAUNCHER" == "$fork_sandbox/scripts/fork-sandbox.sh" ]] || echo "Warning: nonstandard postmaster launcher: $FORK_SANDBOX_POSTMASTER_LAUNCHER" >&2
unset FORK_SANDBOX_MAIL_API_URL FORK_SANDBOX_MAIL_API_TOKEN_FILE FORK_SANDBOX_MAIL_API_RETRY_SECONDS
python3 - "$export_file" "$cut" "$seat" "$work" "$attachments_dir" "$allow_missing" "$no_review_target" "$k8s" <<'PY' || die 'could not seed export'
import json, pathlib, re, shutil, sys, uuid
source,cut,seat,work,attach_dir,allow,no_target,k8s=sys.argv[1:]
cut=int(cut); root=pathlib.Path(work); data=json.load(open(source)); messages=data['messages']
if len(messages)<cut or [m['seq'] for m in messages[:cut]]!=list(range(1,cut+1)):
    sys.exit('Error: cut beyond export or non-contiguous sequence')
source_tid=data['thread']; tid=source_tid
if not re.fullmatch(r'[0-9a-f-]{36}',tid): sys.exit('Error: invalid thread id')
if k8s=='1':
    while tid[:8]==source_tid[:8]: tid=str(uuid.uuid4())
trigger=messages[cut-1]
addresses=trigger['to']+trigger['cc']
if '@'+seat not in addresses:
    sys.exit('Error: cut not addressed directly to seat')
other={a[1:] for a in addresses if a.startswith('@') and a!='@'+seat and a not in ('@operator','@all')}
thread=root/'mail'/'threads'/tid; thread.mkdir(parents=True)
missing=[]
for m in messages[:cut]:
    mid=m['id']
    if not re.fullmatch(r'[0-9a-f-]{36}',mid): sys.exit('Error: invalid message id')
    headers=m['headers']
    if not isinstance(headers,list) or any(len(h)!=2 or '\n' in h[0]+h[1] or '\r' in h[0]+h[1] for h in headers):
        sys.exit('Error: invalid headers')
    if dict(headers).get('Message-ID')!=mid or dict(headers).get('Thread-ID')!=source_tid:
        sys.exit('Error: inconsistent message headers')
    if k8s=='1': headers=[(k,tid if k=='Thread-ID' else v) for k,v in headers]
    (thread/f'{m["seq"]:03d}-{mid}.msg').write_bytes((''.join(f'{k}: {v}\n' for k,v in headers)+'\n'+m['body']).encode())
    if m['seq']<cut:
        (root/'mail'/'.postmaster'/'routed').mkdir(parents=True,exist_ok=True)
        (root/'mail'/'.postmaster'/'routed'/mid).touch()
    for a in m['attachments']:
        name=a['name']
        if not re.fullmatch(r'[A-Za-z0-9_.-]+',name) or name in ('.','..'): sys.exit('Error: invalid attachment name')
        src=pathlib.Path(attach_dir)/name if attach_dir else None
        if src is None or not src.is_file(): missing.append(name); continue
        if src.stat().st_size!=a['bytes']: sys.exit('Error: attachment size mismatch: '+name)
        (thread/'attachments').mkdir(exist_ok=True)
        shutil.copyfile(src,thread/'attachments'/name)
if missing and allow!='1':
    print('Error: missing attachments: '+', '.join(sorted(set(missing))),file=sys.stderr); sys.exit(2)
if missing: print('Warning: missing attachments: '+', '.join(sorted(set(missing))),file=sys.stderr)
for name in {seat}|other:
    seen=root/'mail'/'agents'/name/'seen'; seen.parent.mkdir(parents=True,exist_ok=True)
    seen.write_text(''.join(m['id']+'\n' for m in messages[:cut-1]))
# Only X-Review-Target-Set moves the target; a seat's reply carries X-Review-Target as attribution.
target_message=next((m for m in reversed(messages[:cut]) if dict(m['headers']).get('X-Review-Target-Set')),None)
rt=dict(target_message['headers'])['X-Review-Target-Set'] if target_message else ''
version=dict(target_message['headers']).get('X-Version','1') if target_message else ''
if not rt and no_target!='1':
    print('Error: no review target through cut; use --no-review-target to review project HEAD',file=sys.stderr)
    sys.exit(2)
if rt:
    parts=rt.split()
    if len(parts)!=2: sys.exit('Error: invalid review target')
    branch,sha=parts
    if not re.fullmatch(r'[0-9a-f]{40}',sha): sys.exit('Error: invalid review target')
    dest=root/'mail'/'.postmaster'/'review-target'/f'{tid}.env'; dest.parent.mkdir(parents=True,exist_ok=True)
    dest.write_text(f'BRANCH={branch}\nSHA={sha}\nVERSION={version}\nSET_BY={target_message["from"]}\nSET_AT={target_message["date"]}\n')
else:
    print('Warning: no review target; reviewing --project HEAD',file=sys.stderr)
meta={'thread':tid,'source_thread':source_tid,'cut':cut,'cut_message_id':trigger['id'],'review_target':rt or None,
      'review_target_seq':target_message['seq'] if target_message else None,
      'missing_attachments':sorted(set(missing)),'other_seats':sorted(other)}
(root/'seed.json').write_text(json.dumps(meta))
print(f'Replay thread: {tid} (source {source_tid})',file=sys.stderr)
PY
replay_tid=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["thread"])' "$work/seed.json")
python3 - "$work" "$seat" "$model" "$thinking" "$k8s" "$review_target_mode" <<'PY'
import json, pathlib, sys
root=pathlib.Path(sys.argv[1]); seat,model,thinking,k8s,mode=sys.argv[2:]
meta=json.loads((root/'seed.json').read_text())
agents={seat:{'backend':'k8s' if k8s=='1' else 'local','model':model,'thinking':thinking,'review-target':mode}}
with (root/'config'/'fleet.yaml').open('w') as f:
    f.write('agents:\n')
    for name,fields in agents.items():
        f.write(f'  {name}:\n')
        for k,v in fields.items(): f.write(f'    {k}: {v}\n')
    # A list alias resolves each co-recipient to the one configured seat.
    # Deduplication admits that seat once, even for operator/external mail.
    if meta['other_seats']:
        f.write('lists:\n')
        for name in meta['other_seats']:
            f.write(f'  {name}:\n    members: [{seat}]\n')
PY
if ((resume)); then
    # Only claude's transcript format is understood; another harness would
    # resume something this does not know how to cut.
    persona_harness=$(awk 'NR==1 && $0!="---" {exit} NR>1 && $0=="---" {exit} NR>1 && /^harness:/ {sub(/^harness:[[:space:]]*/,""); print; exit}' "$work/personas/$seat.md")
    [[ -z "$persona_harness" || "$persona_harness" == claude ]] \
        || die "session resume is claude-only; seat '$seat' runs harness '$persona_harness'"
    # The postmaster resumes the id in sessions/<thread>/<seat> from the store
    # in state/<thread>/<seat>/, which the wake binds at ~/.claude/projects.
    # The local wake runs claude in its persistent clone, bound at its own
    # path, so the transcript goes under that directory's project key.
    python3 - "$work" "$seat" "$session_transcript" "$session_id" "$session_cut" "$k8s" "$fresh_from" <<'PY' || die 'could not seed session'
import datetime, hashlib, json, pathlib, re, shutil, sys
root, seat, source, sid, cut_text, k8s, fresh_from = sys.argv[1:]
root = pathlib.Path(root); source = pathlib.Path(source)

def when(text):
    t = datetime.datetime.fromisoformat(text.replace('Z', '+00:00'))
    if t.tzinfo is None:
        raise ValueError('timestamp without a zone: ' + text)
    return t

cut = when(cut_text)

def cut_lines(path):
    """Lines strictly before the cut, as raw bytes, and how many were dropped."""
    lines = path.read_bytes().splitlines(keepends=True)
    kept = None
    for n, line in enumerate(lines, 1):
        if not line.strip():
            stamp = None
        else:
            try:
                entry = json.loads(line)
            except ValueError:
                sys.exit(f'Error: {path}: line {n} is not JSON')
            stamp = entry.get('timestamp') if isinstance(entry, dict) else None
            if stamp is not None:
                try:
                    stamp = when(stamp)
                except (TypeError, ValueError):
                    sys.exit(f'Error: {path}: line {n} has an unreadable timestamp')
        # Entries after the cut may be slightly out of order among
        # themselves (claude stamps them as they are built); only one from
        # before the cut appearing after it makes the cut unsafe.
        if kept is None:
            if stamp is not None and stamp >= cut:
                kept = n - 1
        elif stamp is not None and stamp < cut:
            sys.exit(f'Error: {path}: line {n} is stamped before the cut but follows an entry after it; the cut cannot be trusted')
    if kept is None:
        kept = len(lines)
    return b''.join(lines[:kept]), kept, len(lines) - kept

seed = json.loads((root / 'seed.json').read_text()); tid = seed['thread']
workspace = '/work/clone' if k8s=='1' else str(root / 'mail' / '.postmaster' / 'workspaces' / tid / seat)
key = re.sub(r'[^A-Za-z0-9]', '-', workspace)
if len(key) > 200:
    sys.exit('Error: work dir path too long for a claude project key; use a shorter --work-dir')
store = root / 'mail' / '.postmaster' / 'state' / tid / seat
project_dir = store / key; project_dir.mkdir(parents=True)
seeded = project_dir / f'{sid}.jsonl'
data, kept, dropped = cut_lines(source)
seeded.write_bytes(data)
# Subagent transcripts live in a sibling directory named for the session;
# each is cut by the same rule, and anything else in it is copied as is.
sibling = source.with_suffix('')
sibling_jsonl = sibling_other = 0
if sibling.is_dir():
    for path in sorted(sibling.rglob('*')):
        if not path.is_file():
            continue
        dest = project_dir / sid / path.relative_to(sibling)
        dest.parent.mkdir(parents=True, exist_ok=True)
        if path.suffix == '.jsonl':
            dest.write_bytes(cut_lines(path)[0]); sibling_jsonl += 1
        else:
            shutil.copyfile(path, dest); sibling_other += 1
sessions = root / 'mail' / '.postmaster' / 'sessions' / tid
sessions.mkdir(parents=True)
(sessions / seat).write_text(sid + '\n')
# The postmaster's record of which review target the session last reviewed.
if fresh_from:
    (sessions / '.targets').mkdir()
    (sessions / '.targets' / seat).write_text(fresh_from + '\n')
sha = lambda p: hashlib.sha256(p.read_bytes()).hexdigest()
(root / 'session-seed.json').write_text(json.dumps({
    'session_transcript': str(source), 'session_transcript_sha256': sha(source),
    'seeded_transcript': str(seeded), 'seeded_transcript_sha256': sha(seeded),
    'session_cut': cut_text, 'session_entries_kept': kept, 'session_entries_dropped': dropped,
    'session_subagent_transcripts': sibling_jsonl, 'session_other_files': sibling_other,
    'session_id': sid, 'session_previous_target': fresh_from or None}))
PY
fi
start=$(date -u +%Y-%m-%dT%H:%M:%SZ)
status=1 reply='' run_dir='' stopped_runs=() stop_failures=() faithful='null' drop_metadata=''
# shellcheck disable=SC2329 # EXIT trap invokes this function.
record() {
    # Before the seed exists there is nothing to compare a launch with.
    [[ ! -f "$work/upstream-head-seed.json" ]] || check_upstream > /dev/null 2>&1 || true
    REPLAY_STATUS=$status REPLAY_REPLY=$reply REPLAY_RUN_DIR=$run_dir REPLAY_START=$start \
    REPLAY_EXPORT=$export_file REPLAY_SEAT=$seat REPLAY_REF=$ref REPLAY_MODEL=$model \
    REPLAY_THINKING=$thinking REPLAY_FORK_REF=$fork_ref REPLAY_OVERLAY=$personas_overlay \
    REPLAY_LAUNCHER=$FORK_SANDBOX_POSTMASTER_LAUNCHER REPLAY_LIVE_CLI=$live_cli_version \
    REPLAY_CREDENTIALS=$claude_credentials REPLAY_FAITHFUL=$faithful REPLAY_DROP=$drop_metadata \
    REPLAY_RT_MODE=$review_target_mode REPLAY_K8S_ENV=$k8s_env REPLAY_IMAGE=$seat_image REPLAY_PREPARED=$prepare_only REPLAY_WINDOW_OVERRIDE=$window_override \
    REPLAY_STOPPED="$(printf '%s\n' "${stopped_runs[@]}")" \
    REPLAY_STOP_FAILURES="$(printf '%s\n' "${stop_failures[@]}")" \
    REPLAY_OVERLAY_FILES="$(printf '%s\n' "${overlay_files[@]}")" python3 - "$work" <<'PY'
import json,os,pathlib,sys,datetime,hashlib
root=pathlib.Path(sys.argv[1]); data=json.loads((root/'seed.json').read_text())
text_root=root/'text'/'fleet'
hashes={str(p.relative_to(text_root)):hashlib.sha256(p.read_bytes()).hexdigest()
        for section in ('personas','prompts') for p in sorted((text_root/section).glob('*.md'))}
data.update({'export':os.environ['REPLAY_EXPORT'],'seat':os.environ['REPLAY_SEAT'],'personas_ref':os.environ['REPLAY_REF'],
 'model':os.environ['REPLAY_MODEL'],'thinking':os.environ['REPLAY_THINKING'],'fork_sandbox_commit':os.environ['REPLAY_FORK_REF'],
 'start_time':os.environ['REPLAY_START'],'end_time':datetime.datetime.now(datetime.timezone.utc).isoformat(),
 'exit_status':int(os.environ['REPLAY_STATUS']),'run_dir':os.environ['REPLAY_RUN_DIR'],'reply_path':os.environ['REPLAY_REPLY'],
 'personas_overlay':os.environ['REPLAY_OVERLAY'] or None,
 'launcher':os.environ['REPLAY_LAUNCHER'],
 'claude_credentials':os.environ['REPLAY_CREDENTIALS'] or None,
 'k8s_env':os.environ['REPLAY_K8S_ENV'] or None,
 'seat_image':os.environ['REPLAY_IMAGE'] or None,
 'prepared':os.environ['REPLAY_PREPARED']=='1',
 'model_window_override':os.environ['REPLAY_WINDOW_OVERRIDE']=='1',
 'stopped_runs':[x for x in os.environ['REPLAY_STOPPED'].splitlines() if x],
 'stop_failures':[x for x in os.environ['REPLAY_STOP_FAILURES'].splitlines() if x],
 'overlaid_files':[x for x in os.environ['REPLAY_OVERLAY_FILES'].splitlines() if x] if os.environ['REPLAY_OVERLAY'] else [],
 'text_sha256':hashes})
records=sorted((root/'mail'/'.postmaster'/'runs').glob('*.env'))
if records:
    rid=records[0].stem
    for key,path in [('handoff',root/'mail'/'.postmaster'/'handoffs'/f'{rid}.md'),
                     ('thread_snapshot',root/'mail'/'.postmaster'/'wake-threads'/rid/'thread.txt')]:
        data[key+'_path']=str(path) if path.is_file() else None
        data[key+'_sha256']=hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None
uh_file=root/'upstream-head-seed.json'
data['upstream_head_seeded']=json.loads(uh_file.read_text()) if uh_file.is_file() else None
data['review_target_mode']=os.environ['REPLAY_RT_MODE']
up_file=root/'upstream-check.json'
data['upstream_ref']=json.loads(up_file.read_text()) if up_file.is_file() else None
if data['upstream_head_seeded'] and data['upstream_head_seeded'].get('state') and data['upstream_ref'] and data['review_target_mode']=='sets':
    up=data['upstream_ref']
    data['upstream_head_seeded']['consumed_by_wake']=bool(up['received'] and up['matches_seed'])
seed_file=root/'session-seed.json'; check_file=root/'session-check.json'
data.update(json.loads(seed_file.read_text()) if seed_file.is_file() else {'session_transcript':None})
check=json.loads(check_file.read_text()) if check_file.is_file() else {}
data['resumed']=bool(check.get('resumed'))
data['init_session_id']=check.get('init_session_id')
data['cli_version']=check.get('cli_version'); data['cli_version_source']=check.get('cli_version_source')
data['live_cli_version']=os.environ['REPLAY_LIVE_CLI'] or None
data['faithful']={'true':True,'false':False}.get(os.environ['REPLAY_FAITHFUL'])
if os.environ['REPLAY_DROP']:
    data['thinking_drop']=json.loads(os.environ['REPLAY_DROP'])
(root/'replay.json').write_text(json.dumps(data,indent=2)+'\n')
PY
}
# Reads the wake's init event for the session it actually ran and the CLI
# version it ran under. A claude that cannot resume retries fresh and still
# replies, so only the init line tells a resumed replay from a fresh one.
check_session() {
    local launcher_cli=''
    local events_file=''
    if [[ -n "$run_dir" ]]; then
        events_file="$run_dir/events.jsonl"
        if ((k8s)) && [[ -f "$run_dir/k8s-run-dir" ]]; then
            local k8s_run_dir
            k8s_run_dir=$(cat "$run_dir/k8s-run-dir")
            events_file="$k8s_run_dir/events.jsonl"
        fi
    fi
    if command -v claude > /dev/null 2>&1; then
        launcher_cli=$(timeout 10 claude --version 2>/dev/null | awk 'NR==1 {print $1}') || launcher_cli=''
    fi
    python3 - "$work" "$events_file" "$session_id" "$launcher_cli" "$live_cli_version" <<'PY'
import json, pathlib, sys
root, events, sid, launcher_cli, live = sys.argv[1:]
root = pathlib.Path(root)
init = None
if events and pathlib.Path(events).is_file():
    for line in pathlib.Path(events).read_text(errors='replace').splitlines():
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict) and entry.get('type') == 'system' and entry.get('subtype') == 'init':
            init = entry
            break
init_sid = init.get('session_id') if init else None
version = init.get('claude_code_version') if init else None
source = 'init' if version else None
if not version and launcher_cli:
    version, source = launcher_cli, 'launcher'
check = {'init_session_id': init_sid, 'resumed': bool(sid) and init_sid == sid,
         'cli_version': version, 'cli_version_source': source}
if live and version != live:
    print(f'Warning: replay ran claude {version or "unknown"}; the live wake ran {live}', file=sys.stderr)
(root / 'session-check.json').write_text(json.dumps(check))
print('1' if check['resumed'] else '0')
PY
}
# What upstream ref the wake was launched with, read from the launch the
# staged postmaster wrote (each k8s wake dir's fs-argv: the launcher, then
# its arguments) and its postmaster.log, against the seeded upstream-head
# file. Prints 1 when the launch matches the seed (the seeded sha received
# once, or no seed and no ref), else 0. Metadata only.
check_upstream() {
    python3 - "$work" "$replay_tid" "$seat" <<'PY'
import json, pathlib, sys
root = pathlib.Path(sys.argv[1]); tid, seat = sys.argv[2:]
state = root / 'mail' / '.postmaster' / 'upstream-head' / f'{tid}.env'
expected = None
if state.is_file():
    expected = dict(l.split('=', 1) for l in state.read_text().splitlines() if '=' in l).get('SHA') or None
launches = sorted((root / 'runs').glob('pm-k8s-wake.*/fs-argv'))
received = []
for path in launches:
    argv = [a.decode(errors='replace') for a in path.read_bytes().split(b'\0')]
    received += [argv[i + 1].split('=', 1)[1] for i in range(len(argv) - 1)
                 if argv[i] == '--extra-ref' and argv[i + 1].startswith('upstream=')]
log = root / 'postmaster.log'
local_event = f'pm upstream-head-local-seat thread={tid[:8]} agent={seat}'
local = log.is_file() and any(l.rstrip('\n') == local_event for l in log.open(errors='replace'))
sha = received[0] if len(received) == 1 else None
check = {'expected_sha': expected, 'received': bool(received), 'received_sha': sha,
         'launches': len(launches), 'local_seat_event': local,
         'matches_seed': len(received) <= 1 and sha == expected}
(root / 'upstream-check.json').write_text(json.dumps(check))
print('1' if check['matches_seed'] else '0')
PY
}
check_faithfulness() {
    python3 - "$work" <<'PY'
import json,pathlib,sys
root=pathlib.Path(sys.argv[1]); seed=json.loads((root/'session-seed.json').read_text())
path=pathlib.Path(seed['seeded_transcript'])
drop=None
if not path.is_file():
    sys.exit(4)
lines=path.read_text(errors='replace').splitlines()
if len(lines)<=seed['session_entries_kept']:
    sys.exit(4)
for line in lines[seed['session_entries_kept']:]:
    try: entry=json.loads(line)
    except ValueError: continue
    attachments=[]
    if isinstance(entry,dict):
        attachments=entry.get('attachments',[])
        if isinstance(entry.get('attachment'),dict): attachments=[entry['attachment'],*attachments]
    for attachment in attachments:
        if isinstance(attachment,dict) and attachment.get('type')=='thinking_drop':
            newly=attachment.get('newlyDropped',{})
            drop={k:newly.get(k) for k in ('reason','reasonCounts','blockCount')}
            break
    if drop is not None: break
print(json.dumps(drop) if drop is not None else '')
PY
}
# shellcheck disable=SC2329 # EXIT trap invokes this function.
cleanup() {
    status=$?
    if (( status != 0 )); then
        local env_file candidate backend branch pid identity current_identity i
        local -a argv
        for env_file in "$work/mail/.postmaster/runs/"*.env; do
            [[ -f "$env_file" ]] || continue
            candidate=$(sed -n 's/^RUN_DIR=//p' "$env_file")
            [[ -n "$candidate" && ! -f "$candidate/summary.json" ]] || continue
            stopped_runs+=("$candidate")
            backend=$(sed -n 's/^BACKEND=//p' "$env_file")
            if [[ "$backend" == k8s ]]; then
                argv=()
                [[ -f "$candidate/fs-argv" ]] && mapfile -d '' -t argv < "$candidate/fs-argv"
                branch=''
                for ((i=0; i+1<${#argv[@]}; i++)); do
                    [[ "${argv[i]}" == --branch ]] && { branch=${argv[i+1]}; break; }
                done
                pid=$(cat "$candidate/pid" 2>/dev/null || true)
                identity=$(cat "$candidate/pid-identity" 2>/dev/null || true)
                current_identity="$(readlink /proc/self/ns/pid 2>/dev/null || true) $(cat /proc/sys/kernel/random/boot_id 2>/dev/null || true)"
                if [[ "$pid" =~ ^[1-9][0-9]*$ && -n "$identity" && "$identity" == "$current_identity" ]]; then
                    kill -TERM "$pid" 2>/dev/null || true
                fi
                if [[ -n "$branch" ]] && "${FORK_SANDBOX_POSTMASTER_K8S:-$fork_sandbox/scripts/fork-sandbox-k8s.sh}" rm --branch "$branch"; then
                    continue
                fi
            elif "$fork_sandbox/scripts/fork-sandbox" stop "$candidate"; then
                continue
            fi
            echo "Error: could not stop run $candidate" >&2
            stop_failures+=("$candidate")
        done
    fi
    record
}
trap cleanup EXIT
trap 'exit 143' TERM
trap 'exit 130' INT
# Seed the upstream-head state a live postmaster wrote when it routed the
# pre-cut messages (the replay marks them routed, so it never sees their
# X-Upstream-Head headers). The staged postmaster's own pm_record_upstream_head
# decides, so its acceptance rules are not copied here. Its fleet test reads the
# replay's one-seat registry, which would call every other seat a non-fleet
# sender; the shim answers for the persona names at the ref instead.
python3 - "$export_file" "$cut" "$work" <<'PY' || die 'could not read upstream-head headers'
import json, pathlib, sys
source, cut, work = sys.argv[1:]; cut = int(cut)
rows = []
for m in json.load(open(source))['messages'][:cut]:
    headers = dict(m['headers'])
    if 'X-Upstream-Head' in headers:
        sender = (headers.get('From') or m['from']).lstrip('@')
        rows.append('\t'.join([m['id'], sender, headers['X-Upstream-Head']]))
pathlib.Path(work, 'upstream-head-messages.tsv').write_text(''.join(r + '\n' for r in rows))
PY
cat > "$work/fleet-shim.sh" <<'SH'
#!/usr/bin/env bash
# resolve NAME: succeed for a persona the replayed ref defines.
[[ "${1-}" == resolve && "${2-}" =~ ^[a-z][a-z0-9-]*$ && -f "$(dirname "$0")/text/fleet/personas/$2.md" ]]
SH
chmod +x "$work/fleet-shim.sh"
(
    # shellcheck disable=SC1090,SC1091
    source "$fork_sandbox/scripts/fork-sandbox-postmaster.sh" || exit 1
    set +e
    # shellcheck disable=SC2034 # read by pm_record_upstream_head.
    FLEET="$work/fleet-shim.sh" PM_EVENTS_ENABLED=1
    while IFS=$'\t' read -r mid sender value; do
        pm_record_upstream_head "$replay_tid" "$mid" "$sender" "$value" ''
    done < "$work/upstream-head-messages.tsv"
    exit 0
) > "$work/upstream-head-seed.log" 2>&1 || die "could not source the staged postmaster; see $work/upstream-head-seed.log"
python3 - "$work" "$replay_tid" "$review_target_mode" <<'PY'
import json, pathlib, sys
root = pathlib.Path(sys.argv[1]); tid = sys.argv[2]; mode = sys.argv[3]
state = root / 'mail' / '.postmaster' / 'upstream-head' / f'{tid}.env'
log = (root / 'upstream-head-seed.log').read_text().splitlines()
seen = len((root / 'upstream-head-messages.tsv').read_text().splitlines())
seeded = None
if state.is_file():
    seeded = dict(l.split('=', 1) for l in state.read_text().splitlines() if '=' in l)
    seeded.pop('SET_AT', None)
# The staged postmaster reads this file only for a `sets` seat (the
# --extra-ref upstream hand-off and the version harvest) or to re-freeze an
# orphaned target, which never happens when the review sha is in the
# project. So a `follow` wake does not consume the seed; say so, rather than
# let `state` read as fidelity. For `sets` the wake's launch decides, and
# the record fills it in from upstream-check.json.
info = {'headers_seen': seen, 'ignored': sum(1 for l in log if l.startswith('pm upstream-head-ignored')), 'state': seeded,
        'review_target': mode, 'consumed_by_wake': False if mode == 'follow' else None}
(root / 'upstream-head-seed.json').write_text(json.dumps(info))
PY
if ((prepare_only)); then
    status=0
    record
    echo "$work"
    exit 0
fi
deadline=$((SECONDS+timeout))
while (( SECONDS < deadline )); do
    "$fork_sandbox/scripts/fork-sandbox-postmaster.sh" deliver --project "$project" --once >> "$work/postmaster.log" 2>&1 || die "postmaster failed; see $work/postmaster.log"
    mapfile -t runs < <(find "$work/mail/.postmaster/runs" -maxdepth 1 -name '*.env' -type f 2>/dev/null)
    if ((${#runs[@]} > 1)); then
        for run_record in "${runs[@]}"; do
            second_agent=$(sed -n 's/^AGENT=//p' "$run_record")
            [[ "$second_agent" == "$seat" ]] || die "a second wake is another seat: $second_agent"
        done
        die "a second wake is a retry of seat $seat"
    fi
    if ((${#runs[@]} == 1)); then
        run_dir=$(sed -n 's/^RUN_DIR=//p' "${runs[0]}")
        [[ -n "$run_dir" ]] || die 'run has no directory'
    fi
    mapfile -t replies < <(find "$work/mail/threads" -name '*.msg' -type f | sort)
    if ((${#replies[@]} > cut)); then
        ((${#replies[@]} == cut+1)) || die 'more than one reply harvested'
        reply=${replies[-1]}
        grep -q "^From: @$seat$" "$reply" || die 'reply came from another seat'
        resumed=$(check_session) || die 'could not read the wake events'
        upstream_ok=$(check_upstream) || die 'could not read the wake launch'
        status=0
        echo "$reply"
        # Checked first: a sets wake without the seeded upstream head is a
        # different wake, whatever its session did.
        if [[ "$review_target_mode" == sets && "$upstream_ok" != 1 ]]; then
            faithful=false
            echo 'Error: the sets wake was not launched with the seeded upstream head; do not score this run' >&2
            exit 8
        fi
        if [[ -n "$fresh_from" ]]; then
            faithful=false
            if [[ "$resumed" == 1 ]]; then
                echo "Error: the wake resumed session $session_id although its review target moved from $fresh_from" >&2
                exit 3
            fi
            if ! grep -q "^pm previous-transcript thread=${replay_tid:0:8} agent=$seat staged=yes\$" "$work/postmaster.log"; then
                echo 'Error: the fresh wake staged no previous transcript; see postmaster.log' >&2
                exit 7
            fi
            faithful=true
            exit 0
        fi
        if ((resume)) && [[ "$resumed" != 1 ]]; then
            echo "Error: the wake did not resume session $session_id; it started fresh" >&2
            exit 3
        fi
        if ((resume)); then
            drop_metadata=$(check_faithfulness) || {
                faithful=false
                echo 'Error: replay transcript was not recovered; do not score this run' >&2
                exit 4
            }
            if [[ -n "$drop_metadata" ]]; then
                faithful=false
                echo 'Error: replay dropped earlier thinking blocks; do not score this run' >&2
                exit 4
            fi
            # faithful=true is the one signal that a resumed run may be scored.
            if [[ "$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1])).get("cli_version") or "")' "$work/session-check.json")" != "$live_cli_version" ]]; then
                faithful=false
                echo 'Error: replay CLI version differs from the live wake; do not score this run' >&2
                exit 5
            fi
            if ((window_override)); then
                faithful=false
                echo 'Error: replay ran at a different context window from the live wake; do not score this run' >&2
                exit 6
            fi
            faithful=true
        fi
        exit 0
    fi
    sleep 1
done
die "timed out after $timeout seconds; see $work/postmaster.log"
