#!/usr/bin/env bash
# lkml-fleet-personas-test.sh — Confirm every fleet/personas/*.md file's
# frontmatter parses cleanly under the REAL fork-sandbox fleet parser,
# not a stub or a reimplementation. A fixture written by whoever wrote
# the persona files cannot catch a misread of that external format (see
# CLAUDE.md's "false green" hazard) -- only the real parser can, which
# is why this suite shells out to `fork-sandbox fleet resolve` instead
# of parsing the YAML itself. Without fork-sandbox on PATH those checks
# SKIP and the rest of the suite still runs.
#
# The text checks run on each seat's assembled text: the persona file,
# then the fleet/prompts/protocol-<name>.md its `protocol:` frontmatter
# names, the order fork-sandbox prints them in at wake time. A reviewer
# persona is role-only; the shared reviewer protocol lives once, in
# protocol-reviewer.md, and the machinery seats' own copies of its
# sections are compared against it.
#
# Usage: tests/lkml-fleet-personas-test.sh

set -uo pipefail

repo_dir="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/.." && pwd)"
personas_dir="$repo_dir/fleet/personas"
prompts_dir="$repo_dir/fleet/prompts"
reviewers="architecture core devils-advocate docs newcomer operability second-opinion security tests"

pass=0; fail=0
ok() { printf '  ok    %s\n' "$1"; pass=$(( pass + 1 )); }
no() { printf '  FAIL  %s\n' "$1"; [[ -n "${2:-}" ]] && printf '        %s\n' "$2"; fail=$(( fail + 1 )); }
check() {
    local label="$1" expected="$2" actual="$3"
    if [[ "$expected" == "$actual" ]]; then ok "$label"; else no "$label" "expected '$expected', got '$actual'"; fi
}

work="$(mktemp -d)"
trap 'rm -rf -- "$work"' EXIT
fleet_file="$work/fleet.yaml"
printf 'agents: {}\nlists: {}\n' > "$fleet_file"

export FORK_SANDBOX_PERSONAS_DIR="$personas_dir"
export FORK_SANDBOX_PROMPTS_DIR="$prompts_dir"
export FORK_SANDBOX_FLEET_FILE="$fleet_file"

have_fork_sandbox=false
command -v fork-sandbox >/dev/null 2>&1 && have_fork_sandbox=true
if ! $have_fork_sandbox; then
    echo "SKIP: fork-sandbox not installed; the fleet parser checks need it on PATH."
else
if out="$(fork-sandbox fleet check 2>&1)"; then
    ok "fleet check accepts every persona file's frontmatter"
else
    no "fleet check accepts every persona file's frontmatter" "$out"
fi

for f in "$personas_dir"/*.md; do
    name="$(basename "$f" .md)"
    resolved="$(fork-sandbox fleet resolve "$name" 2>&1)"
    description="$(printf '%s\n' "$resolved" | sed -n '6p')"
    if [[ -n "$description" ]]; then
        ok "$name resolves a non-empty description"
    else
        no "$name resolves a non-empty description" "$resolved"
    fi
done

# ci pins network: sealed in its own persona frontmatter -- the seat
# that executes untrusted code -- and it must resolve, not silently
# fall into an ignored comment.
ci_network="$(fork-sandbox fleet resolve ci 2>&1 | sed -n '4p')"
if [[ "$ci_network" == "sealed" ]]; then
    ok "ci resolves network=sealed"
else
    no "ci resolves network=sealed" "got '$ci_network'"
fi

# core's bug-hunt first pass asks for high effort; on a claude seat
# `thinking` is what becomes `claude --effort`, so it must resolve.
core_thinking="$(fork-sandbox fleet resolve core 2>&1 | sed -n '3p')"
if [[ "$core_thinking" == "high" ]]; then
    ok "core resolves thinking=high"
else
    no "core resolves thinking=high" "got '$core_thinking'"
fi

# The pi reviewers name the harness and nothing else: which model and
# endpoint they run on is site config, carried by the fleet entry. A
# model in the frontmatter would pin a backend into a public persona.
for name in operability second-opinion; do
    resolved="$(fork-sandbox fleet resolve "$name" 2>&1)"
    harness="$(sed -n '1p' <<<"$resolved")"
    model="$(sed -n '2p' <<<"$resolved")"
    if [[ "$harness" == "pi" && -z "$model" ]]; then
        ok "$name resolves harness=pi with no model"
    else
        no "$name resolves harness=pi with no model" "got harness '$harness', model '$model'"
    fi
done
da="$(fork-sandbox fleet resolve devils-advocate 2>&1 | sed -n '1,3p' | tr '\n' ' ')"
if [[ "$da" == "claude opus high " ]]; then
    ok "devils-advocate resolves claude/opus/thinking=high"
else
    no "devils-advocate resolves claude/opus/thinking=high" "got '$da'"
fi
fi

# Assemble each seat's text the way the protocol slot does: the persona
# file, then the protocol file its frontmatter names, verbatim. Every
# text check below reads these, so a section a reviewer gets from the
# shared protocol is checked exactly where the seat sees it.
frontmatter_protocol() {
    awk 'NR == 1 && $0 != "---" { exit }
         NR > 1 && /^---$/ { exit }
         NR > 1 && sub(/^protocol:[ \t]*/, "") { print; exit }' "$1"
}
body_after_frontmatter() {
    awk 'NR == 1 && $0 == "---" { fm = 1; next }
         fm && /^---$/ { fm = 0; next }
         !fm { print }' "$1"
}
texts_dir="$work/texts"; mkdir -p -- "$texts_dir"
for f in "$personas_dir"/*.md; do
    name="$(basename "$f" .md)"
    cp -- "$f" "$texts_dir/$name.md"
    protocol="$(frontmatter_protocol "$f")"
    [[ -n "$protocol" ]] || continue
    if [[ -f "$prompts_dir/protocol-$protocol.md" ]]; then
        cat -- "$prompts_dir/protocol-$protocol.md" >> "$texts_dir/$name.md"
    else
        no "$name's protocol file exists" "no $prompts_dir/protocol-$protocol.md"
    fi
done

# A reviewer persona is role-only: it names the shared protocol, and
# carries none of the protocol's sections itself.
protocol_file="$prompts_dir/protocol-reviewer.md"
if [[ -f "$protocol_file" ]]; then
    ok "fleet/prompts/protocol-reviewer.md exists"
else
    no "fleet/prompts/protocol-reviewer.md exists" "missing"
fi
for name in $reviewers; do
    f="$personas_dir/$name.md"
    check "$name names protocol: reviewer" "reviewer" "$(frontmatter_protocol "$f")"
    if grep -qxF '## Tier focus and recheck scope' "$f"; then
        no "$name.md does not carry the protocol tail itself" "found '## Tier focus and recheck scope'"
    else
        ok "$name.md does not carry the protocol tail itself"
    fi
    dup="$(grep -xF -f <(grep '^## ' "$protocol_file" 2>/dev/null) "$f" | tr '\n' ' ')"
    if [[ -z "$dup" ]]; then
        ok "$name.md repeats no protocol section heading"
    else
        no "$name.md repeats no protocol section heading" "found: $dup"
    fi
done
for name in ci author distiller secretary pr-author ens-ccr ens-cxr ens-verifier; do
    check "$name names no protocol (machinery keeps its own text)" "" "$(frontmatter_protocol "$personas_dir/$name.md")"
done
# The protocol opens with the blank line that ends the role text, so a
# persona body ends on its last line of prose and an editor trimming
# trailing blank lines cannot change the assembled prompt.
check "protocol-reviewer.md opens with the separating blank line" "" "$(head -n 1 "$protocol_file" 2>/dev/null)"
check "protocol-reviewer.md's first heading is the tier focus section" \
    "## Tier focus and recheck scope" "$(sed -n '2p' "$protocol_file" 2>/dev/null)"
# Moving the tail out of the personas changed no seat's prompt: each
# reviewer's body plus the protocol file is byte-identical to the body
# its persona file carried before the split. Pinned as a hash of that
# assembled body so drift in either half fails here; a deliberate edit
# to a persona or the protocol updates its hash in the same commit.
while read -r name want; do
    got="$( { body_after_frontmatter "$personas_dir/$name.md"; cat -- "$protocol_file"; } 2>/dev/null \
            | sha256sum | cut -d' ' -f1)"
    check "$name's body + protocol-reviewer.md is its pre-split body" "$want" "$got"
done <<'HASHES'
architecture 7b66ee7e4079003351a1e115122290fbdddcdbb547316aebe91c6fd9ec0a9826
core 8466af93c6b81403963985db969ea5ede565018255986428b1c0e35a59a9a5aa
devils-advocate b90b410131bcf1e9156e90af84f8f1dd52c637597f444ba708d2776e8396f768
docs 1036d619cab9539c911d0f75c05bb608eec83843f27810c4288ee660f3b2e440
newcomer 9a0cfc0a9dc3f5d6cc585401f6518a77c369aabffe028ad4a719c489bf0f41d2
operability a68a607dd795d32e0bc5d17bfe4d84ee1cb2df096ea39e3e5906c6997b4ada0c
second-opinion d94e01ca1e01efee45861fd6ff656b33927f2f0c465b3104ba208fc9b98a863e
security 1d44ca798cd45a26ed3dfbb91a8d48de73602d014c32cd921a88a0dd014c116b
tests 7258be77198f01906b8bfdd6f67d86e5028f08454b7e8e76297c7afd93e44847
HASHES

# The ci persona's suite source is a two-path contract: an executable
# .agents/ci/run-tests at the repo root wins (the repo's own statement
# of how to run its whole suite); otherwise the persona falls back to
# tests/*-test.sh. Pin both paths and the contract path's reporting.
ci_md="$texts_dir/ci.md"
has_flat() { # like has, but the file is flattened so a needle may span a wrap
    if tr '\n' ' ' < "$1" | sed 's/  */ /g' | grep -F -- "$2" >/dev/null; then
        ok "$3"
    else
        no "$3" "'$2' not found in $(basename "$1")"
    fi
}
has() { # $1=file $2=fixed string $3=description
    if grep -qF -- "$2" "$1"; then
        ok "$3"
    else
        no "$3" "'$2' not found in $(basename "$1")"
    fi
}

# The codex ensemble seat runs `codex review` nested inside its own codex
# session, inside the seat's sandbox. Codex's own sandbox cannot be built
# there, so a nested review without the bypass fails every command.
# The verifier's trailer is read by lkml-panel-state.py, which refuses a
# Panel-Version that is not a number: the pass then never converges and
# its digest is never relayed. The template must not invite a sha.
has "$personas_dir/ens-verifier.md" "Panel-Version: <the number in the root's X-Version: header, 1 on a pass>" \
    "ens-verifier.md's trailer template asks for the X-Version number"
if grep -qF 'Panel-Version: <the version under review>' "$personas_dir/ens-verifier.md"; then
    no "ens-verifier.md no longer asks for 'the version under review' in Panel-Version" "still present"
