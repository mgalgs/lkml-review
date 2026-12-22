#!/usr/bin/env bash
# lkml-prior-rulings-test.sh — Exercise lkml-prior-rulings.py.
#
# Fixtures are main-thread exports built the way
# tests/lkml-panel-state-test.sh builds them: a generated Python helper
# (fx.py) assembles messages with invented ids, @name seats and fake
# 40-hex shas. Every fixture is also judged by the real
# lkml-panel-state.py, and the (digest, B<n>) pairs the renderer prints
# must equal the gate's ensemble.overruled pairs for the same export: a
# ruling list that drifted from the gate would suppress findings nobody
# ruled on.
#
# Usage: tests/lkml-prior-rulings-test.sh
#
# Covers:
#   - a ruling matched by the relayed id and one by X-Lkml-Digest-Of, in
#     thread order, byte for byte (heading, overrule line, quoted item);
#   - a quoted `> Digest-Overrule:` line, and one from a sender other
#     than @operator, are ignored;
#   - an overrule naming a B the digest lacks, or a digest that does not
#     exist, or a digest on a child no marker names, is skipped with a
#     stderr note;
#   - the no-rulings output, byte for byte;
#   - the reviewed head: X-Review-Target, else the sha of the marker
#     naming the digest's child, which wins over the `Sub-panel digest:`
#     line (`unknown` and the title fallback are unreachable through the
#     gate: a digest counts only on a marked child, and every marker
#     carries a full sha); rulings on an older head count too;
#   - an item's quote runs over its `###` subheadings and stops at a
#     `##<tab>` section heading;
#   - a malformed or unreadable export fails non-zero, naming the file,
#     with nothing on stdout -- a message record with headers: null too,
#     while the mail store's `error` placeholder is only noted;
#   - a root without X-Lkml-Ensemble: the gate judges no pass, so None;
#   - the renderer's own exit status is checked on every run;
#   - run through a symlink in a directory of its own (as installed on
#     PATH), it still loads lkml-panel-state.py beside its real path;
#   - a digest written with the ens-verifier template's "Already ruled"
#     section keeps its B/Q ids and Digest-Blocking count in the gate.

set -uo pipefail

repo_dir="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/.." && pwd)"
pr="$repo_dir/scripts/lkml-prior-rulings.py"
ps="$repo_dir/scripts/lkml-panel-state.py"

pass=0; fail=0; tmpdirs=()
cleanup() { local d; for d in "${tmpdirs[@]-}"; do [[ -n "$d" && -d "$d" ]] && rm -rf -- "$d"; done; }
trap cleanup EXIT
ok() { printf '  ok    %s\n' "$1"; pass=$(( pass + 1 )); }
no() { printf '  FAIL  %s\n' "$1"; [[ -n "${2:-}" ]] && printf '        %s\n' "$2"; fail=$(( fail + 1 )); }
check() {
    local label="$1" expected="$2" actual="$3"
    if [[ "$expected" == "$actual" ]]; then ok "$label"; else no "$label" "expected '$expected', got '$actual'"; fi
}
contains() {
    local label="$1" haystack="$2" needle="$3"
    case "$haystack" in
        *"$needle"*) ok "$label" ;;
        *) no "$label" "'$needle' not found in: $haystack" ;;
    esac
}

work="$(mktemp -d)"; tmpdirs+=("$work")
export PYTHONDONTWRITEBYTECODE=1

cat > "$work/fx.py" <<'FX'
import json, os

def sha(c):
    return c * 40

A, B, C, BASE = sha("a"), sha("b"), sha("c"), sha("e")
OPENER = "@ensemble-opener"
CH1 = "1111aaaa-0000-4000-8000-000000000001"
CH2 = "2222bbbb-0000-4000-8000-000000000002"
CH9 = "9999ffff-0000-4000-8000-000000000009"

ROOT_BODY = "\n".join([
    "Cover letter for the example series.",
    "",
    "Author: @pr-author",
    "Panel: @core, @tests, @docs",
    "Secretary: @secretary",
    "Version-Limit: 4",
    "Frozen-Head: " + A,
    "Base: " + BASE,
])