else ok "ens-verifier.md no longer asks for 'the version under review' in Panel-Version"; fi
# The verifier reads the operator's prior rulings (lkml-prior-rulings.py's
# prior-rulings.md) and lists a finding already ruled on under its own
# section instead of raising it as a B or Q item again. The section sits
# before the trailers, which must stay the last lines of the body.
# shellcheck disable=SC2016  # literal backticks in the needle
has "$personas_dir/ens-verifier.md" 'The operator'"'"'s prior rulings are the attachment `prior-rulings.md`' \
    "ens-verifier.md reads prior-rulings.md"
has "$personas_dir/ens-verifier.md" "5. Check each blocking finding and each question against the prior" \
    "ens-verifier.md has the prior-rulings step"
has_flat "$personas_dir/ens-verifier.md" "When you are unsure whether a ruling covers a finding, it does not." \
    "ens-verifier.md's step 5 fails toward raising the finding"
# A ruling whose reason expects a later push to fix it covers nothing once
# a later head still fails; and an unusable attachment means no rulings.
has_flat "$personas_dir/ens-verifier.md" 'A reason that expects this pull request to change ("the author fixes this in the next push", "v5 will handle it") covers nothing once a later head still has the failure: raise it as usual, name the ruling, and say the expected fix has not landed.' \
    "ens-verifier.md's step 5 lets a fix-expected ruling lapse on a later head"
has_flat "$personas_dir/ens-verifier.md" "If it is empty or is not a list of rulings, treat it the same way and say so in the digest's first line." \
    "ens-verifier.md treats an empty or unusable prior-rulings.md as no rulings"
order="$(awk '/^## Dropped \(not defects\)$/{print "dropped"} /^## Already ruled$/{print "ruled"} /^Digest-Blocking: </{print "trailer"}' "$personas_dir/ens-verifier.md" | paste -sd' ')"
if [[ "$order" == "dropped ruled trailer" ]]; then
    ok "ens-verifier.md's template puts Already ruled after Dropped, before the trailers"
else
    no "ens-verifier.md's template puts Already ruled after Dropped, before the trailers" "got '$order'"
fi
# shellcheck disable=SC2016  # literal backticks in the needle
has_flat "$personas_dir/ens-cxr.md" 'Run `codex --dangerously-bypass-approvals-and-sandbox review --base ensemble-base`' \
    "ens-cxr.md runs the nested codex review without codex's own sandbox"

has "$ci_md" '.agents/ci/run-tests' \
    "ci.md names the .agents/ci/run-tests entrypoint"
has "$ci_md" 'executable' \
    "ci.md requires the entrypoint to be executable"
has "$ci_md" 'repo root' \
    "ci.md runs the entrypoint from the repo root"
has "$ci_md" 'ls tests/*-test.sh' \
    "ci.md keeps the tests/*-test.sh fallback"
has "$ci_md" 'exit code' \
    "ci.md's contract path records the exit code"
has "$ci_md" 'non-zero' \
    "ci.md states a non-zero exit is not green"