def msg(seq, frm, body, sha=None, extra=(), to=None, mid=None):
    h = [["From", frm]]
    if sha:
        h.append(["X-Review-Target", "pr/example " + sha])
    h.extend(list(x) for x in extra)
    return {"seq": seq, "id": mid or "m%03d" % seq, "headers": h, "from": frm,
            "to": to if to is not None else ["@panel"], "cc": [],
            "subject": "Re: [PATCH v1] Fix the thing",
            "date": "Mon, 02 Mar 2026 10:%02d:00 +0000" % (seq % 60),
            "in_reply_to": None, "body": body, "attachments": []}

def green():
    r = msg(1, "@pr-author", ROOT_BODY, sha=A,
            extra=[["X-Review-Target-Set", "pr/example " + A],
                   ["X-Version", "1"], ["X-Lkml-Ensemble", "required"]])
    seats = [msg(2 + i, w, "Reviewed-by: %s <%s@example.com>" % (w, w[1:]), sha=A,
                 extra=[["X-Version", "1"]])
             for i, w in enumerate(("@core", "@tests", "@docs"))]
    sec = msg(20, "@secretary", "All in.\n\nPanel-Version: 1\nPanel-Status: CONVERGED\n"
              "Panel-Verdict: SIGNED-OFF", sha=A, extra=[["X-Version", "1"]])
    return [r] + seats + [sec]

def marker(seq, child=CH1, sha_=A, attempt=1):
    return msg(seq, OPENER, "Ensemble pass started.", to=["@operator"],
               extra=[["X-Lkml-Ensemble-Started", "%s %s %d" % (child, sha_, attempt)]])

def item(kind, n, summary, detail):
    return ["### %s%d. %s" % (kind, n, summary)] + list(detail) + [""]

def digest_body(blocking=(), questions=(), title=None, ruled=("none",)):
    """The ens-verifier template. blocking/questions: lists of
    (summary, [detail lines])."""
    lines = [title if title is not None else
             "Sub-panel digest: 3 reviews of %s..%s" % (BASE, A), "", "## Blocking", ""]
    for i, (s, d) in enumerate(blocking, 1):
        lines += item("B", i, s, d)
    if not blocking:
        lines += ["none", ""]
    lines += ["## Questions for the author (answer each by id)", ""]
    for i, (s, d) in enumerate(questions, 1):
        lines += item("Q", i, s, d)
    if not questions:
        lines += ["none", ""]
    lines += ["## Non-blocking", "", "none", "",
              "## Dropped (not defects)", "", "none", "",
              "## Already ruled", ""] + list(ruled) + ["",
              "Digest-Blocking: %d" % len(blocking),
              "Panel-Version: 1", "Panel-Status: CONVERGED", "Panel-Verdict: SIGNED-OFF"]
    return "\n".join(lines)

def digest(seq, body, child=CH1, sha_=A, digest_of=None, mid=None):
    extra = [["X-Lkml-Sub-Panel", child]]
    if digest_of:
        extra.append(["X-Lkml-Digest-Of", digest_of])
    return msg(seq, "@relay", body, sha=sha_, to=["@pr-author"], extra=extra, mid=mid)

def op(seq, body, frm="@operator"):
    return msg(seq, frm, body, to=["@pr-author"])

def status():
    return {"thread": "t-example", "unrouted": 0, "flag": None, "grant": False,
            "review_target": {"branch": "pr/example", "sha": A, "version": 1,
                              "set_by": "@pr-author", "set_at": "2026-03-02T10:00:00Z"},
            "spawns": 0, "runs": [], "retries": [], "held": []}

def write(d, msgs):
    with open(os.path.join(d, "export.json"), "w") as f:
        json.dump({"thread": "t-example", "messages": msgs, "senders": {},
                   "addressed": []}, f)
    with open(os.path.join(d, "status.json"), "w") as f:
        json.dump(status(), f)
FX