# Only the seat that executes anything may grow the contract; the other
# eight personas must not pick it up.
mentioners=""
for f in "$texts_dir"/*.md; do
    if grep -qF '.agents/ci/run-tests' "$f"; then
        mentioners+=" $(basename "$f" .md)"
    fi
done
if [[ "$mentioners" == " ci" ]]; then
    ok "only ci.md mentions .agents/ci/run-tests"
else
    no "only ci.md mentions .agents/ci/run-tests" "mentioned in:$mentioners"
fi

# The reply-format section is a hard contract with the router, not
# advice: a malformed stanza is discarded wholesale and the seat
# respawned, so every persona carries the same salient section. The
# suite compares the sections against each other rather than trusting
# one file to be right.
extract_reply_format() {
    awk '/^## Reply format$/{ f = 1; print; next }
         f && /^## / { exit }
         f { print }' "$1"
}

count=0
baseline=""
baseline_name=""
for f in "$texts_dir"/*.md; do
    name="$(basename "$f" .md)"
    count=$(( count + 1 ))
    section="$(extract_reply_format "$f")"
    if [[ -z "$section" ]]; then
        no "$name carries the Reply format section" "no '## Reply format' heading"
        continue
    fi
    # pr-author is the one seat whose stanza may carry Version:, so its
    # section is the shared text plus a documented extension, checked
    # against the baseline after the loop rather than byte-compared here.
    if [[ "$name" == "pr-author" ]]; then
        pr_author_reply_format="$section"
        continue
    fi
    if [[ -z "$baseline" ]]; then
        baseline="$section"
        baseline_name="$name"
        ok "$name carries the Reply format section"
        continue
    fi
    if [[ "$section" == "$baseline" ]]; then
        ok "$name's Reply format section matches $baseline_name's"
    else
        no "$name's Reply format section matches $baseline_name's" "section text diverges"
    fi
done
if (( count == 17 )); then
    ok "fleet/personas holds exactly seventeen personas"
else
    no "fleet/personas holds exactly seventeen personas" "found $count"
fi
if [[ -n "$baseline" && -n "${pr_author_reply_format:-}" ]]; then
    if [[ "$pr_author_reply_format" == "$baseline"* ]]; then
        ok "pr-author's Reply format section is the shared section plus an extension"
    else
        no "pr-author's Reply format section is the shared section plus an extension" "shared text diverges"
    fi
    ext="${pr_author_reply_format#"$baseline"}"
    # shellcheck disable=SC2016  # literal backticks in the needle
    if grep -qF 'legal for this seat alone: `Version: <n>`' <<<"$ext"; then
        ok "pr-author's Reply format extension documents Version: as legal for this seat alone"
    else
        no "pr-author's Reply format extension documents Version: as legal for this seat alone"
    fi
    # No other persona may document Version: as a legal key.
    others=""
    for f in "$texts_dir"/*.md; do
        [[ "$(basename "$f" .md)" == "pr-author" ]] && continue
        if grep -qF 'Version: <n>' "$f"; then others+=" $(basename "$f" .md)"; fi
    done
    if [[ -z "$others" ]]; then
        ok "no persona but pr-author documents a Version: stanza key"
    else
        no "no persona but pr-author documents a Version: stanza key" "found in:$others"
    fi
else
    no "pr-author's Reply format section is the shared section plus an extension" "missing baseline or pr-author section"
fi
if [[ -n "$baseline" ]]; then
    if grep -q 'Reply-To-Id:' <<<"$baseline" && ! grep -q 'In-Reply-To:' <<<"$baseline"; then
        ok "Reply format section names Reply-To-Id and no In-Reply-To"
    else
        no "Reply format section names Reply-To-Id and no In-Reply-To"
    fi
    # @localhost is the dialect the router cannot parse; a persona that
    # shows it as an example primes the seats to write it.
    if ! grep -rqF '@localhost' "$texts_dir"; then
        ok "no persona file contains @localhost"
    else
        no "no persona file contains @localhost" "found '@localhost' in fleet/personas/"
    fi
fi

# Every reply delivered to a seat spawns a full session that re-reads
# and re-verifies before concluding "nothing to add" -- a terminal
# closing statement triggers a whole round of such wakes whose only
# possible outcome is silence. The triage section cuts that cost, so
# every persona must carry it, worded identically (the same reasoning
# as the Reply format pin above: a hard contract, compared against
# itself rather than trusted from one file).
extract_triage() {
    awk '/^## Triage the wake first$/{ f = 1; print; next }
         f && /^## / { exit }
         f { print }' "$1"
}

triage_baseline=""
triage_baseline_name=""
triage_baseline_set=0
for f in "$texts_dir"/*.md; do
    name="$(basename "$f" .md)"
    section="$(extract_triage "$f")"
    # pr-author replaces the generic triage with its own wake checklist
    # (pinned in its own block near the end of this file).
    if [[ "$name" == "pr-author" ]]; then
        if [[ -z "$section" ]]; then
            ok "pr-author.md does not carry the generic Triage the wake first section"
        else
            no "pr-author.md does not carry the generic Triage the wake first section" "found the heading"
        fi
        continue
    fi
    if (( ! triage_baseline_set )); then
        triage_baseline="$section"
        triage_baseline_name="$name"
        triage_baseline_set=1
        if [[ -n "$section" ]]; then
            ok "$name's Triage the wake first section is the comparison baseline"
        else
            no "$name's Triage the wake first section is the comparison baseline" "no '## Triage the wake first' heading"
        fi
        continue
    fi
    if [[ -n "$section" && "$section" == "$triage_baseline" ]]; then
        ok "$name's Triage the wake first section matches $triage_baseline_name's"
    else
        no "$name's Triage the wake first section matches $triage_baseline_name's" "section text diverges or missing"
    fi
done

# The shared Triage the wake first section's negative list names "a
# tag-only reply" without excluding blocking tags, so a bare NAK or
# Changes-requested addressed to the author would otherwise read as a
# no-reply wake. author.md's carve-out bullet is the fix, and it lives
# outside the byte-identical-pinned section above (in its own Rules
# list), so nothing else here would catch its removal.
has "$texts_dir/author.md" 'Your lane is the whole series' \
    "author.md's Rules list carries the whole-series carve-out"

# Triage (above) cuts the cost of a no-op REPLY after a seat is woken;
# it does nothing about the wake itself, which is the part that is
# paid for. A v3 panel flight measured the gap directly: one
# productive distiller wake next to three no-op wakes seats bought it
# by mirroring the kickoff's own Cc, plus a map sent To: @panel that
# spawned the whole panel before wave one's promised ordering had
# played out. The Addressing the distiller section is the fix, pinned
# the same way as Triage: present and byte-identical across the sixteen
# non-distiller personas, and absent from distiller.md, which carries
# the opposite-direction rule instead.
extract_addressing_distiller() {
    awk '/^## Addressing the distiller$/{ f = 1; print; next }
         f && /^## / { exit }
         f { print }' "$1"
}

addressing_baseline=""
addressing_baseline_name=""
addressing_baseline_set=0
addressing_count=0
for f in "$texts_dir"/*.md; do
    name="$(basename "$f" .md)"
    section="$(extract_addressing_distiller "$f")"
    if [[ "$name" == "distiller" ]]; then
        if [[ -z "$section" ]]; then
            ok "distiller.md does not carry the Addressing the distiller section"
        else
            no "distiller.md does not carry the Addressing the distiller section" "found '## Addressing the distiller' heading"
        fi
        continue
    fi
    if [[ -z "$section" ]]; then
        no "$name carries the Addressing the distiller section" "no '## Addressing the distiller' heading"
        continue
    fi
    addressing_count=$(( addressing_count + 1 ))
    if (( ! addressing_baseline_set )); then
        addressing_baseline="$section"
        addressing_baseline_name="$name"
        addressing_baseline_set=1
        ok "$name's Addressing the distiller section is the comparison baseline"
        continue
    fi
    if [[ "$section" == "$addressing_baseline" ]]; then
        ok "$name's Addressing the distiller section matches $addressing_baseline_name's"
    else
        no "$name's Addressing the distiller section matches $addressing_baseline_name's" "section text diverges"
    fi
done
if (( addressing_count == 16 )); then
    ok "Addressing the distiller section appears in exactly the sixteen non-distiller personas"
else
    no "Addressing the distiller section appears in exactly the sixteen non-distiller personas" "found in $addressing_count"
fi

# The byte-identity comparison above only proves the sixteen copies agree
# with each other -- it would pass just as green if all sixteen were
# edited to say nothing at once. Pin the load-bearing content itself,
# the same way the Reply format and Triage sections are backed by
# content assertions above, not just mutual comparison.
if [[ -n "$addressing_baseline" ]]; then
    if grep -qF 'only when your mail asks it a' <<<"$addressing_baseline"; then
        ok "Addressing the distiller section requires a concrete question before addressing it"
    else
        no "Addressing the distiller section requires a concrete question before addressing it"
    fi
    if grep -qF 'Do not mirror the kickoff' <<<"$addressing_baseline"; then
        ok "Addressing the distiller section forbids mirroring the kickoff's own Cc"
    else
        no "Addressing the distiller section forbids mirroring the kickoff's own Cc"
    fi
    if grep -qF 'reply-all' <<<"$addressing_baseline"; then
        ok "Addressing the distiller section names the reply-all default hazard"
    else
        no "Addressing the distiller section names the reply-all default hazard"
    fi
    # The explicit To: rule must describe reply-all's real recipient
    # set (parent's From + To + Cc, not just To:/Cc:) and tell seats to
    # subtract from it rather than reconstruct a fresh list -- a fresh
    # list built from the kickoff's visible To: silently drops the
    # author, who reaches a reply only via the kickoff's From:.
    # shellcheck disable=SC2016  # literal backtick in the needle
    if grep -qF '`From:`, `To:` and `Cc:` into yours' <<<"$addressing_baseline"; then
        ok "Addressing the distiller section's reply-all description includes From:"
    else
        no "Addressing the distiller section's reply-all description includes From:"
    fi
    if grep -qF 'reply-all set' <<<"$addressing_baseline" && grep -qF 'not a fresh list' <<<"$addressing_baseline"; then
        ok "Addressing the distiller section tells seats to subtract from reply-all, not rebuild it"
    else
        no "Addressing the distiller section tells seats to subtract from reply-all, not rebuild it"
    fi
    # The subtraction base must be each persona's OWN addressing rules,
    # not a hardcoded "the reply-all set": ci.md's Wave one section and
    # secretary.md's Addressing your reply section both already name a
    # To: that is not reply-all, and a rule that overrides either with
    # a reply-all-derived address silently defeats it (ci: the panel
    # never wakes; secretary: a one-reader summary wakes the whole
    # panel). See docs/ci-first-ordering.md for the wave-one contract.
    if grep -qF 'already have you addressing' <<<"$addressing_baseline"; then
        ok "Addressing the distiller section subtracts from each persona's own addressing, not a hardcoded reply-all"
    else
        no "Addressing the distiller section subtracts from each persona's own addressing, not a hardcoded reply-all"
    fi
    # The kickoff Cc'ing @distiller is a site convention (the template's
    # ${CC} is documented as "optional observers", fleet/kickoffs/*.md
    # never sets it), not a repo-wide guarantee -- so the fold-in clause
    # must be conditional on it, not asserted as always true.
    if grep -qF "If the cover Cc'd" <<<"$addressing_baseline"; then
        ok "Addressing the distiller section hedges the kickoff-Cc'd-distiller fold-in as conditional"
    else
        no "Addressing the distiller section hedges the kickoff-Cc'd-distiller fold-in as conditional"
    fi
fi

# distiller.md's own outbound rule: summaries and maps go To:
# @operator, never To:/Cc: the panel or a seat, except to answer a
# seat's direct question -- pin its load-bearing strings the same way
# ci.md's contract-path strings are pinned above. The heading and the
# prohibition itself are pinned too: the two has() checks that existed
# before this (To: @operator, the answer-the-asker-alone exception)
# would both still pass if the prohibition sentence were deleted.
extract_addressing_outbound() {
    awk '/^## Addressing your reply$/{ f = 1; print; next }
         f && /^## / { exit }
         f { print }' "$1"
}
if [[ -n "$(extract_addressing_outbound "$texts_dir/distiller.md")" ]]; then
    ok "distiller.md carries the Addressing your reply section"
else
    no "distiller.md carries the Addressing your reply section" "no '## Addressing your reply' heading"
fi
has "$texts_dir/distiller.md" 'To: @operator' \
    "distiller.md's Addressing your reply section names To: @operator"
has "$texts_dir/distiller.md" "seat's direct question" \
    "distiller.md's Addressing your reply section carries the answer-the-asker-alone exception"
# shellcheck disable=SC2016  # literal backtick in the needle
has "$texts_dir/distiller.md" 'never `To:` or `Cc:` the panel, a list, or any individual seat' \
    "distiller.md's Addressing your reply section forbids panel/list/seat addressing"
has "$texts_dir/distiller.md" 'reply-all' \
    "distiller.md's Addressing your reply section names the reply-all default hazard"

# Wake prompts are moving to trigger-only delivery (the fork-sandbox
# lane's half of this change), so a reply that only makes sense next to
# the rest of the thread is a reply a woken seat cannot act on. Every
# persona's Reply format section must carry the quote-reply instruction,
# worded once and reused verbatim -- pinned the same way as the section
# itself above, so this is redundant with that byte-identical check but
# still asserted directly per persona per the operator's own ask.
for f in "$texts_dir"/*.md; do
    name="$(basename "$f" .md)"
    has "$f" "Quote what you're answering" \
        "$name carries the quote-reply discipline"
done

# The message-per-patch rewrite of author.md's step 5 replaces the old
# single-body-inline instruction; the stable phrase below is the one
# this round introduced, and the old instruction's own wording must be
# gone, not just superseded further down the file.
has "$texts_dir/author.md" 'one message per patch' \
    "author.md instructs one message per patch"
if grep -qF 'paste each patch into the reply' "$texts_dir/author.md"; then
    no "author.md no longer instructs inlining the whole series into one reply"
else
    ok "author.md no longer instructs inlining the whole series into one reply"
fi

# The nine reviewer seats carry one byte-identical section on who hears
# their review and what verdict they cast. The panel protocol has no
# orchestrator: the author acts only once every Panel seat has replied on
# the current version, so a reviewer that does not reply -- or replies
# without a verdict -- stalls or falsely greens the round. Compared
# against each other AND pinned on content, for the same reason as the
# sections above.
extract_verdict_section() {
    awk '/^## Who hears your review, and your verdict$/{ f = 1; print; next }
         f && /^## / { exit }
         f { print }' "$1"
}
verdict_baseline=""
for name in $reviewers; do
    f="$texts_dir/$name.md"
    section="$(extract_verdict_section "$f")"
    if [[ -z "$section" ]]; then
        no "$name carries the verdict section" "no '## Who hears your review, and your verdict' heading"
        continue
    fi
    if [[ -z "$verdict_baseline" ]]; then
        verdict_baseline="$section"
        ok "$name carries the verdict section (comparison baseline)"
    elif [[ "$section" == "$verdict_baseline" ]]; then
        ok "$name's verdict section matches the baseline"
    else
        no "$name's verdict section matches the baseline" "section text diverges"
    fi
    # Placed right before Triage: the heading that follows it is Triage.
    next_heading="$(awk '/^## Who hears your review, and your verdict$/{ f = 1; next }
                         f && /^## / { print; exit }' "$f")"
    if [[ "$next_heading" == "## Triage the wake first" ]]; then
        ok "$name's verdict section sits right before Triage the wake first"
    else
        no "$name's verdict section sits right before Triage the wake first" "next heading: '$next_heading'"
    fi
done
for name in ci author distiller secretary pr-author ens-ccr ens-cxr ens-verifier; do
    if [[ -z "$(extract_verdict_section "$texts_dir/$name.md")" ]]; then
        ok "$name.md does not carry the reviewer verdict section"
    else
        no "$name.md does not carry the reviewer verdict section" "found the heading"
    fi
done
if [[ -n "$verdict_baseline" ]]; then
    # The section is flattened to one line so a needle may span a wrap.
    flat="$(tr '\n' ' ' <<<"$verdict_baseline" | sed 's/  */ /g')"
    # shellcheck disable=SC2016  # literal backticks in the needles
    for needle in \
        '`Author:`' \
        '`To:` the Author' \
        'Never rely on reply-all' \
        'One exception to that Cc rule: your verdict reply' \
        '`Cc:` the seat on the root'"'"'s `Secretary:` line, when the root names one' \
        'Nothing else about whom you address changes' \
        '`X-Review-Target`' \
        '`git rev-parse HEAD`' \
        'LAST non-empty line' \
        '`Reviewed-by: <your' \
        '`Acked-by: <your' \
        '`Tested-by: <your' \
        '`Changes-requested`' \
        '`Question`' \
        '`NAK`' \
        'Having nothing to add is' \
        '`@operator`' \
        'FIRST non-empty line' \
        '`X-Lkml-Question-Timeout' \
        'leaves you owing a verdict' \
        'does not carry forward' \
        'against the code at the new version' \
        'every reply you post carries exactly one verdict' \
        'with a rebuttal' \
        'Hold only with a concrete failure scenario' \
        'If you cannot name one, withdraw' \
        'goes to `@core` for a ruling' \
        '`Overrule: <id of your message>`'
    do
        if grep -qF -- "$needle" <<<"$flat"; then
            ok "verdict section pins: $needle"
        else
            no "verdict section pins: $needle" "not found"
        fi
    done
fi

# secretary: the terminal message of a panel thread. Its Panel-* trailer
# lines are a machine contract read by a separate parser, so spelling and
# order are pinned exactly, and the summary goes to @operator alone.
sec="$texts_dir/secretary.md"
# shellcheck disable=SC2016  # literal backticks in the needle
has_flat "$sec" 'a `Question` on a message that is `To:` or `Cc:` `@operator`, given beside a non-blocking trailer' \
    "secretary.md leaves an operator question beside a verdict to the gate"
has_flat "$texts_dir/tests.md" 'CI not having reported is not' \
    "tests.md does not let pending CI shape its verdict"
# A seat once blocked a one-line permission fix for lacking a test that
# would fail if someone reverted the line: true of every line.
has_flat "$texts_dir/tests.md" '"Someone could revert this line" is not one' \
    "tests.md does not count a deliberate revert as a bug a test must catch"