gen() {
    local d="$work/case-$1"; mkdir -p -- "$d"
    PYTHONPATH="$work" D="$d" python3 -c '
import os, sys
from fx import *
D = os.environ["D"]
exec(sys.stdin.read())
'
}

OUT=""; ERR=""; RC=0
run_case() {
    local d="$work/case-$1"
    # The x keeps trailing newlines; the renderer's own status is the
    # substitution's, so a renderer that prints and then fails is caught.
    OUT="$("$pr" --export-file "$d/export.json" 2>"$work/err"; rc=$?; printf x; exit "$rc")"; RC=$?
    OUT="${OUT%x}"
    ERR="$(cat "$work/err")"
}

# same_pairs <case>: the renderer's (digest, B) pairs equal the gate's
# ensemble.overruled pairs. A ruling names its digest as written (the
# relayed id or its X-Lkml-Digest-Of); the gate names the relayed id, so
# a written id stands for every digest it names.
same_pairs() {
    local d="$work/case-$1" got rc
    "$ps" --export-file "$d/export.json" --status-file "$d/status.json" \
        --now 2026-03-02T10:59:00Z > "$d/state.json" 2>/dev/null
    "$pr" --export-file "$d/export.json" > "$d/rulings.md" 2>/dev/null; rc=$?
    if [[ $rc -ne 0 ]]; then
        echo "renderer exited $rc"; return
    fi
    got="$(python3 - "$d/state.json" "$d/rulings.md" <<'PY'
import json, re, sys
state = json.load(open(sys.argv[1]))
# No ensemble object: the gate judged no pass and honours no overrule.
ens = state.get("ensemble") or {"overruled": [], "digests": []}
gate = {(o["digest"], o["id"]) for o in ens["overruled"]}
mine = set()
for ln in open(sys.argv[2]).read().split("\n"):
    mt = re.fullmatch(r"Digest-Overrule: (\S+) (B[0-9]+) -- .*", ln)
    if mt:
        hit = {(dg["message_id"], mt.group(2)) for dg in ens["digests"]
               if mt.group(1) in (dg["message_id"], dg["digest_of"])
               and mt.group(2) in dg["blocking"]}
        # A printed ruling that names no digest with that B is a stray.
        mine |= hit or {("?" + mt.group(1), mt.group(2))}
print("same %d" % len(gate) if mine == gate else "differ gate=%s mine=%s" % (sorted(gate), sorted(mine)))
PY
)"
    echo "$got"
}

[[ -x "$pr" ]] || { echo "not executable: $pr" >&2; exit 1; }

printf '\n== --help and usage ==\n'
out="$("$pr" --help)"; rc=$?
check "--help exits 0" "0" "$rc"
contains "--help prints the header" "$out" "A ruling is exactly what the gate honours"
"$pr" >/dev/null 2>"$work/err"; rc=$?
check "no --export-file is a usage error" "2" "$rc"
"$pr" --export-file x --bogus >/dev/null 2>"$work/err"; rc=$?
check "an unknown argument is a usage error" "2" "$rc"

printf '\n== two rulings: by relayed id and by X-Lkml-Digest-Of ==\n'
gen two <<'PY'
b1 = ("The retry loop drops the last write", ["- Where: lib/example.py:10",
      "- Failure: a timeout on the final attempt loses the write", "",
      "  The caller sees success.", "- Raised by: 2 of 3 reviews"])
b2 = ("The cache key ignores the tenant", ["- Where: lib/cache.py:42",
      "- Failure: tenant A reads tenant B's entry"])
q1 = ("Is the lock held across the await?", ["- Where: lib/lock.py:7"])
d = digest(22, digest_body([b1, b2], [q1]), digest_of="d1d1d1d1-0000-4000-8000-0000000000d1",
           mid="5e1f0000-aaaa-4bbb-8ccc-000000000022")
write(D, green() + [marker(21), d,
    op(23, "Looked at it.\n\nDigest-Overrule: 5e1f0000-aaaa-4bbb-8ccc-000000000022 B1 -- the final attempt is idempotent"),
    op(24, "> Digest-Overrule: 5e1f0000-aaaa-4bbb-8ccc-000000000022 B2 -- quoted, not a ruling"),
    op(25, "Digest-Overrule: 5e1f0000-aaaa-4bbb-8ccc-000000000022 B2 -- not the operator", frm="@core"),
    op(26, "Digest-Overrule: d1d1d1d1-0000-4000-8000-0000000000d1 B2 -- one tenant per deploy")])
PY
run_case two
check "(two) exits 0" "0" "$RC"
expected="$(cat <<EOF
# Prior operator rulings

@operator overruled these blocking items from earlier ensemble digests of this pull request. Each item was judged against the head its digest reviewed, named below.

## Ruling 1: digest 5e1f0000 B1 (reviewed head $(printf 'a%.0s' $(seq 40)))

Digest-Overrule: 5e1f0000-aaaa-4bbb-8ccc-000000000022 B1 -- the final attempt is idempotent

> ### B1. The retry loop drops the last write
> - Where: lib/example.py:10
> - Failure: a timeout on the final attempt loses the write
>
>   The caller sees success.
> - Raised by: 2 of 3 reviews

## Ruling 2: digest d1d1d1d1 B2 (reviewed head $(printf 'a%.0s' $(seq 40)))

Digest-Overrule: d1d1d1d1-0000-4000-8000-0000000000d1 B2 -- one tenant per deploy

> ### B2. The cache key ignores the tenant
> - Where: lib/cache.py:42
> - Failure: tenant A reads tenant B's entry
EOF
)"
check "(two) the file, byte for byte" "$expected"$'\n' "$OUT"
check "(two) no stderr notes" "" "$ERR"
check "(two) the printed pairs are the gate's" "same 2" "$(same_pairs two)"

printf '\n== skipped overrules ==\n'
gen skip <<'PY'
b1 = ("A defect", ["- Where: lib/a.py:1"])
write(D, green() + [marker(21), digest(22, digest_body([b1]), digest_of="d2d2d2d2"),
    digest(23, digest_body([b1]), child=CH9, digest_of="d9d9d9d9"),
    op(24, "Digest-Overrule: m022 B5 -- no such item"),
    op(25, "Digest-Overrule: 0badbeef B1 -- no such digest"),
    op(26, "Digest-Overrule: d9d9d9d9 B1 -- a child no marker names")])
PY
run_case skip
none="$(printf '%s\n' '# Prior operator rulings' '' \
    "None: @operator has overruled no blocking item on this pull request's ensemble digests.")"
check "(skip) exits 0" "0" "$RC"
check "(skip) nothing ruled: the None file, byte for byte" "$none"$'\n' "$OUT"
contains "(skip) a missing B is noted" "$ERR" "skipped Digest-Overrule: m022 B5 (message m024): the digest has no B5"
contains "(skip) a missing digest is noted" "$ERR" "skipped Digest-Overrule: 0badbeef B1 (message m025): names no relayed ensemble digest"
contains "(skip) an unmarked child's digest is noted" "$ERR" "skipped Digest-Overrule: d9d9d9d9 B1 (message m026): names no relayed ensemble digest"
check "(skip) one note per skipped line" "3" "$(grep -c '^lkml-prior-rulings: skipped' <<<"$ERR")"
check "(skip) the printed pairs are the gate's" "same 0" "$(same_pairs skip)"

gen dup <<'PY'
b1 = ("A defect", ["- Where: lib/a.py:1"])
write(D, green() + [marker(21), digest(22, digest_body([b1]), digest_of="d3d3d3d3"),
    op(23, "Digest-Overrule: m022 B1 -- first\nDigest-Overrule: d3d3d3d3 B1 -- again")])
PY
run_case dup
check "(dup) a second line on the same item is not a second ruling" "1" "$(grep -c '^## Ruling' <<<"$OUT")"
contains "(dup) and is noted" "$ERR" "an earlier line already overruled B1 there"
check "(dup) the printed pairs are the gate's" "same 1" "$(same_pairs dup)"