# The rebuttal sidebar and its tie-break: the author argues a block in a
# reply to the seat (no version), a held block goes to @core, @core's own
# to @operator, and a ruling is a machine-read `Overrule: <id>` line.
# shellcheck disable=SC2016  # literal backticks in the needles
{
pa="$texts_dir/pr-author.md"
has_flat "$pa" '## Arguing a block' "pr-author.md has the Arguing a block section"
has_flat "$pa" 'Arguing is part of the job' "pr-author.md says arguing is expected"
has_flat "$pa" 'Challenge any block that does not name a concrete failure' "pr-author.md challenges a block with no concrete failure"
has_flat "$pa" 'a deliberate revert is not a bug a test must catch' "pr-author.md names the revert-pinning test as arguable"
has_flat "$pa" 'run **Arguing a block** (below) and do not re-roll' "pr-author.md decides a dispute before a re-roll"
has_flat "$pa" 'with no `Version:` key' "pr-author.md's rebuttal is not a version"
has_flat "$pa" 'It is not a version and costs nothing against Version-Limit' "pr-author.md's rebuttal costs no version"
has_flat "$pa" 'there is one exchange per block' "pr-author.md argues each block once"
has_flat "$pa" '`To: @core` alone. `@core` rules as maintainer' "pr-author.md takes a held block to @core"
has_flat "$pa" '`To: @operator` alone, with `Question` as the last non-empty line' "pr-author.md takes @core's own block to @operator as a Question"
has_flat "$pa" 'Never ask the Secretary for a verdict while one is open' "pr-author.md never asks the Secretary while a dispute is open"
has_flat "$pa" 'carries `Overrule: <that verdict'"'"'s message id>` alone on its line at the left margin' "pr-author.md reads an Overrule line as a ruling"
has_flat "$pa" 'only `@operator` can overrule `@core`' "pr-author.md: only the operator overrules @core"
has_flat "$pa" 'upholds the block: comply' "pr-author.md complies with an upheld block"
# A series that only folds by hand converges with nothing anyone can apply,
# and no seat wakes on a closed panel: the author proves the fold before the
# cover, and an operator's request reopens a converged panel.
has_flat "$pa" 'run `git rebase -i --autosquash --rebase-merges <frozen head>` with `GIT_SEQUENCE_EDITOR=true`. It must finish without stopping' "pr-author.md proves the series folds before the cover"
has_flat "$pa" 'end on your branch'"'"'s tree' "pr-author.md checks the folded tree"
has_flat "$pa" 'Never post a version that comes with instructions for folding it by hand' "pr-author.md never hands the human a fold recipe"
has_flat "$pa" 'a message From `@operator` To you, written after that request or summary, that asks for a new version' "pr-author.md re-rolls a converged panel on the operator's request"
has_flat "$pa" 'post version N+1, even at Version-Limit' "pr-author.md: the operator's re-roll is not held by Version-Limit"
co="$texts_dir/core.md"
has_flat "$co" 'A smaller roster leaves lanes with no seat' "core.md names the lanes a smaller roster leaves empty"
has_flat "$co" 'no seat on the `Panel:` line owns it, it is yours, at the bar its own seat would hold' "core.md takes an unseated lane at its own seat's bar"
has_flat "$co" '## First pass: hunt the bugs' "core.md has the mandatory bug-hunt first pass"
has_flat "$co" 'at high effort, and finish it before you write anything else' "core.md runs the hunt first, at high effort"
has_flat "$co" 'run it at `high`' "core.md uses the built-in /code-review at high when it has one"
has_flat "$co" 'it must not post anything' "core.md keeps /code-review from posting"
has_flat "$co" '**List every behaviour change**' "core.md enumerates every behaviour change"
has_flat "$co" 'only separators (`,` or `,,`), repeated keys, missing' "core.md pushes blank, separator-only and repeated inputs"
has_flat "$co" 'the rows written, what is billed, logged or sent' "core.md follows inputs to side effects"
has_flat "$co" 'Take the input forms from the definition of what the code reads, not from the examples in its tests' "core.md takes the input forms from the format's definition"
has_flat "$co" 'A form the format allows that no test and no probe of yours ran is unchecked' "core.md counts an unprobed form as unchecked"
has_flat "$co" '**Follow each thing the change produces to its reader.**' "core.md follows what the change produces to its reader"
has_flat "$co" 'name what reads it next, open that reader, and read it with the new value in hand' "core.md opens the reader of each produced value"
has_flat "$co" 'ask what the next stage checks' "core.md asks what the stage after the evidence checks"
has_flat "$co" '**Run it against state it did not create.**' "core.md runs the change against state it did not create"
has_flat "$co" 'The second attempt, with what the failed first one left behind' "core.md follows the second attempt"
has_flat "$co" 'every action that can move it, not only the one the change has in mind' "core.md asks what else moves a status the code gave up on"
has_flat "$co" 'The reverse of every add' "core.md asks for the reverse of every add"
has_flat "$co" '**Verify each finding before you report it**' "core.md verifies before reporting"
has_flat "$co" '**Do the arithmetic on every limit.**' "core.md does the arithmetic on every limit"
has_flat "$co" 'multiply the largest unit of work by the worst cost per item and set it against the limit' "core.md multiplies the worst case against the limit"
has_flat "$co" 'whether the limit is checked inside the unit of work or only between units' "core.md asks where a limit is checked"
has_flat "$co" 'Hold a clearance to the same standard' "core.md verifies a clearance like a finding"
has_flat "$co" 'the function read from its first line, not from the line that fits the trace you expect' "core.md reads a cleared function from its first line"
has_flat "$co" 'a probe you saw reach the branch in question' "core.md counts a probe only when it reached the branch"
has_flat "$co" 'A clearance you cannot back that way is "not checked"' "core.md reports an unbacked clearance as not checked"
has_flat "$co" '**Name the siblings the diff left alone.**' "core.md names the sibling paths of every change"
has_flat "$co" 'try its siblings through every consumer of that value' "core.md tries the sibling classes of a bad input"
has_flat "$co" 'say in a line why it is safe, or show it fails' "core.md settles each sibling"
has_flat "$co" 'The sibling list goes in too, the safe ones included' "core.md reports the safe siblings too"
has_flat "$co" '**Interleave it with what else is in flight.**' "core.md interleaves the change with concurrent work"
has_flat "$co" 'each kind against every other and against itself, in both commit orders' "core.md fills in every pair of operations, in both orders"
has_flat "$co" 'List every read of the value the decision rests on' "core.md lists every read of the value a decision rests on"
has_flat "$co" 'Search the tree for the writers, not the diff' "core.md finds the writers outside the diff"
has_flat "$co" 'so is a path the description lists as a known gap' "core.md puts a known-gap path in the table of pairs"
has_flat "$co" 'A lock that one kind of operation skips orders nothing' "core.md does not count a lock some operations skip"
has_flat "$co" 'A fix narrowed after it was verified' "core.md treats a narrowed fix as a new change"
has_flat "$co" 'A clean hunt is a result' "core.md reports a clean hunt"
has_flat "$co" 'Check every number the description quotes against the evidence beside it' "core.md checks the description's numbers"
has_flat "$texts_dir/architecture.md" '**Siblings the diff left alone.**' "architecture.md names the sibling paths of a change"
has_flat "$texts_dir/architecture.md" 'the siblings are every other read and every other write of the value the lock protects, found by searching the tree' "architecture.md counts the readers and writers a lock leaves out as siblings"
has_flat "$co" '## Ruling on a dispute' "core.md has the ruling duty"
has_flat "$co" 'Rule on the merits' "core.md rules on the merits"
has_flat "$co" 'Put `Overrule: <message id>` alone on its line at the left margin' "core.md writes the machine-read Overrule line"
has_flat "$co" 'name the seat'"'"'s newest blocking reply' "core.md names the newest blocking message"
has_flat "$co" 'A dispute about your own block is not yours to rule' "core.md does not rule on its own block"
has_flat "$sec" '**Disputes**' "secretary.md has a Disputes section"
has_flat "$sec" 'A dispute is not a defect' "secretary.md does not list a dispute as a defect"
has_flat "$sec" 'belongs here only once a ruling upheld it' "secretary.md lists a disputed point as a defect only when upheld"
has_flat "$sec" 'A blocking verdict is overruled, and counts as non-blocking' "secretary.md counts an overruled block as non-blocking"
has_flat "$sec" 'or a block that was overruled' "secretary.md leaves an overruled block out of the findings"
has_flat "$sec" '**Unowned points**' "secretary.md has an Unowned points section"
has_flat "$sec" 'Calling a point decided, or someone else'"'"'s, is not a ruling' "secretary.md does not count a hand-off or a decided label as a ruling"
has_flat "$sec" 'A point under "Unowned points" did not stand: it stays a finding' "secretary.md keeps an unowned point in the findings"
has_flat "$protocol_file" 'A point is closed when the failure it named can no longer happen, not when the change you asked for is there' "protocol-reviewer.md closes a point on its failure, not on the fix"
has_flat "$protocol_file" 'Ask again the question that found it, of the whole class this time' "protocol-reviewer.md re-asks the question across the class"
has_flat "$protocol_file" 'show that the reason given rules that scenario out' "protocol-reviewer.md holds a set-aside point to its failure scenario"
has_flat "$protocol_file" 'A reason that is true and answers a nearby question leaves the point open' "protocol-reviewer.md does not close a point on a nearby answer"
has_flat "$protocol_file" 'When that verdict is `Changes-requested` or `NAK`, put one more line directly above it' "protocol-reviewer.md puts Fix-Size above a blocking verdict, not after it"
has_flat "$protocol_file" '`Fix-Size: xs`, `Fix-Size: s`, `Fix-Size: m` or `Fix-Size: l`' "protocol-reviewer.md names the four sizes"
has_flat "$protocol_file" 'Size the change, not the defect' "protocol-reviewer.md sizes the fix, not the severity"
has_flat "$protocol_file" 'a blocking verdict without the line is read as `m`' "protocol-reviewer.md says an unsized block is read as m"
has_flat "$protocol_file" 'An advisory seat leaves the line out' "protocol-reviewer.md keeps advisory seats from sizing the fix"
has_flat "$protocol_file" 'A `Question` takes no size' "protocol-reviewer.md gives a Question no size"
# The sub-panel digest lives in one clearly conditional section, so a
# main panel's secretary reads nothing new.
has "$sec" '## On a sub-panel thread: a root carrying X-Lkml-Parent-Thread' \
    "secretary.md keeps the sub-panel digest in its own conditional section"
sec_sub="$(sed -n '/^## On a sub-panel thread/,/^## /p' "$sec")"
for needle in 'On every other thread, ignore this section' 'deduplicated across seats' \
              "not from the seat's trailer" 'Digest-Blocking: <N>' 'reproduced' \
              'docs/cluster-panel.md' 'You write exactly one message on a sub-panel'; do
    if tr '\n' ' ' <<<"$sec_sub" | sed 's/  */ /g' | grep -F -- "$needle" >/dev/null; then
        ok "secretary.md's sub-panel section: $needle"
    else
        no "secretary.md's sub-panel section: $needle" "not found"
    fi
done
check "secretary.md names X-Lkml-Parent-Thread only in the sub-panel section" \
    "$(grep -c 'X-Lkml-Parent-Thread' <<<"$sec_sub")" "$(grep -c 'X-Lkml-Parent-Thread' "$sec")"
}
has_flat "$texts_dir/tests.md" 'wants a comment saying why it has that value, not a test restating it' \
    "tests.md asks for a comment, not a test, on a setting that fails loudly"
has_flat "$texts_dir/tests.md" 'Run it on a real sample of that input and quote what it returns' \
    "tests.md runs a reused helper on a real sample of its new input"
has_flat "$texts_dir/docs.md" 'search the whole tree for where else it is written down' \
    "docs.md searches the tree for every place a changed fact is stated"