printf '\n== no rulings at all ==\n'
gen none <<'PY'
write(D, green() + [marker(21), digest(22, digest_body([("A defect", ["- Where: x"])]))])
PY
run_case none
check "(none) the None file, byte for byte" "$none"$'\n' "$OUT"
check "(none) no stderr" "" "$ERR"
check "(none) the printed pairs are the gate's" "same 0" "$(same_pairs none)"

printf '\n== reviewed head fallbacks, rulings across heads ==\n'
gen heads <<'PY'
b1 = ("Old-head defect", ["- Where: lib/a.py:1"])
# Neither digest has X-Review-Target. Pass 1's marker names C (an older
# head) while its title line names B: the marker wins. Pass 2's digest
# names no head anywhere: its marker's A is printed.
d1 = digest(22, digest_body([b1], title="Sub-panel digest: 3 reviews of %s..%s" % (BASE, B)),
            child=CH1, sha_=None, digest_of="e1e1e1e1")
d2 = digest(24, digest_body([b1], title="Ensemble digest."), child=CH2, sha_=None,
            digest_of="e2e2e2e2")
write(D, green() + [marker(21, child=CH1, sha_=C), d1,
    marker(23, child=CH2, sha_=A, attempt=1), d2,
    op(25, "Digest-Overrule: e2e2e2e2 B1 -- second\nDigest-Overrule: e1e1e1e1 B1 -- first")])
PY
run_case heads
check "(heads) line order within a message, and the marker's sha over the title line" \
    "## Ruling 1: digest e2e2e2e2 B1 (reviewed head $(printf 'a%.0s' $(seq 40)))|## Ruling 2: digest e1e1e1e1 B1 (reviewed head $(printf 'c%.0s' $(seq 40)))" \
    "$(grep '^## Ruling' <<<"$OUT" | paste -sd'|')"
check "(heads) the printed pairs are the gate's" "same 2" "$(same_pairs heads)"

printf '\n== an item quote ends at the gate'"'"'s structure, not at ### ==\n'
gen sub <<'PY'
b1 = ("The parser drops a field", ["- Where: lib/p.py:3", "", "### Details", "",
      "The third field is lost.", "", "### Repro", "", "  run p.py on x.csv"])
body = digest_body([b1]).replace("## Questions for the author", "##\tQuestions for the author")
write(D, green() + [marker(21), digest(22, body),
    op(23, "Digest-Overrule: m022 B1 -- the field is unused")])
PY
run_case sub
check "(sub) exits 0" "0" "$RC"
expected="$(cat <<'EOF'
> ### B1. The parser drops a field
> - Where: lib/p.py:3
>
> ### Details
>
> The third field is lost.
>
> ### Repro
>
>   run p.py on x.csv
EOF
)"
check "(sub) the item is quoted whole, up to the tab-separated ## heading" \
    "$expected" "$(sed -n '/^> ### B1\./,$p' <<<"$OUT")"
check "(sub) the printed pairs are the gate's" "same 1" "$(same_pairs sub)"

printf '\n== run through a symlink elsewhere ==\n'
mkdir -p -- "$work/bin"; ln -s -- "$pr" "$work/bin/lkml-prior-rulings.py"
out="$("$work/bin/lkml-prior-rulings.py" --export-file "$work/case-two/export.json" 2>"$work/err")"; rc=$?
check "(symlink) exits 0, no stderr" "0 " "$rc $(cat "$work/err")"
check "(symlink) prints the same file as the checkout copy" "$("$pr" --export-file "$work/case-two/export.json" 2>/dev/null)" "$out"

printf '\n== malformed exports fail loudly ==\n'
d="$work/case-bad"; mkdir -p "$d"
printf '{"thread": "t", "messages": [' > "$d/trunc.json"
printf '{"thread": 1, "messages": []}' > "$d/shape.json"
printf '{"thread": "t", "messages": [{"id": "x"}]}' > "$d/noseq.json"
printf '{"thread": "t", "messages": []}' > "$d/empty.json"
for f in trunc shape noseq empty missing; do
    out="$("$pr" --export-file "$d/$f.json" 2>"$work/err")"; rc=$?
    check "($f) exits 1 with nothing on stdout" "1 " "$rc $out"
    contains "($f) the error names the file" "$(cat "$work/err")" "Error: $d/$f.json"
done

printf '\n== an Already ruled section adds no item to the gate ==\n'
gen tmpl <<'PY'
b1 = ("A defect", ["- Where: lib/a.py:1"])
q1 = ("A question?", ["- Where: lib/b.py:2"])
body = digest_body([b1], [q1], ruled=[
    "- The cache key ignores the tenant -- ruled in d1d1d1d1 B3; git diff shows lib/cache.py unchanged",
    "- ### B4. not a heading here -- ruled in d1d1d1d1 B4; unchanged"])
write(D, green() + [marker(21), digest(22, body)])
PY
d="$work/case-tmpl"
"$ps" --export-file "$d/export.json" --status-file "$d/status.json" --now 2026-03-02T10:59:00Z > "$d/state.json"
check "(tmpl) the gate reads B1 / Q1 / Digest-Blocking 1, not malformed" '["B1"] ["Q1"] 1 null' \
    "$(jq -c '.ensemble.digests[0].blocking' "$d/state.json") $(jq -c '.ensemble.digests[0].questions' "$d/state.json") $(jq -r '.ensemble.digest_blocking' "$d/state.json") $(jq -r '.ensemble.digests[0].malformed' "$d/state.json")"
run_case tmpl
check "(tmpl) Already ruled bullets are no ruling: the None file" "$none"$'\n' "$OUT"
check "(tmpl) the printed pairs are the gate's" "same 0" "$(same_pairs tmpl)"

printf '\n== the gate'"'"'s opt-in: no X-Lkml-Ensemble, no rulings ==\n'
gen optout <<'PY'
b1 = ("A defect", ["- Where: lib/a.py:1"])
msgs = green() + [marker(21), digest(22, digest_body([b1])),
                  op(23, "Digest-Overrule: m022 B1 -- fine")]
msgs[0]["headers"] = [h for h in msgs[0]["headers"] if h[0] != "X-Lkml-Ensemble"]
write(D, msgs)
PY
run_case optout
check "(optout) exits 0" "0" "$RC"
check "(optout) the None file, byte for byte" "$none"$'\n' "$OUT"
contains "(optout) stderr says why" "$ERR" "not an ensemble-gated main thread"
check "(optout) the printed pairs are the gate's" "same 0" "$(same_pairs optout)"

printf '\n== malformed message records vs. unreadable placeholders ==\n'
gen nullhdr <<'PY'
b1 = ("A defect", ["- Where: lib/a.py:1"])
o = op(23, "Digest-Overrule: m022 B1 -- fine")
o["headers"] = None
write(D, green() + [marker(21), digest(22, digest_body([b1])), o])
PY
run_case nullhdr
check "(nullhdr) a record with headers: null exits 1, nothing on stdout" "1 " "$RC $OUT"
contains "(nullhdr) the error names the file and the seq" "$ERR" "Error: $work/case-nullhdr/export.json: malformed message record(s) (seq 23)"

gen placeholder <<'PY'
b1 = ("A defect", ["- Where: lib/a.py:1"])
write(D, green() + [marker(21), digest(22, digest_body([b1])),
    {"seq": 23, "error": "unreadable", "file": "m023.eml"},
    op(24, "Digest-Overrule: m022 B1 -- fine")])
PY
run_case placeholder
check "(placeholder) the mail store's error placeholder is not fatal" "0" "$RC"
check "(placeholder) the readable ruling is still printed" "1" "$(grep -c '^## Ruling' <<<"$OUT")"
contains "(placeholder) and the unreadable message is noted" "$ERR" "1 unreadable message(s) in the export (seq 23)"
check "(placeholder) the printed pairs are the gate's" "same 1" "$(same_pairs placeholder)"

printf '\n%d passed, %d failed\n' "$pass" "$fail"
[[ $fail -eq 0 ]]