has_flat "$texts_dir/docs.md" 'Check a documented step by doing it against the code' \
    "docs.md walks a documented step against the code"
has_flat "$texts_dir/docs.md" 'Check each qualifier as well as the main clause' \
    "docs.md checks the qualifiers of a sentence"
has_flat "$texts_dir/tests.md" 'A fixture that states the outside world' \
    "tests.md names the fixture that encodes an external assumption"
has_flat "$texts_dir/tests.md" 'Say that the assumption is unverified against real data, and what one real sample would settle' \
    "tests.md reports an external assumption as unverified"
has_flat "$texts_dir/tests.md" 'The forms the code says it accepts, counted against the forms exercised' \
    "tests.md counts the named forms against the exercised ones"
has_flat "$texts_dir/tests.md" 'A race test covers the pairs it runs' \
    "tests.md counts the interleaved pairs against a concurrency claim"
has_flat "$texts_dir/tests.md" 'Each pair nobody ran is a gap with a name' \
    "tests.md names each pair of operations no test interleaves"
has_flat "$texts_dir/tests.md" 'Say how many are named and how many a test or your own probe ran' \
    "tests.md reports the count of named and exercised forms"
has_flat "$texts_dir/tests.md" 'so it is yours under any suite source' \
    "tests.md keeps the new-input probe under the CI suite source"
extract_closing() {
    awk '/^## Closing the panel$/{ f = 1; print; next }
         f && /^## / { exit }
         f { print }' "$1"
}
closing="$(extract_closing "$sec")"
if [[ -n "$closing" ]]; then
    ok "secretary.md carries the Closing the panel section"
else
    no "secretary.md carries the Closing the panel section" "no '## Closing the panel' heading"
fi
panel_lines="$(grep -E '^ +Panel-[A-Za-z]+: ' <<<"$closing" | sed 's/^ *//')"
expected_panel_lines='Panel-Version: <N>
Panel-Status: CONVERGED
Panel-Verdict: SIGNED-OFF'
if [[ "$panel_lines" == "$expected_panel_lines" ]]; then
    ok "secretary.md shows the three Panel-* lines, in order"
else
    no "secretary.md shows the three Panel-* lines, in order" "got: $panel_lines"
fi
has "$sec" 'To: @operator' \
    "secretary.md addresses its summary To: @operator"
if grep -qF 'whoever invoked you' "$sec"; then
    no "secretary.md no longer addresses whoever invoked it" "old wording still present"
else
    ok "secretary.md no longer addresses whoever invoked it"
fi
# shellcheck disable=SC2016  # literal backticks in the needles
{
has "$sec" '`Panel-Status` is `CONVERGED` only when every' \
    "secretary.md ties CONVERGED to every Panel seat's non-blocking verdict"
has "$sec" 'NO `Panel-Verdict:` line at all' \
    "secretary.md writes no Panel-Verdict line unless converged"
has "$sec" '`IN-PROGRESS`' \
    "secretary.md names Panel-Status IN-PROGRESS"
has "$sec" 'is the `Frozen-Head:` line of the Author'"'"'s cover that' \
    "secretary.md takes the frozen head from the Author's cover for vN"
has "$sec" 'else the one on the' \
    "secretary.md falls back to the thread root's frozen head"
has "$sec" '`SIGNED-OFF` when vN'"'"'s `X-Review-Target` sha equals' \
    "secretary.md signs off only a vN whose target is the frozen head"
has "$sec" '`RESPIN` otherwise' \
    "secretary.md respins a vN whose target is above the frozen head"
has "$sec" '`Suite-Run: <N> passed, 0 failed` with N ≥ 1' \
    "secretary.md counts a suite seat only with a clean Suite-Run on its verdict reply"
has "$sec" 'report the panel `Panel-Status: IN-PROGRESS`, and say in one line which' \
    "secretary.md reports IN-PROGRESS for a suite seat without a clean run"
has "$sec" 'verify it from the thread yourself' \
    "secretary.md verifies verdicts from the thread, not the Author's summary"
# The wake gate wakes the secretary on the reviewer's verdict that settles
# the panel, with no request from the Author; the persona must close the
# panel on it, take N from the thread, and still verify for itself.
has_flat "$sec" 'or a reviewer'"'"'s verdict reply wakes you with the panel complete' \
    "secretary.md closes the panel on a reviewer's verdict wake"
has_flat "$sec" 'That is not a courtesy Cc' \
    "secretary.md does not triage the verdict Cc away as a courtesy Cc"
has_flat "$sec" 'N is the current version: the highest `X-Version` on the thread' \
    "secretary.md takes N from the thread on a reviewer's verdict wake"
has_flat "$sec" 'nor the gate'"'"'s for having woken you' \
    "secretary.md verifies the panel rather than trust the gate"
has "$sec" 'last in the body' \
    "secretary.md makes the Panel-* lines last in the body"
}

# pr-author: the fleet's in-cluster PR author. Its wake checklist IS the
# round protocol (no orchestrator drives the rounds), so the strings
# that carry the protocol are pinned, not just the frontmatter.
pra="$texts_dir/pr-author.md"
pra_fm="$(awk 'NR == 1 && /^---$/ { f = 1; next } f && /^---$/ { exit } f { print }' "$pra")"

# Sub-panel digests: advice from reviewers off this panel, never a verdict,
# answered in the next cover's ## Sub-panel section or, after convergence,
# by one decline To: the relay.
# shellcheck disable=SC2016  # literal backticks in the needles
for needle in '## Sub-panel digests' '`X-Lkml-Sub-Panel: <child' '`X-Lkml-Digest-Of: <digest' \
              'an attachment named `sub-panel-digest.md`' 'never counts toward convergence, and is never waited for' \
              'never send its sender a rebuttal' 'taken (naming the commit) or declined (a one-line reason)' \
              'If you agree with any of its findings, post a version instead of asking the Secretary' \
              'A digest after the panel converged.' '`To:` the digest'"'"'s sender only' \
              'Change nothing else' '- `## Sub-panel`, when an unanswered sub-panel digest' \
              'or a later request of yours `To:` the Secretary declines its findings' \
              'whose trailer reads `Panel-Version: N` and `Panel-Status: CONVERGED`'; do
    has_flat "$pra" "$needle" "pr-author.md sub-panel digests: $needle"
done

# The CI suite source (X-Lkml-Suite-Source: ci): the project's suite is CI's
# to run, so the tests seat and the author stop running it, and the
# secretary reports CI's result on the frozen head in place of Suite-Run.
# shellcheck disable=SC2016  # literal backticks in the needles
ci_source_pins() {
local tst="$texts_dir/tests.md"
has_flat "$tst" '## The suite' "tests.md has the suite section"
has_flat "$tst" '`X-Lkml-Suite-Source: ci`' "tests.md names the opt-in header"
has_flat "$tst" "never run the project's full suite" "tests.md never runs the full suite under ci"
has_flat "$tst" '`X-Lkml-CI-Status`' "tests.md reads the CI status header"
has_flat "$tst" '`X-Lkml-CI-Head`' "tests.md matches the CI head to the frozen head"
has_flat "$tst" 'the address the thread root'"'"'s `X-Lkml-CI-From` names, else `@operator`' "tests.md trusts CI mail only From the root's trusted CI sender"
has_flat "$pra" 'the address the root'"'"'s `X-Lkml-CI-From` names, else `@operator`' "pr-author.md quotes CI mail only From the root's trusted CI sender"
has_flat "$sec" 'the address the root'"'"'s `X-Lkml-CI-From` names, else `@operator`' "secretary.md reports CI mail only From the root's trusted CI sender"
has_flat "$tst" "you do not re-run the project's tests, whole or in part" "tests.md re-runs no project tests under ci"
has_flat "$tst" 'the way the kickoff'"'"'s "Verifying it yourself" says' "tests.md sends the seat to verify by hand"
has_flat "$tst" 'a new test run against the code without the change' "tests.md keeps the fails-without-the-change check"
has_flat "$tst" 'Write no `Suite-Run:` line' "tests.md writes no Suite-Run line under ci"
has_flat "$pra" 'unless the thread root carries `X-Lkml-Suite-Source: ci`' "pr-author.md exempts the re-roll's suite run under ci"
has_flat "$pra" 'do not run the full suite' "pr-author.md does not run the full suite under ci"
has_flat "$pra" 'not CI-tested' "pr-author.md says its own commits are not CI-tested"
has_flat "$pra" 'as `ran: <result>` or `NOT RUN: <what it needs>`' "pr-author.md lists each added or changed test as ran or NOT RUN"
has_flat "$sec" 'repeat each `NOT RUN:` line from the `## Testing` section of the cover that posted vN' "secretary.md repeats the cover's NOT RUN tests beside the reference implementation"
has_flat "$pra" 'as in step 6 of the re-roll' "pr-author.md applies the same rule to the integration"
# A wake finished by a finalize step: the author leaves fixups for it, and
# the cover names the tip it describes. The first needle is the condition
# that keeps the rule inert on a seat with no such step.
has_flat "$pra" 'If your instructions say a finalize step runs after the last leg, stop at the `--fixup` commits' "pr-author.md leaves folding to a finalize step only when told one runs"
has_flat "$pra" 'Do not rebase, amend or otherwise rewrite any commit that existed when you started' "pr-author.md does not rewrite history ahead of a finalize step"
has_flat "$pra" 'aim every `fixup!` at one of your own commits above the frozen head' "pr-author.md aims fixups above the frozen head"
has_flat "$pra" '`Described-Tip: <sha>` alone on its line' "pr-author.md's cover names the tip it describes"
has_flat "$pra" 'a stale cover is not posted' "pr-author.md says a stale cover is not posted"
has_flat "$pra" 'Name a commit by its subject line, not its sha' "pr-author.md's changelog names commits by subject"
has_flat "$pra" '`Described-Tip: <H>` alone on its line' "pr-author.md's integration cover names the tip it describes"
brief="$prompts_dir/author-review-brief.md"
check "author-review-brief.md opens with the separating blank line" "" "$(head -n 1 "$brief" 2>/dev/null)"
has_flat "$brief" 'Start from the blocking verdicts on the previous version' "author-review-brief.md starts from the blocking verdicts"
has_flat "$brief" 'break the fix, watch the test go red, and restore it' "author-review-brief.md makes each new test fail once"
has_flat "$brief" 'with no rebase and no amend' "author-review-brief.md keeps a fixing session from rewriting history"
has_flat "$brief" '`git rev-parse HEAD` equals the cover'"'"'s `Described-Tip:`' "author-review-brief.md checks the cover names the tip before approving"
has_flat "$sec" 'If the root carries `X-Lkml-Suite-Source: ci`' "secretary.md has a CI branch"
has_flat "$sec" 'no seat owes a `Suite-Run:` line' "secretary.md requires no Suite-Run line under ci"
has_flat "$sec" 'whose `X-Lkml-CI-Head` sha' "secretary.md matches the CI head sha"
has_flat "$sec" "in place of the seats' Suite-Run lines" "secretary.md reports CI in place of Suite-Run lines"
has_flat "$sec" 'CI'"'"'s status does not change `Panel-Status`' "secretary.md leaves CI blocking to the gate"
}
ci_source_pins

if grep -qE '^description: .+' <<<"$pra_fm"; then
    ok "pr-author.md frontmatter has a description"
else
    no "pr-author.md frontmatter has a description"
fi
if $have_fork_sandbox; then
    pra_resolved="$(fork-sandbox fleet resolve pr-author 2>&1)"
    if [[ "$(sed -n '1p' <<<"$pra_resolved")" == "claude" && "$(sed -n '2p' <<<"$pra_resolved")" == "opus" ]]; then
        ok "pr-author resolves harness=claude model=opus"
    else
        no "pr-author resolves harness=claude model=opus" "$pra_resolved"
    fi
fi
# backend and review-target are fleet.yaml-only; the real parser refuses
# them in frontmatter, and the persona must not try.
if grep -qE '^(backend|review-target):' <<<"$pra_fm"; then
    no "pr-author.md frontmatter carries no fleet.yaml-only keys" "found backend: or review-target:"
else
    ok "pr-author.md frontmatter carries no fleet.yaml-only keys"
fi
has "$pra" '## The wake checklist' \
    "pr-author.md carries the wake checklist section"
has "$pra" 'Frozen-Head:' \
    "pr-author.md reads the frozen head from the root's Frozen-Head line"
has "$pra" 'X-Version' \
    "pr-author.md counts replies per version by X-Version"
has "$pra" 'write no reply file and end the' \
    "pr-author.md ends the wake with no reply until every Panel seat has replied"
# shellcheck disable=SC2016  # literal backticks in the needle
has "$pra" '`Version:` is N+1' \
    "pr-author.md documents the Version: N+1 cover"
has "$pra" 'per wake, on the cover only' \
    "pr-author.md allows one Version: per wake, on the cover only"
has "$pra" 'Post no per-patch messages' \
    "pr-author.md says no per-patch messages"
has "$pra" 'git range-diff' \
    "pr-author.md puts a range-diff in the cover's Since section"
has "$pra" 'GIT_SEQUENCE_EDITOR=true' \
    "pr-author.md re-rolls with autosquash"
has "$pra" 'Comment-only:' \
    "pr-author.md keeps the Comment-only trailer rule"
# The human author's push: the persona posts it, unchanged, as the next
# version. These strings are the protocol; lkml-panel-state.py's
# per-version frozen head reads the cover line the persona is told to write.
# shellcheck disable=SC2016  # literal backticks in the needles
{
has "$pra" '**frozen head is per version**' \
    "pr-author.md makes the frozen head per version"
has "$pra" 'cover that posted the current version N, else the `Frozen-Head:` line of the' \
    "pr-author.md takes the frozen head from its own cover for N, else the root's"
has "$pra" '3. **Has the human author pushed?**' \
    "pr-author.md has the Has the human author pushed? checklist step, before the every-seat test"
has "$pra" '4. **Has every Panel seat replied on N?**' \
    "pr-author.md keeps the every-seat test right after the push step"
has "$pra" '`X-Upstream-Head: <branch> <sha>` header is UNANSWERED unless a later' \
    "pr-author.md reads the newest X-Upstream-Head as unanswered until a later cover answers it"
has "$pra" 'carries `Frozen-Head: <that sha>`' \
    "pr-author.md ties an answered push to a cover's Frozen-Head line"
has_flat "$pra" 'Only the newest is the head you post; older ones are superseded as heads,' \
    "pr-author.md posts only the newest X-Upstream-Head"
has_flat "$pra" 'but not as obligations' \
    "pr-author.md keeps a superseded push's review obligations"
has_flat "$pra" 'every unanswered non-carry push mail since the last version you posted' \
    "pr-author.md unions the obligations of coalesced pushes"
has_flat "$pra" 'the union of their `X-Lkml-Recheck-Seats`' \
    "pr-author.md sends a coalesced recheck to the union of listed seats"
has_flat "$pra" 'seats those pushes listed, together' \
    "pr-author.md owes the union of recheck seats at step 4"
has_flat "$pra" 'the first 12 hex digits of the Message-ID of the upstream-moved mail that announced it, taken after its hyphens are removed' \
    "pr-author.md derives head-<12 hex> after removing the Message-ID's hyphens"
has "$pra" 'header shows as an `Upstream-Head: <branch> <sha>` line directly after' \
    "pr-author.md names the render's unquoted Upstream-Head line"
# fork-sandbox's --text view renders each X-* header as an unquoted line
# under its real name. The persona once told the author headers were
# readable when the view showed none, and an escalate went unseen.
has_flat "$pra" 'every `X-*` header shows under its real name as its own unquoted line after `Hops:`' \
    "pr-author.md says how the render shows X-* headers"
has_flat "$pra" 'an unquoted `X-Lkml-Push-Mode: <mode>` line among that mail'"'"'s header lines' \
    "pr-author.md names the rendered push-mode line"
has_flat "$pra" 'The mode is absent only when the mail shows no such line' \
    "pr-author.md treats the mode as absent only when no line shows"
if grep -qF 'may spell it `Lkml-Push-Mode`' "$pra"; then
    no "pr-author.md drops the guessed Lkml-Push-Mode spelling" "still present"
else ok "pr-author.md drops the guessed Lkml-Push-Mode spelling"; fi
has_flat "$texts_dir/secretary.md" 'each `X-*` header is its own unquoted line after `Hops:`' \
    "secretary.md says how the render shows X-* headers"
has "$pra" 'A push never aborts a round.' \
    "pr-author.md never lets a push abort a round"
has_flat "$pra" 'a seat your handoff lists under "Seats whose wake failed for good" owes no reply on N' \
    "pr-author.md integrates a push without a seat whose wake failed for good"
has_flat "$pra" 'Outside this test and step 4'"'"'s one exception, that list never counts as a reply' \
    "pr-author.md still waits for every seat before convergence"
# The wake gate's rule g wakes the author when a seat objects and every seat
# still waited on ran silent or failed for good. Step 4 used to end that
# wake too, so the block went unanswered and nothing woke the failed seat.
has_flat "$pra" 'when every owed seat with no reply on N is listed in your handoff under "Seats whose wake failed for good", and some seat'"'"'s reply on N blocks or asks a Question, do not end the wake' \
    "pr-author.md answers a block past a seat whose wake failed for good"
has_flat "$pra" 'count each listed seat as blocking, so you never ask the Secretary for a verdict past it' \
    "pr-author.md never asks the Secretary past a failed seat"
has_flat "$pra" 'A re-roll goes `To:` the whole roster, which wakes the listed seats again' \
    "pr-author.md says the re-roll wakes the failed seat again"
has_flat "$pra" 'which seats had no reply on vN because their wake failed' \
    "pr-author.md names the failed seats in the cover"
# A recheck version wakes only the seats it lists. A seat with no verdict to
# carry (its wake failed for good on a full version) was never woken again,
# and convergence waited on it for ever. The recheck cover must reach it.
has_flat "$pra" 'Post the integration cover `To:` those seats, and also `To:` every other Panel seat that has nothing to carry onto N+1' \
    "pr-author.md addresses a recheck cover to every seat with nothing to carry"
has_flat "$pra" 'A seat your handoff lists under "Seats whose wake failed for good" is the usual case.' \
    "pr-author.md names a seat whose wake failed for good as one with nothing to carry"
has_flat "$pra" 'Name each seat you added in the cover and say why it has nothing to carry.' \
    "pr-author.md says in the recheck cover which seats it added"
has_flat "$pra" 'the union of their `X-Lkml-Recheck-Seats`, plus every seat with nothing to carry onto it' \
    "pr-author.md adds seats with nothing to carry to coalesced rechecks too"
has_flat "$pra" 'then the seats those pushes listed, together, and every seat that had nothing to carry onto N by step 6' \
    "pr-author.md waits on a seat with nothing to carry in step 4"
has_flat "$pra" 'A seat that never answered a version that owed it a fresh verdict has nothing to carry past that version, however old its last verdict is.' \
    "pr-author.md carries no verdict past a version the seat never answered"
if tr '\n' ' ' < "$pra" | sed 's/  */ /g' | grep -F 'latest verdict on an earlier version carried forward' >/dev/null; then
    no "pr-author.md drops the carry-any-earlier-verdict rule" "still present"
else ok "pr-author.md drops the carry-any-earlier-verdict rule"; fi
has_flat "$texts_dir/secretary.md" 'A seat that never answered a version that owed it a fresh verdict has nothing to carry past that version' \
    "secretary.md carries no verdict past a version the seat never answered"
if tr '\n' ' ' < "$texts_dir/secretary.md" | sed 's/  */ /g' | grep -F 'else on its latest verdict on an earlier version, carried forward' >/dev/null; then
    no "secretary.md drops the carry-any-earlier-verdict rule" "still present"
else ok "secretary.md drops the carry-any-earlier-verdict rule"; fi
has "$pra" 'the local branch `upstream`' \
    "pr-author.md names the upstream branch as the pushed head"
has "$pra" 'so it existing does not mean the push is unanswered' \
    "pr-author.md decides answered from the thread, not from the upstream branch"
has "$pra" "## Integrating the human author's push" \
    "pr-author.md carries the integration section"
has "$pra" 'git merge-base --is-ancestor <c>' \
    "pr-author.md classifies by ancestry in H first"
has "$pra" 'Do not test the commit'"'"'s own diff against H' \
    "pr-author.md does not test an ancestor's own diff against H, which misreads a stack"
has "$pra" 'git diff --quiet <vN sha> upstream -- P' \
    "pr-author.md calls an ancestor taken when the human left its paths alone"
has "$pra" 'git diff --quiet <c> upstream -- P' \
    "pr-author.md calls an ancestor taken when H holds its paths as the commit left them"
has "$pra" '<vN frozen head> upstream -- P' \
    "pr-author.md calls an ancestor not taken when H holds its paths as before the panel"
has "$pra" 'else: **changed**' \
    "pr-author.md can report an ancestor as changed"
has "$pra" 'copy was reverted: **not' \
    "pr-author.md does not count a reverted patch-id match as taken"
has "$pra" '$(git merge-base <vN frozen head> upstream)..upstream' \
    "pr-author.md takes the patch-id range from the frozen head, not vN's sha"
has "$pra" 'git patch-id --stable' \
    "pr-author.md classifies by patch-id second"
has "$pra" 'apply --check -R' \
    "pr-author.md classifies by reverse-apply third"
has "$pra" 'squashing and rebasing make (a) and (b) miss' \
    "pr-author.md explains why patch-id alone is not enough"
has "$pra" '`git reset --hard upstream`' \
    "pr-author.md resets its branch to the pushed head"
has "$pra" 'reply `To: @operator` only, one short' \
    "pr-author.md replies to the operator alone when upstream is missing or differs"
has "$pra" 'which sha was expected and what was found' \
    "pr-author.md names the expected and found sha in that reply"
has "$pra" 'not taken by the human author; no reason given' \
    "pr-author.md uses the exact no-reason wording"
has "$pra" 'invent a reason, and never ask the human for one' \
    "pr-author.md never invents a reason nor asks for one"
has "$pra" '`--- lkml-integration begin ---`' \
    "pr-author.md reads the human's notes block by its begin line"
has "$pra" 'the root carries an `X-Lkml-Series` header, the' \
    "pr-author.md checks the notes block against the root's X-Lkml-Series"
has "$pra" 'end in the first 7 hex characters of the ROOT' \
    "pr-author.md falls back to the root frozen head without X-Lkml-Series"
has "$pra" '`Frozen-Head: <H>` alone on its line' \
    "pr-author.md's integration cover carries Frozen-Head: <H>"
has "$pra" 'Every cover you post carries this' \
    "pr-author.md puts a Frozen-Head line on every cover"
has "$pra" '## Integration of v<N>' \
    "pr-author.md's integration cover classifies each commit"
has "$pra" '## Decided' \
    "pr-author.md's integration cover has a Decided section"
has "$pra" 'A suggestion the human author did not take is decided.' \
    "pr-author.md treats a dropped suggestion as decided"
has_flat "$pra" 'A human-integration version counts toward Version-Limit.' \
    "pr-author.md counts human-integration versions against Version-Limit"
has_flat "$pra" 'The version count is N, the highest `X-Version` on the thread' \
    "pr-author.md counts every version, human pushes included, against Version-Limit"
has_flat "$pra" 'plus one for each push mail whose sha is no cover'"'"'s `Frozen-Head:`' \
    "pr-author.md counts carry pushes toward Version-Limit"
has_flat "$pra" 'is owed from the version that answers that escalate' \
    "pr-author.md owes an escalate's added seats only from the answering version"
has_flat "$pra" 'a push superseded by a newer one' \
    "pr-author.md counts superseded pushes toward Version-Limit"
has_flat "$sec" 'a fix only in the panel'"'"'s own commits above the frozen head does not retire it' \
    "secretary.md keeps a finding until the frozen head addresses it"
has_flat "$pra" 'A seat'"'"'s own reply carrying `X-Version: N` always wins' \
    "pr-author.md prefers a seat's own reply on N over a carried verdict"
for stale in 'The version count is 1 plus the number of' 'does not count toward Version-Limit'; do
    if tr '\n' ' ' < "$pra" | sed 's/  */ /g' | grep -F -- "$stale" >/dev/null; then
        no "pr-author.md dropped the old Version-Limit rule: $stale" "still present"
    else
        ok "pr-author.md dropped the old Version-Limit rule: $stale"
    fi
done
# Push modes (tier effort): one home, in pr-author.
# shellcheck disable=SC2016  # literal backticks in the needles
for needle in \
    '### Push modes' '`X-Lkml-Push-Mode`' '`X-Lkml-Recheck-Seats`' '`X-Lkml-Add-Seats`' \
    '`X-Lkml-Tier-Reason`' 'quick < standard < full' 'treated as absent' \
    'which seats were added and why' "verdicts carry forward" \
    '`git range-diff head-<prev 12 hex>...head-<this 12 hex>`' '`review-v1`' \
    'A blocking verdict carries as blocking.' 'cannot be confirmed' \
    'owes no version' 'seats owed on' 'never shrinks' \
    'A finding the human reimplemented'
do
    has_flat "$pra" "$needle" "pr-author.md pins: $needle"
done
has "$pra" '[PATCH v<N+1> 0/0]' \
    "pr-author.md's integration cover subject is 0/0"
}

# pr-review kickoff: the roster lines are how every seat finds the
# author, the panel, the secretary and the frozen head, so each must sit
# alone at the start of its own line in the body (after the header
# comment), spelled exactly as the personas read them.
prk="$repo_dir/fleet/kickoffs/pr-review.md"
if [[ -f "$prk" ]]; then
    ok "fleet/kickoffs/pr-review.md exists"
    prk_body="$(awk 'BEGIN { c = 0 } c == 0 && /^<!--/ { c = 1 } c == 1 { if (index($0, "-->")) c = 2; next } { print }' "$prk")"
    # shellcheck disable=SC2016  # ${...} is the literal placeholder text
    for roster in 'Author: ${AUTHOR}' 'Panel: ${PANEL}' 'Secretary: ${SECRETARY}' \
                  'Version-Limit: ${VERSION_LIMIT}' 'Frozen-Head: ${FROZEN_HEAD}'; do
        if grep -qxF -- "$roster" <<<"$prk_body"; then
            ok "pr-review.md body carries '$roster' alone on its line"
        else
            no "pr-review.md body carries '$roster' alone on its line" "not found as a whole line"
        fi
    done
    # shellcheck disable=SC2016  # ${...} is the literal placeholder text
    for ph in '${SUMMARY}' '${BASE}' '${BRANCH}' '${PATCH_COUNT}'; do
        if grep -qF -- "$ph" <<<"$prk_body"; then
            ok "pr-review.md body uses $ph"
        else
            no "pr-review.md body uses $ph"
        fi
    done
    has "$prk" 'Silence is NOT a' \
        "pr-review.md says silence is not a valid outcome"
    has "$prk" "the PR's human author's own integration" \
        "pr-review.md says a version may be the human author's integration"
    has "$prk" 'A suggestion the human author did not take is' \
        "pr-review.md treats a dropped suggestion as decided"
    has "$prk" 'blocking objection saying why the' \
        "pr-review.md lets a decided suggestion be re-raised only as a blocking objection"
    has "$prk" 'The frozen head can move to' \
        "pr-review.md says the frozen head can move to the human's push"
    # shellcheck disable=SC2016  # literal backticks in the needle
    has "$prk" 'If the root above carries `X-Lkml-Suite-Source: ci`, skip this section:' \
        "pr-review.md skips its Running-the-suite section under the CI suite source"
    has "$prk" 'lkml-fleet-kickoff.sh --template pr-review' \
        "pr-review.md header points at the kickoff script that fills its placeholders"
    has_flat "$prk" 'find out what it would have done from its own source, templates or documentation' \
        "pr-review.md sends a seat that cannot run a tool to the tool's own source"
    has_flat "$prk" '"I could not run it" ends the run, not the check' \
        "pr-review.md does not let a missing tool end the check"
    for mem_kickoff in "$prk" "$repo_dir/fleet/kickoffs/sub-panel.md"; do
        # shellcheck disable=SC2016 # the backticks are literal markdown
        has_flat "$mem_kickoff" 'your prompt'"'"'s `## Memory limit` section names how much your whole sandbox may use' \
            "$(basename "$mem_kickoff") points seats at their memory limit"
        has_flat "$mem_kickoff" 'run it on a fraction of that input, measure, and extrapolate' \
            "$(basename "$mem_kickoff") sizes a growing probe on a fraction of its input"
        has_flat "$mem_kickoff" 'report the growth you measured and the size that would not fit instead of running it' \
            "$(basename "$mem_kickoff") reports a probe that would not fit instead of running it"
    done
    has_flat "$repo_dir/fleet/personas/security.md" 'measure the growth at small sizes and extrapolate to the attacker'"'"'s size' \
        "security.md demonstrates a denial of service by extrapolating, not at full size"
    if grep -qF 'does not yet fill' "$prk"; then
        no "pr-review.md drops the stale 'does not yet fill' note" "still present"
    else
        ok "pr-review.md drops the stale 'does not yet fill' note"
    fi
    if grep -qF 'Silence is a valid outcome' "$prk"; then
        no "pr-review.md does not call silence valid" "series-review's wording leaked in"
    else
        ok "pr-review.md does not call silence valid"
    fi
else
    no "fleet/kickoffs/pr-review.md exists" "missing"
fi

# Every author persona, local and fleet, may decline a nit -- but never a
# correctness, security or data-loss point.
for f in skills/lkml-mode/personas/author.md skills/lkml-mode/personas/pr-author.md \
         fleet/personas/author.md fleet/personas/pr-author.md; do
    if grep -qF 'You may decline a nit.' "$repo_dir/$f" \
       && grep -qF 'Never decline a correctness, security or' "$repo_dir/$f"; then
        ok "$f lets the author decline a nit, and bounds it"
    else
        no "$f lets the author decline a nit, and bounds it" "rule or its bound missing"
    fi
done

# Tier focus and recheck scope: the same byte-identical section in the
# nine reviewers, right before the verdict section, and in no one else.
# Needles are matched on the flattened section so they may span a wrap.
extract_tier_scope() {
    awk '/^## Tier focus and recheck scope$/{ f = 1; print; next }
         f && /^## / { exit }
         f { print }' "$1"
}
tier_baseline=""
for name in $reviewers; do
    f="$texts_dir/$name.md"
    section="$(extract_tier_scope "$f")"
    if [[ -z "$section" ]]; then
        no "$name carries the tier focus section" "no '## Tier focus and recheck scope' heading"
        continue
    fi
    if [[ -z "$tier_baseline" ]]; then
        tier_baseline="$section"
        ok "$name carries the tier focus section (comparison baseline)"
    elif [[ "$section" == "$tier_baseline" ]]; then
        ok "$name's tier focus section matches the baseline"
    else
        no "$name's tier focus section matches the baseline" "section text diverges"
    fi
    next_heading="$(awk '/^## Tier focus and recheck scope$/{ f = 1; next }
                         f && /^## / { print; exit }' "$f")"
    if [[ "$next_heading" == "## Who hears your review, and your verdict" ]]; then
        ok "$name's tier focus section sits right before the verdict section"
    else
        no "$name's tier focus section sits right before the verdict section" "next heading: '$next_heading'"
    fi
done
for name in ci author distiller secretary pr-author ens-ccr ens-cxr ens-verifier; do
    if [[ -z "$(extract_tier_scope "$texts_dir/$name.md")" ]]; then
        ok "$name.md does not carry the tier focus section"
    else
        no "$name.md does not carry the tier focus section" "found the heading"
    fi
done
if [[ -n "$tier_baseline" ]]; then
    flat="$(tr '\n' ' ' <<<"$tier_baseline" | sed 's/  */ /g')"
    # shellcheck disable=SC2016  # literal backticks in the needles
    for needle in \
        'tier-focus.md' \
        '## @<your seat>' \
        'still report anything blocking' \
        'A quick-tier panel is a real review' \
        '`git range-diff`' \
        '`head-<12 hex>`' \
        '`review-v<N>`' \
        'falls back to the commit range' \
        'never block on a missing branch'
    do
        if grep -qF -- "$needle" <<<"$flat"; then
            ok "tier focus section pins: $needle"
        else
            no "tier focus section pins: $needle" "not found"
        fi
    done
fi

# The kickoff names the tier, reads exactly as before when it is absent.
if [[ -f "$prk" ]]; then
    prk_tier="$(awk '/^## Review tier$/{ f = 1; print; next } f && /^## / { exit } f { print }' <<<"$prk_body")"
    if [[ -z "$prk_tier" ]]; then
        no "pr-review.md carries a Review tier section" "no heading"
    else
        ok "pr-review.md carries a Review tier section"
        tier_flat="$(tr '\n' ' ' <<<"$prk_tier" | sed 's/  */ /g')"
        for needle in 'X-Lkml-Tier' 'X-Lkml-Tier-Reason' 'tier-focus.md' '## @<seat>' \
                      'a smaller tier is a smaller named roster' \
                      'same bar' 'With no such header'
        do
            if grep -qF -- "$needle" <<<"$tier_flat"; then
                ok "Review tier section pins: $needle"
            else
                no "Review tier section pins: $needle" "not found"
            fi
        done
        # shellcheck disable=SC2016  # literal placeholder text
        if grep -qF '${' <<<"$prk_tier"; then
            no "Review tier section has no placeholder" "found a \${...}"
        else
            ok "Review tier section has no placeholder"
        fi
    fi
    if grep -qF 'is addressed when the code at' <<<"$(tr '\n' ' ' <<<"$prk_body" | sed 's/  */ /g')"; then
        ok "pr-review.md judges a point on the code at the new head, not an explanation"
    else
        no "pr-review.md judges a point on the code at the new head, not an explanation"
    fi
fi

# secretary: the findings block is the first thing in the summary, in one
# fixed line format a renderer can lift. The format has one home, here.
sec_findings="$(awk '/^## The findings block$/{ f = 1; print; next } f && /^## / { exit } f { print }' "$sec")"
if [[ -z "$sec_findings" ]]; then
    no "secretary.md carries The findings block section" "no heading"
else
    ok "secretary.md carries The findings block section"
    if grep -qxF '    Findings:' <<<"$sec_findings" \
       && grep -qxF '    - <severity> | <seat> | <file or area> | <fix in one sentence>' <<<"$sec_findings"; then
        ok "secretary.md shows the findings line format"
    else
        no "secretary.md shows the findings line format" "indented format lines not found"
    fi
    # shellcheck disable=SC2016  # literal backticks in the needles
    for needle in '`blocking`' '`should-fix`' '`nit`' 'first thing in the body' \
                  'one physical line' 'never the deliverable' 'reference' 'first blank line'; do
        if tr '\n' ' ' <<<"$sec_findings" | sed 's/  */ /g' | grep -F -- "$needle" >/dev/null; then
            ok "findings block section pins: $needle"
        else
            no "findings block section pins: $needle" "not found"
        fi
    done
    if grep -qE '^Panel-(Version|Status|Verdict)' <<<"$sec_findings"; then
        no "findings block section does not write Panel-* keys" "found one"
    else
        ok "findings block section does not write Panel-* keys"
    fi
fi
first_bullet="$(awk '/^## Your one reply, in this order$/{ f = 1; next } f && /^- / { print; exit }' "$sec")"
if [[ "$first_bullet" == '- **Findings**'* ]]; then
    ok "secretary.md's first reply item is the findings block"
else
    no "secretary.md's first reply item is the findings block" "got: $first_bullet"
fi
# shellcheck disable=SC2016  # literal backticks in the needles
for needle in '`X-Lkml-Add-Seats`' '`X-Lkml-Recheck-Seats`' 'A blocking verdict carries as blocking' \
              'what carried onto it by this same rule), carried forward' 'its own reply on vN when it has one' \
              'or the one carried forward under step 2' 'or its carried one under step 2'; do
    has_flat "$sec" "$needle" "secretary.md pins: $needle"
done

# docs/cluster-panel.md documents the CI-source and operator-question
# contract once: the new subsection, one table row per header, and the
# no-timer limit.
cluster_doc="$repo_dir/docs/cluster-panel.md"
has "$cluster_doc" '#### Suite source, CI results and operator questions' "docs: the CI source subsection exists"
for hdr in X-Lkml-Suite-Source X-Lkml-Question-Timeout X-Lkml-CI-Status X-Lkml-CI-Head X-Lkml-CI-Url; do
    check_n="$(grep -cF -- "| \`$hdr\` |" "$cluster_doc")"
    if [[ "$check_n" == 1 ]]; then ok "docs: $hdr has exactly one table row"
    else no "docs: $hdr has exactly one table row" "found $check_n"; fi
done
has "$cluster_doc" 'Nothing wakes a thread when an operator question times out' "docs: the no-timer limit is named"
# The sub-panel contract has one home, docs/cluster-panel.md's Sub-panel
# section: headers, template, attachment name, digest line, gate keys.
sub_doc="$(sed -n '/^## Sub-panel$/,/^## Configuring the fleet$/p' "$cluster_doc")"
# shellcheck disable=SC2016  # literal backticks in the needles
for needle in 'X-Lkml-Parent-Thread: <parent thread' '`X-Lkml-Sub-Panel`' '`X-Lkml-Digest-Of`' \
              'fleet/kickoffs/sub-panel.md' '`sub-panel-digest.md`' '`Digest-Blocking: <N>`' \
              '| `parent_thread` |' '| `digest_blocking` |' '## Sub-panel`'; do
    contains_flat=0
    tr '\n' ' ' <<<"$sub_doc" | sed 's/  */ /g' | grep -F -- "$needle" >/dev/null && contains_flat=1
    if (( contains_flat )); then ok "docs: the Sub-panel section names $needle"
    else no "docs: the Sub-panel section names $needle" "not found"; fi
done

# The gate never retries; the postmaster's bounded re-gate timer re-asks
# a capacity defer, and once it is spent the child strands as
# NEEDS-OPERATOR: the docs must say both, and nowhere that nothing re-asks.
# Child reviewers carry the gate too, so the fleet section must not
# confine it to the author and the secretary.
cap_doc="$(sed -n '/^### Sub-panel capacity$/,/^## Configuring the fleet$/p' "$cluster_doc" | tr '\n' ' ' | sed 's/  */ /g')"
# shellcheck disable=SC2016  # literal backticks in the needles
if grep -qF 'The gate keeps no state and never retries' <<<"$cap_doc" \
   && grep -qF '`FORK_SANDBOX_WAKE_REGATE_BASE`, default 300 s' <<<"$cap_doc" \
   && grep -qF '`FORK_SANDBOX_WAKE_REGATE_ATTEMPTS`, default 4' <<<"$cap_doc" \
   && grep -qF 'reports `NEEDS-OPERATOR` until an operator wakes the seat' <<<"$cap_doc"; then
    ok "docs: the postmaster re-gates a capacity defer, bounded, then NEEDS-OPERATOR"
else
    no "docs: the postmaster re-gates a capacity defer, bounded, then NEEDS-OPERATOR" "not found"
fi
# The postmaster runs no gate for operator mail: the docs must list that
# bypass beside the retry and the held seat's release.
if grep -qF 'runs no wake gate for mail from the operator' <<<"$cap_doc" \
   && grep -qF 'Operator mail on a child therefore wakes every seat it addresses without a capacity check' <<<"$cap_doc"; then
    ok "docs: operator mail bypasses the capacity check"
else
    no "docs: operator mail bypasses the capacity check" "not found"
fi
if tr '\n' ' ' < "$cluster_doc" | sed 's/  */ /g' | grep -iE 'nothing re-asks|not re-asked|promise no timer' >/dev/null; then
    no "docs: no claim that nothing re-asks a capacity defer" "found"
else
    ok "docs: no claim that nothing re-asks a capacity defer"
fi
# shellcheck disable=SC2016  # literal backticks in the needles
if grep -qF '`lkml-capacity.env` in `$FORK_SANDBOX_HOOKS_DIR`' <<<"$cap_doc" \
   && grep -qF 'the environment winning' <<<"$cap_doc" \
   && grep -qF 'parsed, never sourced' <<<"$cap_doc" \
   && grep -qF 'child: defer: gate error:' <<<"$cap_doc"; then
    ok "docs: capacity settings file, and a child's gate error defers"
else
    no "docs: capacity settings file, and a child's gate error defers" "not found"
fi
gate_doc="$(sed -n '/^### Gating the author/,/^## Known limits$/p' "$cluster_doc" | tr '\n' ' ' | sed 's/  */ /g')"
if grep -qF 'agents and no other' <<<"$gate_doc" || ! grep -qF 'on every child seat as well, reviewers included' <<<"$gate_doc"; then
    no "docs: the fleet gating section puts the gate on child reviewers too" "stale or missing"
else
    ok "docs: the fleet gating section puts the gate on child reviewers too"
fi

# fork-sandbox skips a malformed reply and flags the thread; it does not
# respawn the seat. A persona that promises a retry tells the seat its
# broken stanza is recoverable when it is not.
if respawn_files="$(grep -rlE 'respawns? the seat' "$texts_dir")"; then
    no "no persona promises a respawn after a malformed reply" "$respawn_files"
else
    ok "no persona promises a respawn after a malformed reply"
fi
stanza_count="$(grep -rlF 'nothing retries. A complete review in a broken stanza' "$texts_dir" | wc -l)"
check_count="$(grep -rlF 'A complete review in a broken stanza' "$texts_dir" | wc -l)"
if (( stanza_count == check_count && check_count > 0 )); then
    ok "every persona with the stanza warning says nothing retries"
else
    no "every persona with the stanza warning says nothing retries" "$stanza_count of $check_count"
fi

# Contract header names: exactly these X-Lkml-* names appear in fleet/, so
# a typo'd header never ships, and push modes / tier focus live only in
# the files that own them (fleet/ includes fleet/prompts).
lkml_headers="$(grep -rhoE 'X-Lkml-[A-Za-z-]+' "$repo_dir/fleet" | sed 's/-$//' | sort -u | tr '\n' ' ')"
expected_headers='X-Lkml-Add-Seats X-Lkml-CI-From X-Lkml-CI-Head X-Lkml-CI-Status X-Lkml-Digest-Of X-Lkml-Ensemble X-Lkml-Ensemble-Base X-Lkml-Ensemble-Pass X-Lkml-Ensemble-Started X-Lkml-Parent-Thread X-Lkml-Push-Mode X-Lkml-Question-Timeout X-Lkml-Recheck-Seats X-Lkml-Series X-Lkml-Sub-Panel X-Lkml-Suite-Source X-Lkml-Tier X-Lkml-Tier-Reason '
if [[ "$lkml_headers" == "$expected_headers" ]]; then
    ok "fleet/ spells only the contract X-Lkml-* headers"
else
    no "fleet/ spells only the contract X-Lkml-* headers" "got: $lkml_headers"
fi
push_files="$(grep -rlF 'X-Lkml-Push-Mode' "$repo_dir/fleet" | xargs -n1 basename | sort | tr '\n' ' ')"
if [[ "$push_files" == 'pr-author.md secretary.md ' ]]; then
    ok "push modes appear only in pr-author.md and secretary.md"
else
    no "push modes appear only in pr-author.md and secretary.md" "got: $push_files"
fi
focus_files="$(grep -rlF 'tier-focus.md' "$repo_dir/fleet" | xargs -n1 basename | LC_ALL=C sort | tr '\n' ' ')"
if [[ "$focus_files" == 'pr-review.md protocol-reviewer.md ' ]]; then
    ok "tier-focus.md appears only in the reviewer protocol and the pr-review kickoff"
else
    no "tier-focus.md appears only in the reviewer protocol and the pr-review kickoff" "got: $focus_files"
fi

printf '\n%d passed, %d failed\n' "$pass" "$fail"
(( fail == 0 ))
