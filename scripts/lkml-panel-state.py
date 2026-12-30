#!/usr/bin/env python3
"""lkml-panel-state.py — where does a fleet-transport review panel stand,
as one machine-readable JSON object.

Usage: lkml-panel-state.py <thread-id> [--remote] [--now <ISO-8601>]
       lkml-panel-state.py --export-file <f> --status-file <f> [--now <ISO-8601>]
       lkml-panel-state.py -h|--help

The first form runs, as subprocesses (argv lists, never a shell):

    fork-sandbox mail [--remote] export <thread-id> --json
    fork-sandbox postmaster [--remote] status --thread <thread-id> --json

The second form reads the same two documents from saved files ('-' is
stdin, for at most one of them). BOTH inputs are required: no mode
computes anything without the postmaster's view of the thread.

Output is one compact JSON object on stdout, then a newline. Exit 0
whenever an object was produced, whatever it says; 1 on an input failure
(a subprocess failed, JSON unparsable or the wrong shape, the two inputs
name different threads) with a one-line "Error: ..." on stderr and
nothing on stdout; 2 on a usage error. Python 3 stdlib only. It is a
READER: it writes nothing anywhere, and caches nothing.

Why this exists, and the rule that decides every ambiguous case: the
failure mode of this tooling is the FALSE GREEN. A seat that went quiet
reads identically to a seat that agreed unless a positive signal is
demanded. So a panel is CONVERGED only when every panel seat holds a
positive verdict on the CURRENT review target, and anything missing,
stale, contradictory or unreadable pushes the answer AWAY from
CONVERGED, with a reason string saying why. Every string in "reasons" is
a condition that blocks CONVERGED; a CONVERGED object has none. The one
exception to "every panel seat" is a seat the root names Advisory (see
"Advisory"): it is judged and reported, never counted.

This is the judgment layer. lkml-fleet-status.sh is the human screen
that deliberately never judges convergence; it is untouched, and the tag
rules below are its rules, matched exactly (tests/lkml-panel-state-test.sh
feeds the same bodies through both and compares).

Roster -- read from the thread root (the message with the lowest seq).
Each line alone on its line, whitespace around it ignored, keys
case-sensitive, the first occurrence of a key wins:

    Author: @pr-author
    Panel: @core, @tests, @docs
    Secretary: @secretary
    Version-Limit: 4
    Frozen-Head: <40- or 64-hex sha>
    Suite: <command>
    Suite-Seats: @tests[, @other]
    Advisory: @second-opinion[, @other]

An address must match ^@[a-z0-9][a-z0-9-]*$; a malformed one is dropped
with a reason (and, being a reason, blocks CONVERGED: a seat silently
dropped from the panel is a seat nobody waits for). A missing or empty
Panel means the roster is unusable.

Suite -- the exact command the repository under review says its suite
seats must run. Its value must be non-empty once stripped; an empty one
is malformed: a reason, and the root is read as having no Suite line
(never as a Suite that is present and satisfied). Suite-Seats lists the
panel seats that must run it, comma-separated, each an address. It only
means something with a Suite: without one it is a reason. With a Suite
and no Suite-Seats line the suite seats default to @tests when @tests is
on the panel; otherwise there are none, which is a reason ("Suite: set
but no Suite-Seats and @tests is not on the panel"): a suite nobody must
run is a gap, not a pass. A Suite-Seats entry not on the panel is a
reason and is dropped, and so is a Suite-Seats line that leaves no seat.
roster.suite_seats is the RESOLVED list ([] with no Suite).

Advisory -- panel seats that are woken and review like any other, whose
verdicts are reported but never gate. Parsed like Suite-Seats: each entry
an address, comma-separated, de-duplicated in first-seen order. An entry
not on the root's Panel is a reason and is dropped. An entry that is a
suite seat (the resolved roster.suite_seats) is a reason and the seat
stays GATING: the suite must be run by a seat whose verdict counts. A
line that would leave no gating seat on the panel is a reason, and every
seat gates. A seat an escalate push's X-Lkml-Add-Seats names gates even
when the root names it Advisory (escalation asks for its verdict on
purpose); an advisory note says so. roster.advisory is the RESOLVED
list of seats that are advisory ([] with no line). With no Advisory line
nothing changes.

An advisory seat's entry in "seats" is judged exactly as any other seat's
(state, verdict, carry, staleness, Suite-Run) and has "advisory": true
(false on every other seat). No condition about it -- silent, stale,
blocking, a Question, unaddressed, an Overrule line it wrote -- is ever a
reason: each goes, in the same string style, to the top-level
"advisory_notes" (always present, [] when empty). CONVERGED and every
"secretary says CONVERGED but ..." check are over the gating seats only.
Its operator question is listed but never open (the panel does not wait
on it; a note says it is unanswered). An advisory @core cannot rule (see
"Overrule"). Each entry of the postmaster status's `seat_notes` (a failed
wake of an `on-failure: note` seat) for an advisory seat is a note too,
oldest first: "@seat: postmaster note <keyword> at <time> (run <id>)",
the run part only when run_id is set. Another seat's note is ignored.

Tier -- the root's `X-Lkml-Tier: quick|standard|full` header says how big
a panel the CI side chose for this thread, and `X-Lkml-Tier-Reason` (one
line) why. The top-level "tier" is {"name","reason","source","message_id"},
all null when the root carries neither. Exactly one distinct tier value,
spelled exactly; anything else leaves name null and is a reason (a tier
nobody can read is not a smaller panel, it is no claim at all). The reason
is display text: its first line, at most 200 characters, never a reason of
its own. The tier does not change who must answer: that is the roster
(`Panel:`), and a smaller tier is a smaller NAMED roster, never "fewer
seats happened to answer".

Pushes and push modes -- the postmaster's upstream-moved mail (the one
stamped `X-Upstream-Head`, sent when the human pushes to the PR) may say,
in `X-Lkml-Push-Mode`, how the CI side wants the push handled:

    carry      every seat's latest verdict carries forward unchanged
    recheck    `X-Lkml-Recheck-Seats: core, tests` -- the author posts the
               new version to those seats only; the rest carry forward
    escalate   `X-Lkml-Tier: <tier>` and `X-Lkml-Add-Seats: security` (may
               be empty) -- the roster grows by the added seats, the tier
               ratchets, and every seat needs a fresh verdict
    (absent)   as always: every seat needs a fresh verdict

A mode is identified by the header alone, never by the mail's recipients:
a carry mail is addressed to @operator so that it wakes nobody, and being
addressed to the operator it must not be read as a question to them.
Seat tokens may be bare (`core`) or addressed (`@core`).

Every upstream-moved mail is a "push" record: {"seq","message_id","sha",
"branch","mode","seats","tier","malformed","answered"}. mode is null when
the mail names none, or when what it names is malformed (and malformed
then holds the text). A malformed push mode is treated as ABSENT -- every
seat owes a fresh verdict -- and reported as a reason, never honoured:

  * several distinct modes, or one that is not carry, recheck or escalate
  * recheck with no X-Lkml-Recheck-Seats, or one that leaves no seat on
    the panel (a token that is not on the panel, or malformed, is dropped
    with a reason, and the others are honoured)
  * escalate with no usable X-Lkml-Tier, or one BELOW the tier in force:
    the tier only ratchets up within a thread (naming the same tier, to
    add seats, is fine)
  * a push mode on a message with no parseable X-Upstream-Head: only the
    postmaster stamps that header, and any seat can set an X-* header, so
    it is ignored with a reason

A valid escalate sets the tier in force (tier.source "escalate"; its
X-Lkml-Tier-Reason replaces the root's when it has one) and appends each
not-yet-seated X-Lkml-Add-Seats token to the effective roster: the
top-level "panel" is the root's `Panel:` plus every added seat, in order.
roster.panel stays the root's own. Every seat in "panel" owes a positive
verdict; a seat nobody listed on the root but escalated in is a seat like
any other. Top-level "push" is the newest push record, with "answered":
true when its sha is the current target's frozen head; null when the
thread has no push.

Carry -- a verdict is only ever CARRIED from a verdict the seat actually
gave, on an earlier version of the same thread; a carried blocker is still
a blocker, and a seat with nothing to carry still owes a verdict. Carry
never rewrites anything. Two shapes:

  * A carry version. When every push since the current posted version is a
    carry and the newest is not already that version's frozen head, the PR
    is on a synthetic version: a carry does NOT move the postmaster's
    review target (only the author's post does), so target and frozen head
    are both taken from the newest push's X-Upstream-Head. target.source is
    "carry", target.version is the posted version plus one per push since
    (every human push counts toward Version-Limit, whatever its mode; this
    script only numbers them), set_by/set_at are the push's. The frozen
    head is {sha, "upstream"}, so a panel that carries to convergence is
    SIGNED-OFF at the new head. No push is unanswered on it. Every seat's
    latest verdict, and the secretary's trailer (nobody is woken, so no
    fresh one can exist), carry from the posted version. A carried RESPIN
    therefore contradicts a carry version (target == frozen head) and
    blocks CONVERGED, like any other RESPIN on a frozen head.
  * A taken RESPIN. When no push since the current posted version is an
    escalate, the newest push whose stamped head IS that version's target
    sha is followed only by carry pushes, and the version had converged
    RESPIN before that push (judged on the messages before it alone: every
    gating seat of the panel settled on it with nothing outstanding, no
    question of the Author's on it open at the push (one not timed out and
    not answered before it: the answer might drop a commit the push kept;
    a push whose Date cannot be read times out no question),
    no gating Overrule error since it was posted, and the secretary's trailer
    on it CONVERGED / RESPIN without contradicting the version's own
    frozen head), the human took the approved content unchanged. Whatever those pushes'
    modes, it is a carry version as above, with target.source
    "respin-taken": target and frozen head are the newest push's head,
    seats' verdicts and the secretary's trailer carry (a verdict on the
    taken sha reports carried true). The one difference: the carried
    RESPIN reads as SIGNED-OFF and does not contradict, because the
    frozen head is the content the panel approved. The output's
    "verdict" is SIGNED-OFF; secretary.verdict stays the RESPIN it said.
    Messages after the push are judged on the carry version as usual: a
    later objection blocks the sign-off.
    CI and the ensemble pass gate the new head as usual. A later carry
    push chains from it the same way. In every other case a carried
    RESPIN contradicts as before.
  * A posted version that answers a push. The author's version answers a
    push when it is the first post after it and its resolved frozen head
    is the push's stamped head; every push since the previous version then
    counts. A seat carries forward from the previous version unless some
    push in that interval withholds it: recheck withholds the seats it
    lists, escalate and a push with no (or a malformed) mode withhold
    every seat. The secretary's trailer is NOT carried here: a posted
    version needs a fresh one.

Carrying chains: a seat that carried onto a recheck version carries through
a later carry push the same way, because its verdict on the earlier version
is what the recheck said still stands. The push modes are decided CI-side
(`carry` is only correct for a pure rebase, which CI checks from
patch-ids); this script trusts the header and does not recompute it.

Frozen head -- the commit the human's PR stood on when a version's review
began, which decides what a sign-off means. roster.frozen_head is the
ROOT's value and keeps that meaning. The top-level "frozen_head"
({"sha", "source"}, null when unknown) is the frozen head of the CURRENT
target, resolved so:

  1. The candidate is the `Frozen-Head: <sha>` line (same line rules as
     the roster: alone on its line, whitespace ignored, the first
     occurrence wins, 40- or 64-hex) of the newest message FROM the
     roster's Author whose X-Review-Target-Set sha is the current
     target's: the cover that set this version. A malformed line is
     ignored, with a reason.
  2. A candidate equal to the root's frozen head -> source "root".
  3. Any other candidate is accepted only if a message with a LOWER seq
     than that cover carries an X-Upstream-Head whose sha equals it
     (source "upstream"). That header is stamped by the postmaster when
     the human author pushes a new head to the PR; nobody else can
     forge it. This is the anti-false-green gate: the author is a model
     and must not be able to declare its own commits "frozen" and so
     earn a SIGNED-OFF. An unvouched candidate is a reason, and the
     frozen head falls back to the root's (source "root").
  4. No candidate -> the root's value (source "root"), else null.

Before any of that: a target the postmaster re-froze is its own frozen
head (source "upstream"). When a force-push orphans a version before any
seat has replied on it, the postmaster moves its review_target to the
pushed head in place, keeps the version, sets set_by to @postmaster and
sends no mail, so no cover names the new sha. Its say-so alone is not
enough: the re-freeze counts only when a message's stamped
X-Upstream-Head (parsed as in rule 3, at any seq) names the target's
sha. Otherwise the rules above apply unchanged. The same vouched
re-freeze is why the mail witness's older sha for that version is not a
disagreement under "Current target" below.

A version whose target IS its frozen head is the human's own head
(v1, or a later human integration); a version whose target differs is
the author persona's re-roll on top of it.

Unanswered push -- the newest X-Upstream-Head on the thread names the
PR's current head. When its sha is not the resolved frozen head, the
human author's newest push has no version posted for it (the author has
not run yet, failed to post, or answered with a mismatch report to the
operator), and a sign-off on an older head says nothing about the PR as
it now stands. That is a reason, so the thread is not CONVERGED; it is
not a status of its own. A carry push has no version posted for it by
design: see Carry, which moves the target and frozen head to the push.

Current target -- the postmaster's review_target is authoritative. The
newest message carrying X-Review-Target-Set is the mail-side witness: it
is the fallback when the postmaster has none (source "mail", with a
reason) and a disagreement, when both exist, is a reason too. No target
at all is a reason.

Per-seat verdict -- for each panel seat, the messages FROM it whose
X-Review-Target sha equals the current target sha ("on target"). Tags,
exactly as lkml-fleet-status.sh's "Design decision -- tags": Reviewed-by:,
Acked-by:, Tested-by: count only with the colon, at line start, anywhere
in the body; the bare verdicts Changes-requested, Question, NAK count
only on the first or last non-empty line; quoted ('>') lines never
count. A seat's verdict is the tag of its latest on-target message that
has any tag (a message carrying several takes the most severe: NAK,
Changes-requested, Question, then the -by trailers). state is:

    positive   Reviewed-by / Acked-by / Tested-by
    blocking   Changes-requested / NAK
    question   Question
    stale      no on-target tagged message, but a tagged message about
               another target exists; or a tagged message with no usable
               X-Review-Target is NEWER than the on-target positive (it
               may retract it, so the positive is not trusted)
    silent     no tagged message from the seat at all
    overruled  blocking or question, and a ruling names that very
               message (see "Overrule"); verdict keeps the seat's tag

Fix size -- a blocking verdict (Changes-requested or NAK) may state how
big the fix it asks for is, as a line of its own in the message that
carries it: `Fix-Size: xs`, `s`, `m` or `l` (the key is case-sensitive,
surrounding whitespace is ignored, a quoted line never counts, and the last
such line of the message wins). The line is not the verdict line, which
stays the last non-empty line. seats[].fix_size is that value for a seat
whose state is blocking (a carried blocker included), and null for every
other state; a blocking verdict with no such line, or a last one with any
other value, is `m`, so an unsized block never gets the smallest pipeline.
author_wake.fix_size is the largest (xs < s < m < l) over the GATING seats'
sizes: an advisory seat's verdict sizes nothing. Null when no gating seat
blocks. Reporting only: no status, verdict or reason depends on it.

Author wake -- author_wake describes the thread, not any one wake; the
wake gate decides whether a wake happens and hands the spawner what it
asks for. Beside fix_size (see "Fix size"):
  floor / floor_note: the frozen head of the POSTED current target (a carry
    push does not move it), the lowest commit the author's next version may
    rewrite history down to. Established by a postmaster re-freeze, by the
    author cover's Frozen-Head line when that line is accepted (see "Frozen
    head"), or, when no author cover set the target, by the root's line.
    Null, with floor_note saying why, when the thread has no review target
    or the root no usable line, or when the author cover that set the target
    has no Frozen-Head line, a malformed one, or one the thread does not
    vouch for: a history rewrite is licensed by the line itself, never by
    the fallback frozen_head gives the verdict logic.
  integration / push / checkout / checkout_note: whether the author's next
    wake integrates the human's push, per the author persona's checklist
    ("Has the human author pushed?"): (a) the newest push that is not a
    carry (X-Lkml-Push-Mode: carry; a push is an X-Upstream-Head HEADER),
    (b) unanswered: no later cover from the author carries Frozen-Head:
    <that sha> as its first such line, and (c) every seat owed on the
    current version has replied, that is, sent a valid message carrying
    its X-Version, whatever the message says (owed: the panel as the
    version was posted, less advisory seats, and only the listed seats
    when the version answers recheck pushes only; a seat an escalate push
    adds after the version was posted is not owed, one already owed
    stays owed), or the author has already asked the Secretary for it (a message
    from the author since the version was posted, with the Secretary in To
    or Cc). push is that push's message id and checkout its sha when it is a
    full one (else null with checkout_note); all three are null otherwise.
    push.answered and the secretary gate are unchanged: (b) is the
    persona's literal rule, which differs for a postmaster re-freeze.

Cover invariant -- an author cover may carry a `Described-Tip: <sha>` line
alone on its line: the branch as the last leg of the wake left it. covers[]
reports, per cover (a message from the author with one valid
X-Review-Target-Set, the root included), whether that line equals the sha of
the cover's own X-Review-Target-Set: `matches` true or false, with a `note`
naming both when false, and null when the cover has no such line (older
versions, other sites). A value that is not a full sha cannot match, and is
reported as written (lower-cased, clipped). Reporting only: a mismatch is
neither a reason nor an advisory note, and changes no status, verdict or wake.

Overrule -- a seat's block can be ruled on, never ignored. A ruling is a
line `Overrule: <message-id>` on a line of its own at the left margin, not
quoted, in a message from @core (while @core is on the effective panel
and not advisory) or from @operator. It names the blocking or Question message it overturns,
which must be an earlier message from another panel seat. When that
message is still the seat's verdict on the current target (carried
included), the seat is "overruled", with overruled_by {"seat",
"message_id"} naming the ruling; every other entry has overruled_by null.
An overruled seat counts toward CONVERGED as a positive one does: the
positive signal is the ruling, given explicitly about that message. A
suite seat still owes a clean Suite-Run on the overruled message. A
ruling binds to one message: a seat that blocks again afterwards is
blocking again, and a ruling on a message that is no longer the seat's
verdict does nothing. A ruling from anyone else, malformed, naming no
message, a later one, the ruler's own, a non-panel seat's, or (from
@core) a question to @operator, is ignored. It is also a reason when it
was posted since the current version was: a new version clears it, so a
stray line cannot hold a thread back for good.

A seat with no on-target tagged message may, under Carry above, take its
verdict from the nearest earlier version it gave one on. The entry then has
carried true and version/sha/message_id of the giving message, so a display
can say "carried from v3". Everything else about the verdict (the
stale-retraction rule, the Suite-Run read off the giving message) is
unchanged; a carried blocking verdict is reported "@core: Changes-requested
on v2 (carried from v1)". A seat that may carry but has nothing to carry
owes a verdict ("no verdict on v2 and nothing to carry from v1"), and a
seat a recheck push listed owes one ("recheck seat; nothing carries").
carried is false for every verdict given on the version it is judged on.

Suite run -- every seat in roster.suite_seats must state, on the SAME
message that supplied its verdict, that it ran the Suite command. On a
line of its own at the left margin, not quoted (QUOTED_RE, the tags'
rule); when a message has several the LAST one counts:

    Suite-Run: <N> passed, <M> failed
    Suite-Run: could-not-run <the first error line>

The grammar is exact: ^Suite-Run: ([0-9]{1,18}) passed, ([0-9]{1,18})
failed[ \t]*$ or ^Suite-Run: could-not-run( .*)?$; anything else that
starts "Suite-Run:" is malformed. Each seat's suite_run is null for a
seat that is not a suite seat (or with no Suite), else {"status",
"passed", "failed", "detail"} with status:

    clean          N >= 1 and M == 0
    no-tests       N == 0 and M == 0: a run that matched nothing proved
                   nothing
    failed         M >= 1
    could-not-run  detail is the line's text after "could-not-run"
    malformed      detail is the clipped offending line
    missing        no Suite-Run on the verdict message, or no verdict
                   message at all (silent, stale)

The rule: a suite seat that is positive without a clean suite run adds a
reason, which blocks CONVERGED (STALLED once quiescent: an operator must
fix the environment). Its state stays "positive": the seat HAS answered,
and a consumer that keys off state (lkml-wake-gate.py) must still see
that. A suite seat that is blocking or asking needs no extra reason.

Suite source and the CI gate -- a root header `X-Lkml-Suite-Source: ci`
turns the gate on for that thread, and ONLY that thread. Without it
nothing here changes: the Suite-Run gate above is in force, byte for
byte. Any other value (or several distinct values) is a reason, leaves the
Suite-Run gate in force, and reports ci.source null.

The CI side posts one mail per CI result, `To: @operator`:

    X-Lkml-CI-Status: success|failure|pending
    X-Lkml-CI-Head:   <branch> <sha>     (the commit CI ran on)
    X-Lkml-CI-Url:    <url>              (optional)

TRUST: a CI header counts only on a message From exactly `@operator`,
or, when the root carries `X-Lkml-CI-From: <address>`, exactly that
address instead (a bare name is accepted; mail from it needs no particular
recipient). The root is written once by the kickoff and no seat can change
it, which is why only the root may name the sender: the header on any
other message is ignored and, under `ci`, a reason. One distinct,
well-formed address is needed; anything else is a reason and `@operator`
stays trusted, never "anyone". Any seat can set an X-* header, so on any
other sender a CI header is ignored and, under `ci`, a reason. A mail from
the trusted sender whose status is not one distinct value of
success/failure/pending, or whose head is not one parseable
`<branch> <sha>`, is ignored with a reason too.

Under `ci`, CONVERGED needs the NEWEST (highest seq) trusted CI mail whose
sha equals the current frozen head's to say `success`. None, or `pending`,
is "CI has not reported on <sha8>"; `failure` is "CI failed on <sha8>".
A result on any other sha says nothing about this one: a carry version's
frozen head is the pushed head, so a rebase needs CI on the new head. The
seats' Suite-Run lines are neither required nor read (every suite_run is
null); roster.suite and roster.suite_seats are still reported. The panel's
own commits (a RESPIN's bundle) are never CI-tested: ci.covers_target is
false when the target sits above the frozen head.

The `ci` object reports the newest trusted result on the frozen head on
every thread, gated or not; reasons are raised only under `ci`.

Unaddressed seats -- the postmaster wakes only seats a message names in
To/Cc. A seat that owes a fresh verdict on the current version (no verdict
on it, nothing carried) while no message since that version was posted
names it will never be woken: a reason says so. Not raised while the
newest push is unanswered, since the author's cover is still owed.

Failed wakes -- a seat that owes a fresh verdict on the current target
(stale or silent: nothing on it, nothing carried) and whose wake the
postmaster gave up on is the seat a stuck panel waits on. Given up is
what fork-sandbox's handoff lists under "Seats whose wake failed for
good", read as lkml-wake-gate.py's rule g reads it: a retries[] entry of
state exhausted and reason failed, or a seat_notes entry of reason
retry-exhausted; no live run, no pending retry, no held seat; and a
newest run that did not end clean (a clean one means the seat ran since,
and the spent record is history). Its reason names the seat, the version
its newest run reviewed, and whether anything addressed it after that
run's trigger: "@newcomer has no verdict on v9: its wake failed on v7 and
no version has woken it since", or "..., and it has not run since <id>
addressed it", or, with the trigger not on the thread, "its wake failed
for good on v7, its retries spent". These reasons come first in
"reasons": the postmaster's flag names whichever seat was being woken (a
deferred author, say), and this is the seat a human must look at. An
advisory seat's goes to advisory_notes instead.

Operator questions and the timeout -- a message from a seat on the
effective panel, or from the roster's Author, that carries the `Question`
tag and names @operator among its To/Cc recipients is an operator
question. They are listed, whatever
the timeout, so a dashboard can show them:

    "questions": [{"seat","message_id","asked_at","age_seconds",
                   "timed_out","subject","open","answered_by",
                   "settled_by"}]  (every version, seq order)

asked_at is the message's Date as an ISO UTC stamp, age_seconds is
against `now` (--now <ISO-8601>, default the clock; the output carries it
as "now"), subject is the first line, clipped to 200 characters. A Date
that cannot be read leaves those three null and the question blocking.
answered_by is the id of @operator's first message that answers it (see
"open" below), else null; settled_by is the run id that settled it (see
"Answered and silent"), else null.

The timeout is the root's `X-Lkml-Question-Timeout: <N>h` (whole hours,
N >= 1; so every reader of a thread agrees). Absent: no timeout, and
timed_out is null. Malformed: a reason, no timeout. A question is timed out
when its age is >= N hours. Then the `Question` tag on that message is
dropped before any seat is judged and the strongest REMAINING tag on the
same message decides; a message whose only tag was the question gives the
seat no verdict, so it still owes one and falls back to its earlier
verdicts by the usual rules (carry included). A timeout NEVER manufactures
a positive verdict. Nothing wakes a thread when a question times out; the
timeout is read, not scheduled.

Answered and silent -- a question @operator answered stays the seat's
verdict until the seat gives a newer one, with one exception. The
postmaster wakes the seat the answer names; when that wake ends clean
having posted nothing, and the seat has already replied on the run's
review target, the postmaster logs `silent ... reason=replied-on-target`
and neither flags nor retries it: the seat's reply on that target stands,
and nothing will wake it again. Panel-state reads the same silence out of
the status file's runs, so the two agree. A question from a seat (never
the Author, who holds no verdict) that is not timed out is settled by a
run of that seat (agent with or without its '@') that has:

  - state "harvested" and outcome "clean";
  - replies 0 and reply_files 0 (a discarded reply file is not silence);
  - review_target_sha equal to the question message's X-Review-Target
    sha: the seat stayed silent about the version it asked on;
  - a trigger that is a message on the thread no earlier (by seq) than
    @operator's answer: the seat was woken with the answer in hand.

A settled question's `Question` tag is then dropped exactly as a timeout
drops it, and settled_by names the run. Settling NEVER manufactures a
positive verdict: a question-only message leaves the seat with none, and
a question beside Changes-requested or NAK leaves the block.

A question is open -- the panel waits on the operator -- when all hold:

  - it is not timed out (timed_out false or null);
  - it is still the asking seat's verdict on the current target: the
    seat's entry has this message_id, in state question, or blocking
    when the same message also carries Changes-requested or NAK. A newer
    verdict from the seat, or a question on an older version that did
    not carry, closes it. A carried question stays open. The Author
    holds no verdict: its question needs only an X-Review-Target sha
    equal to the current target's, so a new version closes it;
  - @operator has not answered it: no later message from @operator is in
    its reply subtree (In-Reply-To, else the last References id) or names
    the asking seat in To/Cc. Once answered the seat owes the next move,
    so the word falls through to IN-PROGRESS or STALLED, and a seat still
    holding the answered question has the reason "<seat>: Question on vN
    answered by @operator in <id>; no verdict from <seat> since".

Secretary -- the roster's Secretary seat reports the panel's overall
state in the LAST non-empty lines of a message body, in this order:

    Panel-Version: <n>
    Panel-Status: CONVERGED|IN-PROGRESS
    Panel-Verdict: SIGNED-OFF|RESPIN      (only with CONVERGED)

The newest secretary message carrying any Panel-* line is the one that
counts (a later malformed one is not quietly skipped in favour of an
older good one). It is on_target when its X-Review-Target sha is the
current target's AND its Panel-Version is the target's version. A
trailer out of order, with an unknown value, with a Panel-Verdict under
IN-PROGRESS, without one under CONVERGED, or with a Panel-* line outside
the trailing block, is recorded as malformed with a reason and never
counts as CONVERGED.

Sub-panel -- a root carrying `X-Lkml-Parent-Thread: <thread id>` is a
child thread: a sub-panel reviewing the same change beside a main panel,
whose findings reach that panel's author only as its secretary's digest
(docs/cluster-panel.md, "Sub-panel", has the whole contract). The header
must be one thread id in the mail store's shape; anything else is a reason
and "parent_thread" is null. On a child thread, and only there:

  * a root `Author:` line is a reason: a sub-panel has no author;
  * a seat that is blocking or asking has ANSWERED: its finding is for the
    digest, nothing waits on it, so it is not a reason and it counts
    toward the finish as a positive verdict does. A silent or stale seat
    is still a reason;
  * the counted secretary message (as under "Secretary") must carry
    `Digest-Blocking: <N>` alone on the line directly above its Panel-*
    trailer, and nowhere else outside quoted text; "digest_blocking" is
    that N, and a missing, misplaced or malformed line is a reason;
  * CONVERGED means the sub-panel is finished: every gating seat
    answered, the digest is on target saying CONVERGED, quiescent, no
    reason. "verdict" stays null: the trailer's SIGNED-OFF closes the
    thread and is not a sign-off of the change; its outcome is
    "digest_blocking".

On every other thread "parent_thread" and "digest_blocking" are null and
nothing above changes.

Ensemble pass -- a main thread whose root carries `X-Lkml-Ensemble:
required` signs off only past an ensemble pass: a sub-panel run on the
frozen head whose relayed digest can block. Any other value is a reason
and the pass is still required (fail closed); on a sub-panel root the
header is a reason and nothing else. Without the header "ensemble" and
"pending_reason" are null and nothing here applies.

  * ensemble.sha is the top-level frozen head's sha; ensemble.base the
    full sha on the `Base:` line of the message that set it (the root for
    source "root", else the newest push whose X-Upstream-Head names it).
    Missing or malformed: null, and a reason whenever the pass gates.
  * A marker is `X-Lkml-Ensemble-Started: <child thread> <sha> <attempt>`
    (thread id, full sha, integer >= 1) on a message from exactly
    @ensemble-opener. One from any other sender, or malformed, is ignored;
    it is named among the reasons only while the pass is missing (when it
    may be why), so a seat's stray header never holds a thread.
  * An ensemble digest is a relayed digest (X-Lkml-Sub-Panel, from neither
    a roster seat nor @operator) whose X-Lkml-Sub-Panel is a marker's
    child. Its body, quoted lines aside: `### B<n>. ...` blocking items,
    `### Q<n>. ...` questions (N items ignored), `Digest-Blocking: <N>`
    equal to the number of distinct B ids (else malformed), and optionally
    `Digest-Incomplete: <seats>` (non-empty: the pass is incomplete).
    Other relayed digests keep the Sub-panel rules above.
  * @operator's lines, alone and unquoted: `Digest-Overrule: <digest id>
    B<n> -- <reason>` (the relayed id or its X-Lkml-Digest-Of) closes that
    B on that digest; `Digest-Waive: <sha prefix, 7+ hex> -- <reason>`
    waives the pass on the sha, started or not.
  * A Q is answered by a later message from the roster's Author with an
    unquoted line starting `Q<n>:`. A digest is "owed" while it has a B
    not overruled and no later author cover (X-Version), or a Q not
    answered; an incomplete or malformed digest owes nothing.

The counted digest is the newest one on ensemble.sha from the child of the
newest attempt's marker for that sha; older attempts' digests are listed,
never counted. ensemble.state is waived (a waiver; wins), missing (no
marker), failed (the counted digest is incomplete or malformed, or no
digest -- or no marker -- arrived before the clock ran out), running (a
marker, no digest yet) or finished. The clock is ENSEMBLE_CLOCK_MINUTES
(90) from the later of the newest marker and the secretary's on-target
CONVERGED SIGNED-OFF message, the latter no earlier than the message that
set the frozen head (a carry keeps an older trailer); with neither there
is no clock. The opener reads ensemble.sha, base and
state whatever the status.

It changes the status only when everything else would give CONVERGED with
SIGNED-OFF (a RESPIN converges as before): missing -> PENDING with
pending_reason "ensemble-pass-missing"; running -> PENDING, "ensemble-pass-running"; failed ->
FAILED; finished with a B open (not overruled: a cover does not close it
for the sign-off) or a Q unanswered -> a reason naming them, so IN-PROGRESS
or STALLED; finished with nothing open, or waived -> CONVERGED SIGNED-OFF.
PENDING and FAILED carry no verdict and at least one reason.

Postmaster facts -- from `postmaster status`. quiescent means unrouted
== 0, no live run, no pending retry and no held seat. A run is live
unless its state is "harvested" (the postmaster writes only "live" and
"harvested"); a retry is pending only when its state is "pending" (the
postmaster's own quiescence test; "exhausted", "recovered" and a
FAILS-only record with no state are history). A state this script does
not recognize is treated as live/pending, with a reason. flagged means
the postmaster's flag is not null.

The postmaster's budget facts -- budget, budget_source ("thread" or
"global"), spawns_total (never reset) and grant_mode ("none", "file" or
"missing") -- are passed through in the `postmaster` object for a
dashboard: an int (not a bool) for the two counts, a non-empty string for
the two words, else null (absent, or an older postmaster). A word this
script does not know is passed through, not nulled. They raise no reason
and change no status.

Status -- precedence top to bottom, first match wins:

    CLOSED          the postmaster status says the thread is upstream
                    closed (its `upstream_state.state` is "closed": the
                    pull request was closed or merged, or the thread was
                    restarted) and the thread is not CONVERGED. No seat
                    will wake, so nothing here needs a human; the first
                    reason names the closing message. A flag set before
                    the close still shows in `postmaster.flagged` and in
                    the reasons
    NEEDS-OPERATOR  the thread is flagged
    AWAITING-OPERATOR
                    at least one operator question is open (see
                    "Operator questions and the timeout")
    PENDING         would be CONVERGED SIGNED-OFF, but the ensemble pass
                    has not started or not finished (see "Ensemble pass")
    FAILED          would be CONVERGED SIGNED-OFF, but the ensemble pass
                    failed or its clock ran out
    CONVERGED      usable roster; a current target; every gating panel
                    seat (at least one) positive or overruled; the secretary's message on
                    target, well-formed and saying CONVERGED; quiescent; the
                    target sources agree; no other reason. verdict is
                    the secretary's Panel-Verdict -- but with a frozen
                    head known, SIGNED-OFF is valid only when the target
                    sha IS the frozen head and RESPIN only when it is
                    not; the other is a contradiction and not CONVERGED.
                    With no frozen head known, SIGNED-OFF is valid only
                    on version 1 and RESPIN only above it
    STALLED         quiescent but not converged: nobody will wake, the
                    operator must look
    IN-PROGRESS     otherwise

On a carry version the secretary's trailer for the posted version carries
forward (entry.carried true, on_target judged against the posted version).

A secretary saying CONVERGED while the facts disagree is a named reason
("secretary says CONVERGED but @tests is blocking"): that is the false
green this script exists to catch.

Output (null, never an omitted key, for what is unknown):

    {"schema": "lkml-panel-state/1", "thread",
     "parent_thread",                   # a sub-panel's parent thread id,
                                        # else null; see "Sub-panel"
     "subject",
     "status", "verdict",          # verdict only when CONVERGED
     "pending_reason",                  # with PENDING only: ensemble-pass-
                                        # missing|ensemble-pass-running
     "target": {"branch","sha","version","set_by","set_at","source"},
                                        # source: postmaster, mail, carry
                                        # or respin-taken (see "Carry")
     "roster": {"author","panel","secretary","version_limit","frozen_head",
                "suite","suite_seats","advisory"},
                                          # suite: string|null; suite_seats:
                                          # the resolved list, [] w/o Suite;
                                          # advisory: resolved, see "Advisory"
     "tier": {"name","reason","source","message_id"},   # see "Tier"
     "panel": [...],                    # the effective roster: the root's
                                        # panel plus escalated-in seats
                                        # (roster.panel is unchanged)
     "push": {"seq","message_id","sha","branch","mode","seats","tier",
              "malformed","answered"},  # newest upstream-moved mail, or
                                        # null; see "Pushes and push modes"
     "frozen_head": {"sha","source"},   # of the current target; source
                                        # "root" or "upstream"
     "ci": {"source","trusted_from","status","sha","branch","url",
            "message_id","covers_target"},
                                        # source "ci"|null; trusted_from is
                                        # the CI sender counted (@operator
                                        # unless the root names one); the
                                        # rest describe
                                        # the newest trusted CI result on
                                        # the frozen head, null when none;
                                        # see "Suite source and the CI gate"
     "question_timeout_hours": N|null,  # see "Operator questions ..."
     "questions": [...],
     "now": "<ISO UTC>",                # the clock the ages were taken at
     "seats": [{"seat","state","verdict","message_id","version","sha",
                "suite_run","carried","overruled_by","advisory","fix_size"}],
                                 # suite_run: null, or {"status",
                                 # "passed","failed","detail"}; see "Suite
                                 # run". carried: false = the verdict was
                                 # given on this version. overruled_by:
                                 # null, or {"seat","message_id"}; see
                                 # "Overrule". fix_size: xs|s|m|l on a
                                 # blocking verdict (see "Fix size"),
                                 # else null
     "secretary": {"message_id","version","status","verdict",
                   "on_target","malformed","carried"},
     "digest_blocking": N|null,         # a sub-panel digest's count of
                                        # blocking findings; see "Sub-panel"
     "ensemble": {"sha","base","state","attempt","child_thread",
                  "started_at","clock_from","digest_message_id",
                  "digest_blocking","blocking_open","questions_open",
                  "overruled","waived_by","digests"}|null,
                                        # null without the root opt-in;
                                        # overruled: [{"id","digest",
                                        # "message_id"}]; digests: [{
                                        # "message_id","digest_of",
                                        # "child_thread","sha","attempt",
                                        # "blocking","questions",
                                        # "incomplete","malformed",
                                        # "blocking_open","questions_open",
                                        # "owed"}]; see "Ensemble pass"
     "postmaster": {"quiescent","flagged","flag_reason","live_runs",
                    "pending_retries","held","unrouted","budget",
                    "budget_source","spawns_total","grant_mode"},
     "bundle": {"base","tip","branch"},   # RESPIN + a frozen head only;
                                          # base is that frozen head
     "upstream_state": {"state","message_id","at"},
                                          # the postmaster's, or null when
                                          # its status has none (a thread
                                          # that never saw X-Upstream-State)
     "reasons": [...],                    # empty only for CONVERGED
     "advisory_notes": [...]}             # advisory seats' conditions;
                                          # never block, see "Advisory"
     "covers": [{"version","message_id","sha","described_tip","matches",
                 "note"}],                # one per author cover; see "Cover
                                          # invariant". Reporting only
     "author_wake": {"fix_size","floor","floor_note","integration",
                     "push","checkout","checkout_note"}|null}
                                          # what the author's next wake
                                          # needs; null with no author; see
                                          # "Fix size" and "Author wake".
                                          # Reporting only
"""

import json
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

SCHEMA = "lkml-panel-state/1"

TRAILER_TAGS = ("Reviewed-by", "Acked-by", "Tested-by")
VERDICT_TAGS = ("Changes-requested", "Question", "NAK")
POSITIVE_TAGS = frozenset(TRAILER_TAGS)
BLOCKING_TAGS = frozenset(("Changes-requested", "NAK"))
SEVERITY = ("NAK", "Changes-requested", "Question",
            "Reviewed-by", "Acked-by", "Tested-by")

# awk's [[:space:]], written out: Python's \s would also match Unicode
# spaces and str.splitlines() would split on more than "\n".
SPACE = " \t\n\r\f\v"
QUOTED_RE = re.compile("^[" + SPACE + "]*>")
VERDICT_RE = {
    tag: re.compile("^" + re.escape(tag) + "([" + SPACE + r":.!,]|\Z)")
    for tag in VERDICT_TAGS
}
ADDRESS_RE = re.compile(r"^@[a-z0-9][a-z0-9-]*$")
HEX_SHA_RE = re.compile(r"^[0-9a-fA-F]{7,64}$")
FROZEN_HEAD_RE = re.compile(r"^(?:[0-9a-fA-F]{40}|[0-9a-fA-F]{64})$")
FROZEN_HEAD_LINE_RE = re.compile(r"^Frozen-Head:(.*)$")
DESCRIBED_TIP_LINE_RE = re.compile(r"^Described-Tip:(.*)$")
ROSTER_KEYS = ("Author", "Panel", "Secretary", "Version-Limit", "Frozen-Head",
               "Suite", "Suite-Seats", "Advisory")
ROSTER_LINE_RE = re.compile(r"^(" + "|".join(ROSTER_KEYS) + r"):(.*)$")
PANEL_LINE_RE = re.compile(r"^Panel-[A-Za-z]+:")
PANEL_KNOWN_RE = re.compile(r"^Panel-(?:Version|Status|Verdict):")
FIX_SIZES = ("xs", "s", "m", "l")
FIX_SIZE_PREFIX = "Fix-Size:"
SUITE_RUN_PREFIX = "Suite-Run:"
SUITE_RUN_COUNTS_RE = re.compile(
    r"Suite-Run: ([0-9]{1,18}) passed, ([0-9]{1,18}) failed[ \t]*")
SUITE_RUN_COULD_NOT_RE = re.compile(r"Suite-Run: could-not-run( .*)?")
SECRETARY_KEYS = ("Panel-Version", "Panel-Status", "Panel-Verdict")
TIERS = ("quick", "standard", "full")
TIER_HEADER = "X-Lkml-Tier"
TIER_REASON_HEADER = "X-Lkml-Tier-Reason"
TIER_REASON_MAX = 200
PUSH_MODE_HEADER = "X-Lkml-Push-Mode"
RECHECK_HEADER = "X-Lkml-Recheck-Seats"
ADD_SEATS_HEADER = "X-Lkml-Add-Seats"
PUSH_MODES = ("carry", "recheck", "escalate")
OPERATOR = "@operator"
ARBITER = "@core"
OVERRULE_PREFIX = "Overrule:"
OVERRULE_RE = re.compile(r"Overrule:[ \t]*([A-Za-z0-9][A-Za-z0-9-]*)[ \t]*")
SETTLED_STATES = frozenset(("positive", "overruled"))
SUITE_SOURCE_HEADER = "X-Lkml-Suite-Source"
CI_STATUS_HEADER = "X-Lkml-CI-Status"
CI_HEAD_HEADER = "X-Lkml-CI-Head"
CI_URL_HEADER = "X-Lkml-CI-Url"
CI_FROM_HEADER = "X-Lkml-CI-From"
CI_HEADERS = (CI_STATUS_HEADER, CI_HEAD_HEADER, CI_URL_HEADER)
CI_STATUSES = ("success", "failure", "pending")
QUESTION_TIMEOUT_HEADER = "X-Lkml-Question-Timeout"
QUESTION_TIMEOUT_RE = re.compile(r"([0-9]{1,18})h")
QUESTION_SUBJECT_MAX = 200
PARENT_THREAD_HEADER = "X-Lkml-Parent-Thread"
# fork-sandbox's mail store id shape (MAIL_ID_RE in fork-sandbox-mail.sh).
THREAD_ID_RE = re.compile(r"[0-9a-f][0-9a-f-]{7,63}")
DIGEST_BLOCKING_PREFIX = "Digest-Blocking:"
DIGEST_BLOCKING_RE = re.compile(r"Digest-Blocking:[ \t]*([0-9]{1,18})")
# On a sub-panel a seat that blocks or asks has answered: its finding is
# for the digest, and nothing on the child thread waits for it to settle.
ANSWERED_STATES = SETTLED_STATES | frozenset(("blocking", "question"))
# The ensemble pass (docs/cluster-panel.md, "Sub-panel"; module
# docstring, "Ensemble pass").
ENSEMBLE_HEADER = "X-Lkml-Ensemble"
ENSEMBLE_STARTED_HEADER = "X-Lkml-Ensemble-Started"
ENSEMBLE_OPENER = "@ensemble-opener"
SUB_PANEL_HEADER = "X-Lkml-Sub-Panel"
DIGEST_OF_HEADER = "X-Lkml-Digest-Of"
# How long a started (or owed) pass may take before it has failed.
ENSEMBLE_CLOCK_MINUTES = 90
DIGEST_ITEM_RE = re.compile(r"###[ \t]+([BQN])([0-9]{1,9})\.(?:[ \t].*)?")
DIGEST_INCOMPLETE_PREFIX = "Digest-Incomplete:"
DIGEST_OVERRULE_RE = re.compile(
    r"Digest-Overrule:[ \t]+(\S+)[ \t]+B([0-9]{1,9})[ \t]+--[ \t]*(\S.*)")
DIGEST_WAIVE_RE = re.compile(
    r"Digest-Waive:[ \t]+([0-9a-fA-F]{7,64})[ \t]+--[ \t]*(\S.*)")
DIGEST_ANSWER_RE = re.compile(r"Q([0-9]{1,9}):")
BASE_LINE_RE = re.compile(r"^Base:(.*)$")

USAGE = """\
Usage: lkml-panel-state.py <thread-id> [--remote] [--now <ISO-8601>]
       lkml-panel-state.py --export-file <f> --status-file <f> [--now <ISO-8601>]
       lkml-panel-state.py -h|--help"""


UINT_RE = re.compile(r"[0-9]{1,18}")


def parse_uint(text):
    """A non-negative integer from digits, or None. The length cap keeps
    int() away from strings long enough to raise ValueError (Python 3.11+
    refuses 4300+ digits); no real version or count is anywhere near it."""
    return int(text) if UINT_RE.fullmatch(text) else None


def clip(text, n=40):
    return text if len(text) <= n else text[:n] + "..."


class InputError(Exception):
    pass


class UsageError(Exception):
    pass


def body_tags(body):
    """The tags a message body carries, in lkml-fleet-status.sh's
    canonical order (Reviewed-by Acked-by Tested-by Changes-requested
    Question NAK). Mirrors its fs_body_tags awk line for line."""
    first = last = None
    trailers = set()
    for line in body.split("\n"):
        if QUOTED_RE.match(line):
            continue
        if line.strip(" \t") == "":
            continue
        if first is None:
            first = line
        last = line
        for tag in TRAILER_TAGS:
            if line.startswith(tag + ":"):
                trailers.add(tag)
    out = [t for t in TRAILER_TAGS if t in trailers]
    for tag in VERDICT_TAGS:
        rx = VERDICT_RE[tag]
        if (first is not None and rx.match(first)) or \
           (last is not None and rx.match(last)):
            out.append(tag)
    return out


def header_values(msg, name):
    want = name.lower()
    out = []
    for pair in msg["headers"]:
        if (isinstance(pair, (list, tuple)) and len(pair) == 2
                and isinstance(pair[0], str)
                and pair[0].strip().lower() == want):
            out.append(str(pair[1]).strip())
    return out


def parse_target_value(value):
    """'<branch> <sha>' -> (branch, sha-lowercased), or None."""
    parts = value.split()
    if len(parts) != 2 or not HEX_SHA_RE.match(parts[1]):
        return None
    return parts[0], parts[1].lower()


def single_target_header(msg, name):
    """The one (branch, sha) a message states in header `name`, or None
    when it has no such header, an unparseable one, or several that
    disagree (a message that contradicts itself is about no target)."""
    parsed = {parse_target_value(v) for v in header_values(msg, name)}
    if len(parsed) != 1:
        return None
    return next(iter(parsed))


def int_header(msg, name):
    vals = {v for v in header_values(msg, name)}
    if len(vals) != 1:
        return None
    v = next(iter(vals))
    return parse_uint(v)


def normalize_message(raw):
    """One export message -> a dict the rest of the script reads. A
    malformed export entry (seq/error/file only), or one missing the
    fields the judgment needs, comes back with ok=False; the caller
    turns that into a reason rather than skipping it silently."""
    if not isinstance(raw, dict) or isinstance(raw.get("seq"), bool) \
            or not isinstance(raw.get("seq"), int):
        raise InputError("export has a message without an integer seq")
    m = {"seq": raw["seq"], "ok": False, "id": None, "from": None,
         "subject": None, "date": None, "body": "", "headers": [],
         "to": [], "cc": [], "sha": None, "version": None, "tags": [],
         "parent": None}
    if "error" in raw:
        return m
    if not (isinstance(raw.get("from"), str) and isinstance(raw.get("body"), str)
            and isinstance(raw.get("headers"), list)):
        return m
    m.update(ok=True, id=raw.get("id"), body=raw["body"],
             headers=raw["headers"], date=raw.get("date"),
             subject=raw.get("subject"))
    m["from"] = raw["from"].strip()
    for key in ("to", "cc"):
        if isinstance(raw.get(key), list):
            m[key] = [x.strip() for x in raw[key] if isinstance(x, str)]
    tgt = single_target_header(m, "X-Review-Target")
    m["sha"] = tgt[1] if tgt else None
    m["version"] = int_header(m, "X-Version")
    m["tags"] = body_tags(raw["body"])
    # The renderer's parent rule: In-Reply-To, else the last References id.
    parent = raw.get("in_reply_to")
    if not (isinstance(parent, str) and parent.strip()):
        refs = " ".join(header_values(m, "References")).split()
        parent = refs[-1] if refs else None
    m["parent"] = parent.strip() if parent else None
    return m


def address(value, what, reasons):
    value = value.strip()
    if ADDRESS_RE.match(value):
        return value
    reasons.append(f"roster: malformed {what} address {value!r} dropped")
    return None


def first_line(text, limit):
    lines = text.strip().splitlines()
    return lines[0].strip()[:limit] if lines else ""


def parse_tier(root):
    """The root's tier headers -> (tier, reasons). See the module
    docstring, "Tier"."""
    tier = {"name": None, "reason": None, "source": None, "message_id": None}
    if root is None or not root["ok"]:
        return tier, []
    reasons = []
    for v in header_values(root, TIER_REASON_HEADER):
        text = first_line(v, TIER_REASON_MAX)
        if text:
            tier["reason"] = text
            break
    vals = set(header_values(root, TIER_HEADER))
    if not vals:
        return tier, reasons
    if len(vals) == 1 and next(iter(vals)) in TIERS:
        tier.update(name=next(iter(vals)), source="root",
                    message_id=root["id"])
    else:
        shown = " / ".join(repr(clip(v)) for v in sorted(vals))
        reasons.append(f"root {TIER_HEADER} {shown} is not quick, standard "
                       f"or full")
    return tier, reasons


def parse_suite_source(root):
    """The root's X-Lkml-Suite-Source -> (source|None, reasons). Only the
    value `ci` turns the CI gate on; see the module docstring, "Suite
    source and the CI gate"."""
    if root is None or not root["ok"]:
        return None, []
    vals = set(header_values(root, SUITE_SOURCE_HEADER))
    if not vals:
        return None, []
    if vals == {"ci"}:
        return "ci", []
    shown = " / ".join(repr(clip(v)) for v in sorted(vals))
    return None, [f"root {SUITE_SOURCE_HEADER} {shown} is not ci; the "
                  f"Suite-Run gate stays in force"]


def parse_ci_from(root):
    """The root's X-Lkml-CI-From -> (trusted sender, reasons). Absent, or
    not exactly one well-formed address: @operator (never "anyone")."""
    if root is None or not root["ok"]:
        return OPERATOR, []
    vals = set(header_values(root, CI_FROM_HEADER))
    if not vals:
        return OPERATOR, []
    if len(vals) == 1:
        addr = next(iter(vals))
        if not addr.startswith("@"):
            addr = "@" + addr
        if ADDRESS_RE.match(addr):
            return addr, []
    shown = " / ".join(repr(clip(v)) for v in sorted(vals))
    return OPERATOR, [f"root {CI_FROM_HEADER} {shown} is not one "
                      f"well-formed address; {OPERATOR}'s CI mail counts"]


def parse_ci_mails(msgs, gated, trusted=OPERATOR):
    """Every CI result mail -> (trusted records, reasons). A CI header
    counts only on a message From `trusted` (any seat can set an X-*
    header); anything else is ignored, and a reason only when `gated`.
    X-Lkml-CI-From on a non-root message is ignored: only the root names
    the sender."""
    records, reasons = [], []
    for m in msgs[1:]:
        if not m["ok"]:
            continue
        if gated and header_values(m, CI_FROM_HEADER):
            reasons.append(
                f"message seq {m['seq']} ({m['id']}) from "
                f"{clip(m['from'] or 'an unknown sender')} carries "
                f"{CI_FROM_HEADER}; only the root names the trusted CI "
                f"sender; ignored")
        present = [h for h in CI_HEADERS if header_values(m, h)]
        if not present:
            continue
        where = f"message seq {m['seq']} ({m['id']})"
        if m["from"] != trusted:
            if gated:
                reasons.append(
                    f"{where} from {clip(m['from'] or 'an unknown sender')} "
                    f"carries {present[0]}; only {trusted}'s CI mail "
                    f"counts; ignored")
            continue
        statuses = set(header_values(m, CI_STATUS_HEADER))
        head = single_target_header(m, CI_HEAD_HEADER)
        if len(statuses) != 1 or next(iter(statuses)) not in CI_STATUSES:
            shown = " / ".join(repr(clip(v)) for v in sorted(statuses)) \
                or "missing"
            if gated:
                reasons.append(
                    f"CI mail seq {m['seq']} ({m['id']}): {CI_STATUS_HEADER} "
                    f"{shown} is not success, failure or pending; ignored")
            continue
        if head is None:
            if gated:
                reasons.append(
                    f"CI mail seq {m['seq']} ({m['id']}): no parseable "
                    f"{CI_HEAD_HEADER}; ignored")
            continue
        url = next((v for v in header_values(m, CI_URL_HEADER) if v), None)
        records.append({"seq": m["seq"], "message_id": m["id"],
                        "status": next(iter(statuses)), "branch": head[0],
                        "sha": head[1], "url": url})
    return records, reasons


def ci_result(records, frozen_head, target, source, trusted=OPERATOR):
    """The newest trusted CI result on the frozen head -> (ci object,
    reasons). The object reports the fact whatever the source; reasons are
    raised only when the root opted in with `ci`."""
    ci = {"source": source, "trusted_from": trusted, "status": None, "sha": None, "branch": None,
          "url": None, "message_id": None, "covers_target": None}
    gated = source == "ci"
    if frozen_head is None:
        return ci, (["CI gate: no frozen head is known, so no CI result "
                     "can apply"] if gated else [])
    head = frozen_head["sha"]
    on_head = [r for r in records if r["sha"] == head]
    if not on_head:
        return ci, ([f"CI has not reported on {head[:8]}"] if gated else [])
    r = on_head[-1]
    ci.update(status=r["status"], sha=r["sha"], branch=r["branch"],
              url=r["url"], message_id=r["message_id"],
              covers_target=target is not None and target["sha"] == head)
    reasons = []
    if gated and r["status"] == "pending":
        reasons.append(f"CI has not reported on {head[:8]} "
                       f"(pending, message {r['message_id']})")
    elif gated and r["status"] == "failure":
        reasons.append(f"CI failed on {head[:8]} (message {r['message_id']})")
    return ci, reasons


def parse_question_timeout(root):
    """The root's X-Lkml-Question-Timeout -> (hours|None, reasons). See the
    module docstring, "Operator questions and the timeout"."""
    if root is None or not root["ok"]:
        return None, []
    vals = set(header_values(root, QUESTION_TIMEOUT_HEADER))
    if not vals:
        return None, []
    mt = QUESTION_TIMEOUT_RE.fullmatch(next(iter(vals))) \
        if len(vals) == 1 else None
    if mt and int(mt.group(1)) >= 1:
        return int(mt.group(1)), []
    shown = " / ".join(repr(clip(v)) for v in sorted(vals))
    return None, [f"root {QUESTION_TIMEOUT_HEADER} {shown} is not <N>h with "
                  f"N >= 1; no timeout applied"]


def parse_parent_thread(root):
    """-> (is_child, parent thread id|None, reasons). A root carrying the
    header at all is a child thread; its value must be one well-formed
    thread id, or it is a reason and the parent is unknown."""
    if root is None or not root["ok"]:
        return False, None, []
    vals = set(header_values(root, PARENT_THREAD_HEADER))
    if not vals:
        return False, None, []
    if len(vals) == 1:
        v = next(iter(vals))
        if THREAD_ID_RE.fullmatch(v):
            return True, v, []
    shown = ", ".join(repr(clip(v)) for v in sorted(vals))
    return True, None, [f"root {PARENT_THREAD_HEADER} is not one thread id "
                        f"({shown}); the parent thread is unknown"]


def parse_digest_blocking(body):
    """A sub-panel digest's count -> (N|None, malformed-reason|None). The
    line must sit alone directly above the Panel-* trailer block, and be
    the only Digest-Blocking line in the body outside quoted text."""
    lines = [ln.strip(SPACE) for ln in body.split("\n")
             if ln.strip(SPACE) != "" and not QUOTED_RE.match(ln)]
    k = len(lines)
    while k > 0 and PANEL_LINE_RE.match(lines[k - 1]):
        k -= 1
    where = [i for i, ln in enumerate(lines) if ln.startswith(DIGEST_BLOCKING_PREFIX)]
    if where != [k - 1] or k == len(lines):
        return None, ("no Digest-Blocking line directly above the Panel-* "
                      "trailer" + (", or more than one" if len(where) > 1 else ""))
    mt = DIGEST_BLOCKING_RE.fullmatch(lines[k - 1])
    if not mt:
        return None, f"malformed {clip(lines[k - 1])!r}"
    return int(mt.group(1)), None


def parse_when(text):
    """A message Date (RFC 2822) or an ISO-8601 stamp -> an aware datetime,
    or None. A stamp with no zone is read as UTC."""
    if not isinstance(text, str) or not text.strip():
        return None
    text = text.strip()
    when = None
    try:
        when = parsedate_to_datetime(text)
    except (TypeError, ValueError, IndexError):
        iso = text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text
        try:
            when = datetime.fromisoformat(iso)
        except ValueError:
            return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return when.astimezone(timezone.utc)


def stamp(when):
    return when.strftime("%Y-%m-%dT%H:%M:%SZ")


def operator_questions(msgs, panel, hours, now):
    """Every operator question on the thread -> (list, [(seat, reason)]). A message
    from one of `panel` (the effective panel and the author) that carries
    the Question tag and names @operator among its recipients is one. When a timeout is set and
    the question is at least that old, its `Question` tag is dropped IN
    PLACE, before any seat is judged: the strongest remaining tag decides,
    and a message left with none is not a verdict at all. A timeout never
    produces a positive verdict by itself."""
    out, reasons = [], []
    for m in msgs:
        if not (m["ok"] and m["from"] in panel and "Question" in m["tags"]
                and OPERATOR in m["to"] + m["cc"]):
            continue
        asked = parse_when(m["date"])
        age = timed_out = None
        if asked is not None:
            age = int((now - asked).total_seconds())
            if hours is not None:
                timed_out = age >= hours * 3600
        elif hours is not None:
            reasons.append((m["from"], f"question {m['id']} from {m['from']}: "
                                       f"unreadable Date; the timeout cannot apply"))
        if timed_out:
            m["tags"] = [t for t in m["tags"] if t != "Question"]
        q = {"seat": m["from"], "message_id": m["id"],
             "asked_at": stamp(asked) if asked else None,
             "age_seconds": age, "timed_out": timed_out,
             "subject": first_line(m["subject"] or "", QUESTION_SUBJECT_MAX)}
        answer = operator_answer(q, msgs)
        q.update(answered_by=answer["id"] if answer else None, settled_by=None)
        out.append(q)
    return out, reasons


def operator_answer(q, msgs):
    """@operator's first message that answers question q, else None: a
    later message from @operator either in the question's reply subtree or
    addressed to the asking seat."""
    by_id = {m["id"]: m for m in msgs if m["ok"] and m["id"]}
    asked = by_id.get(q["message_id"])
    if asked is None:
        return None
    for m in msgs:
        if not (m["ok"] and m["from"] == OPERATOR and m["seq"] > asked["seq"]):
            continue
        if q["seat"] in m["to"] + m["cc"]:
            return m
        seen, cur = set(), m["parent"]
        # `seen` guards a reply cycle in a malformed mailbox.
        while cur and cur not in seen:
            if cur == q["message_id"]:
                return m
            seen.add(cur)
            cur = by_id[cur]["parent"] if cur in by_id else None
    return None


def is_zero(value):
    return isinstance(value, int) and not isinstance(value, bool) and value == 0


def silent_wake(seat, asked, answer, runs, by_id):
    """The id of a postmaster run that woke `seat` with @operator's `answer`
    in hand, at the target of the question message `asked`, and ended clean
    having posted nothing, else None. See the module docstring, "Answered
    and silent"."""
    for r in runs:
        if not isinstance(r, dict):
            continue
        agent, rid = r.get("agent"), r.get("run_id")
        if not (isinstance(agent, str) and isinstance(rid, str) and rid):
            continue
        if (agent if agent.startswith("@") else "@" + agent) != seat:
            continue
        if r.get("state") != "harvested" or r.get("outcome") != "clean":
            continue
        if not (is_zero(r.get("replies")) and is_zero(r.get("reply_files"))):
            continue
        rsha = r.get("review_target_sha")
        if not (isinstance(rsha, str) and asked["sha"] is not None
                and rsha.lower() == asked["sha"]):
            continue
        trigger = r.get("trigger")
        woke = by_id.get(trigger) if isinstance(trigger, str) else None
        if woke is None or woke["seq"] < answer["seq"]:
            continue
        return rid
    return None


def settle_answered_questions(questions, msgs, runs, author=None):
    """Drop, IN PLACE and before any seat is judged, the `Question` tag of
    each answered question whose seat a postmaster run shows stayed silent
    with the answer in hand, and set its settled_by. See the module
    docstring, "Answered and silent"."""
    by_id = {m["id"]: m for m in msgs if m["ok"] and m["id"]}
    for q in questions:
        if q["timed_out"] is True or q["seat"] == author:
            continue
        asked = by_id.get(q["message_id"])
        answer = operator_answer(q, msgs)
        if asked is None or answer is None or "Question" not in asked["tags"]:
            continue
        rid = silent_wake(q["seat"], asked, answer, runs, by_id)
        if rid is not None:
            asked["tags"] = [t for t in asked["tags"] if t != "Question"]
            q["settled_by"] = rid


def mark_open_questions(questions, seats, msgs, author=None, target=None):
    """Set each question's "open" flag in place. See the module docstring,
    "Operator questions and the timeout"."""
    # A blocking tag outranks Question on the same message, so a question
    # given beside Changes-requested or NAK leaves its seat "blocking".
    holding = {(s["seat"], s["message_id"]) for s in seats
               if s["state"] in ("question", "blocking")}
    by_id = {m["id"]: m for m in msgs if m["ok"] and m["id"]}
    tsha = target["sha"] if target else None
    for q in questions:
        if author is not None and q["seat"] == author:
            # The author holds no verdict: its question stands while it
            # is about the current target.
            asked = by_id.get(q["message_id"])
            current = (asked is not None and tsha is not None
                       and asked["sha"] == tsha)
        else:
            current = (q["seat"], q["message_id"]) in holding
        q["open"] = (q["timed_out"] is not True and current
                     and operator_answer(q, msgs) is None)


def parse_overrules(msgs, panel, since=0, advisory=()):
    """Every `Overrule: <message-id>` ruling -> ({overruled id: ruling
    message}, [(seat, reason)]). See the module docstring, "Overrule".
    Only a message at seq >= `since` raises a reason. An advisory @core
    does not rule: its verdict does not count, so neither may its ruling.
    A reason about a ruling on an advisory seat's message is filed under
    that seat, so it lands in advisory_notes: a ruling that fails to
    overturn an advisory verdict blocks nothing."""
    by_id = {m["id"]: m for m in msgs if m["ok"] and m["id"]}
    arbiters = {OPERATOR} | ({ARBITER} if ARBITER in panel
                             and ARBITER not in advisory else set())
    rulings, out = {}, []
    for m in msgs:
        if not m["ok"]:
            continue
        reasons = []
        for line in m["body"].split("\n"):
            line = line.rstrip("\r")
            if QUOTED_RE.match(line) or not line.startswith(OVERRULE_PREFIX):
                continue
            where = f"Overrule in {m['id']} from {m['from']}"
            if m["from"] not in arbiters:
                reasons.append((m["from"], f"{where} ignored: only "
                                f"{' or '.join(sorted(arbiters))} may rule"))
                continue
            mt = OVERRULE_RE.fullmatch(line)
            if not mt:
                reasons.append((m["from"],
                                f"{where} ignored: malformed {clip(line, 80)!r}"))
                continue
            ruled = by_id.get(mt.group(1))
            # A ruling on an advisory seat's message is filed under that
            # seat: see above.
            who = (ruled["from"] if ruled is not None
                   and ruled["from"] in advisory else m["from"])
            why = None
            if ruled is None:
                why = f"no message {mt.group(1)} on the thread"
            elif ruled["seq"] >= m["seq"]:
                why = "it rules on a later message"
            elif ruled["from"] == m["from"]:
                why = "a seat cannot overrule its own verdict"
            elif ruled["from"] not in panel:
                why = f"{ruled['id']} is not a panel seat's"
            elif (m["from"] != OPERATOR and "Question" in ruled["tags"]
                  and OPERATOR in ruled["to"] + ruled["cc"]):
                why = f"a question to {OPERATOR} is the operator's to answer"
            else:
                rulings.setdefault(ruled["id"], m)
            if why:
                reasons.append((who, f"{where} ignored: {why}"))
        if m["seq"] >= since:
            out += reasons
    return rulings, out


def apply_overrule(entry, why, rulings, suite_seats):
    """-> (entry, reason|None): a blocking or question verdict that a
    ruling names is overruled. A suite seat still owes a clean Suite-Run
    on the overruled message, as a positive one does."""
    ruling = rulings.get(entry["message_id"])
    if ruling is None or entry["state"] not in ("blocking", "question"):
        return entry, why
    entry.update(state="overruled", fix_size=None,
                 overruled_by={"seat": ruling["from"], "message_id": ruling["id"]})
    if entry["suite_run"] is not None and entry["seat"] in suite_seats:
        return entry, suite_run_reason(entry["seat"], entry["suite_run"])
    return entry, None


def seat_tokens(msg, name, reasons):
    """The seats an X-Lkml-*-Seats header lists, as '@name' addresses in
    header order, without duplicates. Bare names are accepted."""
    out = []
    for value in header_values(msg, name):
        for tok in value.split(","):
            tok = tok.strip()
            if not tok:
                continue
            addr = tok if tok.startswith("@") else "@" + tok
            if not ADDRESS_RE.match(addr):
                reasons.append(f"malformed {name} address {clip(tok)!r} dropped")
            elif addr not in out:
                out.append(addr)
    return out


def upstream_head(msg):
    """(branch, sha) of the last parseable X-Upstream-Head, or None."""
    found = None
    for v in header_values(msg, "X-Upstream-Head"):
        parsed = parse_target_value(v)
        if parsed is not None:
            found = parsed
    return found


def validate_push(msg, panel, tier):
    """One push's mode -> (mode|None, seats, new_tier|None, malformed|None,
    reasons). `panel` and `tier` are those in force when the push arrived;
    new_tier is set only by a valid escalate."""
    reasons = []
    modes = set(header_values(msg, PUSH_MODE_HEADER))
    if not modes:
        return None, [], None, None, reasons
    mode = next(iter(modes)) if len(modes) == 1 else None
    if mode not in PUSH_MODES:
        shown = " / ".join(repr(clip(v)) for v in sorted(modes))
        bad = (f"{PUSH_MODE_HEADER} {shown} is not carry, recheck or "
               f"escalate; treated as absent")
        return None, [], None, bad, reasons
    if mode == "carry":
        return "carry", [], None, None, reasons
    if mode == "recheck":
        listed = seat_tokens(msg, RECHECK_HEADER, reasons)
        kept = [a for a in listed if a in panel]
        for a in listed:
            if a not in panel:
                reasons.append(f"{RECHECK_HEADER} names {a}, which is not "
                               f"on the panel; dropped")
        if not kept:
            bad = f"{RECHECK_HEADER} names no seat on the panel; treated as absent"
            return None, [], None, bad, reasons
        return "recheck", kept, None, None, reasons
    tiers = set(header_values(msg, TIER_HEADER))
    name = next(iter(tiers)) if len(tiers) == 1 else None
    if name not in TIERS:
        shown = " / ".join(repr(clip(v)) for v in sorted(tiers)) or "none"
        bad = (f"{PUSH_MODE_HEADER} escalate names no usable {TIER_HEADER} "
               f"({shown}); ignored as malformed, treated as absent")
        return None, [], None, bad, reasons
    current = tier["name"]
    if current is not None and TIERS.index(name) < TIERS.index(current):
        bad = (f"{PUSH_MODE_HEADER} escalate names tier {name!r} below the "
               f"current {current!r}; ignored as malformed, treated as absent")
        return None, [], None, bad, reasons
    added = [a for a in seat_tokens(msg, ADD_SEATS_HEADER, reasons)
             if a not in panel]
    reason = tier["reason"]
    for v in header_values(msg, TIER_REASON_HEADER):
        text = first_line(v, TIER_REASON_MAX)
        if text:
            reason = text
            break
    new_tier = {"name": name, "reason": reason, "source": "escalate",
                "message_id": msg["id"]}
    return "escalate", added, new_tier, None, reasons


def parse_pushes(msgs, root_panel, tier):
    """Every upstream-moved mail -> (pushes, effective panel, tier in force,
    reasons). See the module docstring, "Pushes and push modes"."""
    pushes, reasons = [], []
    panel = list(root_panel)
    for m in msgs[1:]:
        if not m["ok"]:
            continue
        head = upstream_head(m)
        if head is None:
            if header_values(m, PUSH_MODE_HEADER):
                reasons.append(
                    f"message seq {m['seq']} ({m['id']}): {PUSH_MODE_HEADER} "
                    f"without a stamped X-Upstream-Head; ignored")
            continue
        mode, seats, new_tier, bad, why = validate_push(m, panel, tier)
        where = f"push seq {m['seq']} ({m['id']}): "
        reasons += [where + w for w in why]
        if bad:
            reasons.append(where + bad)
        if mode == "escalate":
            tier = new_tier
            panel += seats
        pushes.append({"seq": m["seq"], "message_id": m["id"],
                       "sha": head[1], "branch": head[0], "mode": mode,
                       "seats": seats, "tier": tier["name"],
                       "malformed": bad})
    return pushes, panel, tier, reasons


def parse_roster(root):
    """The roster from the thread root -> (roster, reasons)."""
    roster = {"author": None, "panel": [], "secretary": None,
              "version_limit": None, "frozen_head": None,
              "suite": None, "suite_seats": [], "advisory": []}
    reasons = []
    if root is None or not root["ok"]:
        reasons.append("thread root is unreadable; no panel roster")
        return roster, reasons
    seen = {}
    for line in root["body"].split("\n"):
        mt = ROSTER_LINE_RE.match(line.strip(" \t\r"))
        if mt and mt.group(1) not in seen:
            seen[mt.group(1)] = mt.group(2).strip(" \t\r")
    if "Author" in seen:
        roster["author"] = address(seen["Author"], "Author", reasons)
    if "Secretary" in seen:
        roster["secretary"] = address(seen["Secretary"], "Secretary", reasons)
    if "Panel" in seen:
        for tok in seen["Panel"].split(","):
            tok = tok.strip()
            if not tok:
                continue
            addr = address(tok, "Panel", reasons)
            if addr and addr not in roster["panel"]:
                roster["panel"].append(addr)
    if "Version-Limit" in seen:
        roster["version_limit"] = parse_uint(seen["Version-Limit"])
        if roster["version_limit"] is None:
            reasons.append(
                f"roster: malformed Version-Limit "
                f"{clip(seen['Version-Limit'])!r} dropped")
    if "Frozen-Head" in seen:
        if FROZEN_HEAD_RE.match(seen["Frozen-Head"]):
            roster["frozen_head"] = seen["Frozen-Head"].lower()
        else:
            reasons.append(
                f"roster: malformed Frozen-Head {seen['Frozen-Head']!r} dropped")
    if not roster["panel"]:
        reasons.append("no panel roster on the thread root")
    reasons += resolve_suite(roster, seen)
    reasons += resolve_advisory(roster, seen)
    return roster, reasons


def resolve_suite(roster, seen):
    """Suite and Suite-Seats from the root's roster lines -> reasons;
    fills roster["suite"] and roster["suite_seats"]. See the module
    docstring, "Suite"."""
    reasons = []
    if "Suite" in seen:
        if seen["Suite"]:
            roster["suite"] = seen["Suite"]
        else:
            reasons.append("roster: empty Suite value; read as no Suite line")
    if roster["suite"] is None:
        if "Suite-Seats" in seen:
            reasons.append("roster: Suite-Seats without a Suite")
        return reasons
    if "Suite-Seats" not in seen:
        if "@tests" in roster["panel"]:
            roster["suite_seats"] = ["@tests"]
        else:
            reasons.append("roster: Suite: set but no Suite-Seats and "
                           "@tests is not on the panel")
        return reasons
    for tok in seen["Suite-Seats"].split(","):
        tok = tok.strip()
        if not tok:
            continue
        addr = address(tok, "Suite-Seats", reasons)
        if addr is None or addr in roster["suite_seats"]:
            continue
        if addr in roster["panel"]:
            roster["suite_seats"].append(addr)
        else:
            reasons.append(f"roster: Suite-Seats names {addr}, "
                           f"which is not on the panel; dropped")
    if not roster["suite_seats"]:
        reasons.append("roster: Suite: set but Suite-Seats names no seat "
                       "on the panel")
    return reasons


def resolve_advisory(roster, seen):
    """The Advisory line from the root's roster lines -> reasons; fills
    roster["advisory"]. Runs after resolve_suite: a suite seat stays
    gating. See the module docstring, "Advisory"."""
    reasons = []
    if "Advisory" not in seen:
        return reasons
    named = []
    for tok in seen["Advisory"].split(","):
        tok = tok.strip()
        if not tok:
            continue
        addr = address(tok, "Advisory", reasons)
        if addr is None or addr in named:
            continue
        named.append(addr)
        if addr not in roster["panel"]:
            reasons.append(f"roster: Advisory names {addr}, "
                           f"which is not on the panel; dropped")
        elif addr in roster["suite_seats"]:
            reasons.append(f"roster: Advisory names {addr}, which is a "
                           f"suite seat; it stays gating")
        else:
            roster["advisory"].append(addr)
    if roster["panel"] and all(s in roster["advisory"] for s in roster["panel"]):
        reasons.append("roster: Advisory names every panel seat, which "
                       "leaves nobody gating; every seat gates")
        roster["advisory"] = []
    return reasons


def escalated_seats(msgs, pushes):
    """{seat: push message id} for every seat a valid escalate push's
    X-Lkml-Add-Seats names, seated already or not (first push wins)."""
    by_id = {m["id"]: m for m in msgs if m["ok"] and m["id"]}
    out = {}
    for p in pushes:
        if p["mode"] == "escalate" and p["message_id"] in by_id:
            for a in seat_tokens(by_id[p["message_id"]], ADD_SEATS_HEADER, []):
                out.setdefault(a, p["message_id"])
    return out


def opt_int(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        return parse_uint(value)
    return None


def opt_str(value):
    return value if isinstance(value, str) and value != "" else None


def target_label(target):
    """'v3 (a1b2c3d4)', or '(a1b2c3d4)' when the version is unknown."""
    if target is None:
        return "the current target"
    sha8 = target["sha"][:8]
    if target["version"] is None:
        return f"({sha8})"
    return f"v{target['version']} ({sha8})"


def refrozen(target, msgs):
    """Whether `target` is a postmaster re-freeze vouched by the thread:
    set by @postmaster, with a sha some message's stamped X-Upstream-Head
    names. See the module docstring, "Frozen head"."""
    if (target is None or target.get("source") != "postmaster"
            or target.get("set_by") != "@postmaster"):
        return False
    for m in msgs:
        if m["ok"]:
            for v in header_values(m, "X-Upstream-Head"):
                parsed = parse_target_value(v)
                if parsed is not None and parsed[1] == target["sha"]:
                    return True
    return False


def resolve_target(status, msgs):
    """The current review target -> (target|None, reasons). The
    postmaster's is authoritative; the newest X-Review-Target-Set in mail
    is the fallback and the cross-check."""
    reasons = []
    pm_raw = status["review_target"]
    pm = None
    if pm_raw is not None:
        if not isinstance(pm_raw, dict):
            raise InputError("postmaster status: review_target is not an object")
        sha = opt_str(pm_raw.get("sha"))
        if sha is None or not HEX_SHA_RE.match(sha.strip()):
            reasons.append("postmaster review target has no usable sha")
        else:
            pm = {"branch": opt_str(pm_raw.get("branch")),
                  "sha": sha.strip().lower(),
                  "version": opt_int(pm_raw.get("version")),
                  "set_by": opt_str(pm_raw.get("set_by")),
                  "set_at": opt_str(pm_raw.get("set_at")),
                  "source": "postmaster"}

    mail = None
    setters = [m for m in msgs if m["ok"] and header_values(m, "X-Review-Target-Set")]
    if setters:
        newest = setters[-1]
        tgt = single_target_header(newest, "X-Review-Target-Set")
        if tgt is None:
            reasons.append(
                f"unparseable X-Review-Target-Set on message seq {newest['seq']}")
        else:
            mail = {"branch": tgt[0], "sha": tgt[1],
                    "version": int_header(newest, "X-Version"),
                    "set_by": newest["from"] or None,
                    "set_at": opt_str(newest["date"]),
                    "source": "mail"}

    if pm is not None:
        # A re-freeze moves the sha in place and sends no mail; it keeps
        # the version, so only a version mismatch is still a disagreement.
        if (mail is not None and mail["sha"] != pm["sha"]
                and not (refrozen(pm, msgs) and mail["version"] == pm["version"])):
            reasons.append(
                f"postmaster target {target_label(pm)} disagrees with the "
                f"newest X-Review-Target-Set in mail {target_label(mail)}")
        elif (mail is not None and mail["version"] is not None
                and pm["version"] is not None and mail["version"] != pm["version"]):
            reasons.append(
                f"postmaster target says v{pm['version']} but the newest "
                f"X-Review-Target-Set in mail says v{mail['version']}")
        return pm, reasons
    if mail is not None:
        reasons.append("postmaster has no review target; using the newest "
                       "X-Review-Target-Set from mail")
        return mail, reasons
    reasons.append("no review target")
    return None, reasons


def pick_tag(tags):
    for tag in SEVERITY:
        if tag in tags:
            return tag
    return None


def seat_state_of(tag):
    if tag in POSITIVE_TAGS:
        return "positive"
    if tag in BLOCKING_TAGS:
        return "blocking"
    return "question"


def suite_run(status, passed=None, failed=None, detail=None):
    return {"status": status, "passed": passed, "failed": failed,
            "detail": detail}


def parse_fix_size(body):
    """The size a blocking verdict's message states for the fix it asks
    for: xs, s, m or l. A line of its own, key case-sensitive, surrounding
    whitespace ignored; quoted lines never count and the last one wins.
    No such line, or a last one with any other value, is m: an unsized
    blocking review must not get the smallest pipeline."""
    last = None
    for line in body.split("\n"):
        if QUOTED_RE.match(line):
            continue
        line = line.strip(SPACE)
        if line.startswith(FIX_SIZE_PREFIX):
            last = line[len(FIX_SIZE_PREFIX):].strip(SPACE)
    return last if last in FIX_SIZES else "m"


def parse_suite_run(body):
    """The Suite-Run claim a message body makes -> a suite_run object.
    Only non-quoted lines at the left margin count; the last one wins."""
    last = None
    for line in body.split("\n"):
        if QUOTED_RE.match(line):
            continue
        line = line.rstrip("\r")
        if line.startswith(SUITE_RUN_PREFIX):
            last = line
    if last is None:
        return suite_run("missing")
    mt = SUITE_RUN_COUNTS_RE.fullmatch(last)
    if mt:
        n, m = int(mt.group(1)), int(mt.group(2))
        status = "failed" if m else ("clean" if n else "no-tests")
        return suite_run(status, n, m)
    mt = SUITE_RUN_COULD_NOT_RE.fullmatch(last)
    if mt:
        return suite_run("could-not-run",
                         detail=clip((mt.group(1) or "").strip(" \t"), 200) or None)
    return suite_run("malformed", detail=clip(last, 80))


def suite_run_reason(seat, run):
    st = run["status"]
    if st == "clean":
        return None
    if st in ("failed", "no-tests"):
        what = f"{st}: {run['passed']} passed, {run['failed']} failed"
    elif st == "missing":
        what = "missing: no Suite-Run line on the verdict message"
    else:
        what = st + (f": {run['detail']}" if run["detail"] else "")
    return f"{seat} signed off without a clean suite run ({what})"


def posted_versions(msgs):
    """The versions the author posted, oldest first: one per run of
    X-Review-Target-Set messages naming the same sha, at the seq of the
    first. A carry push is not a posted version."""
    out = []
    for m in msgs:
        if not m["ok"]:
            continue
        tgt = single_target_header(m, "X-Review-Target-Set")
        if tgt is None or (out and out[-1]["sha"] == tgt[1]):
            continue
        out.append({"seq": m["seq"], "branch": tgt[0], "sha": tgt[1],
                    "version": int_header(m, "X-Version")})
    return out


def push_permits(push, seat):
    """Does this push let `seat` carry its verdict forward?"""
    if push["mode"] == "carry":
        return True
    return push["mode"] == "recheck" and seat not in push["seats"]


def link_pushes(msgs, roster, pushes, versions, i):
    """The pushes version i of `versions` answers, or None when it answers
    none and so nothing carries into it. A version answers a push when its
    resolved frozen head is that push's stamped head and the push arrived
    between the previous version and it. Every push in the interval counts,
    not only the answered one: a push whose mode withholds a seat's carry
    withholds it however the author later posts."""
    if i <= 0:
        return None
    v, prev = versions[i], versions[i - 1]
    fh, _, _ = resolve_frozen_head(msgs, roster, v)
    if fh is None or fh["source"] != "upstream":
        return None
    q = [p for p in pushes if prev["seq"] < p["seq"] < v["seq"]]
    return q if any(p["sha"] == fh["sha"] for p in q) else None


def ver_label(target):
    """'v3', or '(a1b2c3d4)' when the version is unknown."""
    if target["version"] is not None:
        return f"v{target['version']}"
    return f"({target['sha'][:8]})"


def judge_on(entry, seat, m, tagged, target, suite_seats, source=None,
             answered=None):
    """Fill `entry` from `m`, the seat's latest tagged message on `target`
    -> (entry, reason|None). `source` is the target the verdict was GIVEN on
    when it is being carried forward, else None; `target` is always the
    version being judged. `answered` maps an operator question's message id
    to the id of @operator's answer."""
    tag = pick_tag(m["tags"])
    entry.update(state=seat_state_of(tag), verdict=tag, message_id=m["id"],
                 version=m["version"], sha=m["sha"], carried=source is not None,
                 fix_size=parse_fix_size(m["body"])
                 if tag in BLOCKING_TAGS else None)
    if seat in suite_seats:
        entry["suite_run"] = parse_suite_run(m["body"])
    if entry["state"] == "positive":
        newer = [x for x in tagged if x["seq"] > m["seq"] and x["sha"] is None]
        if newer:
            # A later tagged message about no readable target may be
            # a retraction; "silently vanishes" would be a false green.
            u = newer[-1]
            utag = pick_tag(u["tags"])
            entry.update(state="stale", verdict=utag, message_id=u["id"],
                         version=u["version"], sha=None, carried=False)
            if entry["suite_run"] is not None:
                # The Suite-Run was read off the older message; the
                # entry now names a message that made no such claim.
                entry["suite_run"] = suite_run("missing")
            return entry, (f"{seat}: newer message {u['id']} carries "
                           f"{utag} with no usable X-Review-Target; "
                           f"{tag} on {target_label(source or target)} not trusted")
        if entry["suite_run"] is not None:
            return entry, suite_run_reason(seat, entry["suite_run"])
        return entry, None
    where = ver_label(target)
    carried = f" (carried from {ver_label(source)})" if source else ""
    answer = (answered or {}).get(m["id"]) if tag == "Question" else None
    if answer is not None:
        return entry, (f"{seat}: Question on {where}{carried} answered by "
                       f"{OPERATOR} in {answer}; no verdict from {seat} since")
    what = "unanswered Question" if tag == "Question" else tag
    return entry, f"{seat}: {what} on {where}{carried}"


def unaddressed_seats(seats, msgs, target, since):
    """A (seat, reason) per seat that owes a fresh verdict on `target` but that no
    message since seq `since` (the version's posting) names in To/Cc: the
    postmaster wakes only addressed seats, so nothing will ever wake it."""
    out = []
    for s in seats:
        if s["sha"] == target["sha"] or s["carried"]:
            continue
        if not any(m["ok"] and m["seq"] >= since and s["seat"] in m["to"] + m["cc"]
                   for m in msgs):
            out.append((s["seat"],
                        f"{s['seat']}: owed a verdict on {ver_label(target)}, but "
                        f"nothing since {ver_label(target)} was posted is "
                        f"addressed to it, so nothing will wake it"))
    return out


def failed_for_good(status, seat):
    """-> seat's newest run (a runs[] entry, {} when it has none) when the
    postmaster gave up on its wake, else None. Read as lkml-wake-gate.py's
    rule g reads it, and as fork-sandbox's handoff names a seat under
    "Seats whose wake failed for good": a retries[] entry of state
    exhausted and reason failed, or a seat_notes entry of reason
    retry-exhausted; no live run, no pending retry, no held wake; and a
    newest run that did not end clean (a spent record is kept as history,
    so a clean one means the seat has run since)."""
    name = seat.lstrip("@")

    def mine(r):
        return isinstance(r, dict) and str(r.get("agent") or "").strip().lstrip("@") == name
    retries = [r for r in status.get("retries") or [] if mine(r)]
    if any(r.get("state") == "pending" for r in retries):
        return None
    spent = any(r.get("state") == "exhausted"
                and (r.get("reason") or "failed") == "failed" for r in retries)
    notes = status.get("seat_notes")
    noted = any(n.get("reason") == "retry-exhausted"
                for n in (notes if isinstance(notes, list) else []) if mine(n))
    if not (spent or noted) or any(mine(h) for h in status.get("held") or []):
        return None
    runs = [r for r in status.get("runs") or [] if mine(r)]
    if any(r.get("state") != "harvested" for r in runs):
        return None
    if not runs:
        return {}
    newest = max(runs, key=lambda r: str(r.get("harvested_at") or ""))
    return None if newest.get("outcome") == "clean" else newest


def failed_seats(seats, msgs, status, target):
    """A (seat, reason) per seat that owes a fresh verdict on `target`
    (stale or silent: nothing on it, nothing carried) and whose wake the
    postmaster gave up on (failed_for_good). Nothing wakes such a seat but
    a new message addressed to it, so the reason names it, the version its
    failed run reviewed, and whether anything has addressed it since that
    run's trigger: the seat a stuck panel is actually waiting on."""
    out = []
    for s in seats:
        if s["state"] not in ("stale", "silent"):
            continue
        run = failed_for_good(status, s["seat"])
        if run is None:
            continue
        ver, rsha = opt_int(run.get("review_target_version")), run.get("review_target_sha")
        where = (f" on v{ver}" if ver is not None
                 else f" on ({rsha[:8]})" if isinstance(rsha, str) and rsha else "")
        trig = next((m for m in msgs if m["ok"] and m["id"] == run.get("trigger")), None)
        if trig is None:
            since = f" for good{where}, its retries spent"
        else:
            later = [m for m in msgs if m["ok"] and m["seq"] > trig["seq"]
                     and s["seat"] in m["to"] + m["cc"]]
            since = (f"{where}, and it has not run since {later[0]['id']} "
                     f"addressed it" if later
                     else f"{where} and no version has woken it since")
        out.append((s["seat"], f"{s['seat']} has no verdict on "
                               f"{ver_label(target)}: its wake failed{since}"))
    return out


def judge_seat(seat, msgs, target, suite_seats=(), carry_chain=(),
               recheck=False, answered=None):
    """-> (seat entry, reason|None) for one panel seat. `carry_chain` is
    the targets, nearest first, whose verdicts this seat may carry forward
    onto `target` (see "Pushes and push modes"); empty means the seat owes
    a fresh verdict, and `recheck` says that is because a recheck push
    listed it. `answered` is judge_on's."""
    tsha = target["sha"] if target else None
    mine = [m for m in msgs if m["ok"] and m["from"] == seat]
    tagged = [m for m in mine if m["tags"]]
    on = [m for m in tagged if tsha is not None and m["sha"] == tsha]
    entry = {"seat": seat, "state": "silent", "verdict": None,
             "message_id": None, "version": None, "sha": None,
             "suite_run": suite_run("missing") if seat in suite_seats else None,
             "carried": False, "overruled_by": None, "fix_size": None}
    if on:
        return judge_on(entry, seat, on[-1], tagged, target, suite_seats,
                        answered=answered)
    fallback = dict(entry)
    if tagged:
        m = tagged[-1]
        fallback.update(state="stale", verdict=pick_tag(m["tags"]),
                        message_id=m["id"], version=m["version"], sha=m["sha"])
    for prev in carry_chain:
        given = [m for m in tagged if m["sha"] == prev["sha"]]
        if given:
            return judge_on(entry, seat, given[-1], tagged, target,
                            suite_seats, source=prev, answered=answered)
    if carry_chain:
        return fallback, (f"{seat}: no verdict on {ver_label(target)} and "
                          f"nothing to carry from {ver_label(carry_chain[0])}")
    if recheck:
        return fallback, (f"{seat}: no verdict on {ver_label(target)} "
                          f"(recheck seat; nothing carries)")
    if tagged:
        m = tagged[-1]
        seen = target_label({"sha": m["sha"], "version": m["version"]}) \
            if m["sha"] else "a message with no usable X-Review-Target"
        return fallback, (f"{seat}: verdict is on {seen}, none on "
                          f"{target_label(target)}")
    return fallback, f"{seat}: no verdict on {target_label(target)}"


SEAT_PHRASE = {"blocking": "is blocking", "question": "holds a Question",
               "stale": "is stale", "silent": "is silent",
               "positive": "is positive", "overruled": "is overruled"}


def plural(n, one, many=None):
    return f"{n} {one if n == 1 else (many or one + 's')}"


def parse_trailer(body):
    """The secretary's trailer block -> (fields|None, malformed-reason|None).
    None/None means the body carries no Panel-* line at all."""
    lines = [ln.strip(SPACE) for ln in body.split("\n") if ln.strip(SPACE) != ""]
    if not any(PANEL_KNOWN_RE.match(ln) for ln in lines):
        return None, None
    k = len(lines)
    while k > 0 and PANEL_LINE_RE.match(lines[k - 1]):
        k -= 1
    block = lines[k:]
    if not block:
        return None, "a Panel-* line is not in the last lines of the body"
    if any(PANEL_LINE_RE.match(ln) for ln in lines[:k]):
        return None, "a Panel-* line sits outside the trailing trailer block"
    keys = tuple(ln.split(":", 1)[0] for ln in block)
    vals = [ln.split(":", 1)[1].strip(SPACE) for ln in block]
    if keys not in (SECRETARY_KEYS[:2], SECRETARY_KEYS):
        return None, ("trailer block is not Panel-Version, Panel-Status "
                      "[, Panel-Verdict] in that order")
    fields = {"version": None, "status": None, "verdict": None}
    fields["version"] = parse_uint(vals[0])
    if fields["version"] is None:
        return None, f"Panel-Version {clip(vals[0])!r} is not a number"
    if vals[1] not in ("CONVERGED", "IN-PROGRESS"):
        return None, f"unknown Panel-Status {vals[1]!r}"
    fields["status"] = vals[1]
    if len(vals) == 3:
        if vals[2] not in ("SIGNED-OFF", "RESPIN"):
            return None, f"unknown Panel-Verdict {vals[2]!r}"
        if vals[1] != "CONVERGED":
            return None, "Panel-Verdict present under IN-PROGRESS"
        fields["verdict"] = vals[2]
    elif vals[1] == "CONVERGED":
        return None, "Panel-Status CONVERGED without a Panel-Verdict"
    return fields, None


def verdict_contradiction(verdict, target, frozen_head):
    if frozen_head is not None and target is not None:
        is_head = target["sha"] == frozen_head["sha"]
        where = f"target {target_label(target)}"
        head = f"frozen head ({frozen_head['sha'][:8]})"
        if verdict == "SIGNED-OFF" and not is_head:
            return (f"secretary verdict SIGNED-OFF contradicts {where} "
                    f"(SIGNED-OFF is only possible when the target is the "
                    f"{head})")
        if verdict == "RESPIN" and is_head:
            return (f"secretary verdict RESPIN contradicts {where} "
                    f"(the target is the {head}; nothing to respin)")
        return None
    v = target["version"] if target else None
    if v is None:
        return None
    if verdict == "SIGNED-OFF" and v > 1:
        return (f"secretary verdict SIGNED-OFF contradicts target v{v} "
                f"(SIGNED-OFF is only possible on v1)")
    if verdict == "RESPIN" and v == 1:
        return "secretary verdict RESPIN contradicts target v1 (nothing to respin yet)"
    return None


def keyed_line(body, rx):
    """The value of the first line of `body` that, with surrounding
    whitespace stripped, matches `rx` (a `Key:(.*)` pattern), stripped;
    None when no line does. The key stands alone on its line."""
    for line in body.split("\n"):
        mt = rx.match(line.strip(" \t\r"))
        if mt:
            return mt.group(1).strip(" \t\r")
    return None


def author_covers(msgs, author, sha=None):
    """The messages `author` sent that carry one valid X-Review-Target-Set
    (a cover), oldest first; with `sha`, only those naming that sha."""
    return [m for m in msgs
            if m["ok"] and m["from"] == author
            and (tgt := single_target_header(m, "X-Review-Target-Set"))
            is not None and (sha is None or tgt[1] == sha)]


def resolve_frozen_head(msgs, roster, target):
    """The frozen head of the current target -> ({sha, source}|None,
    reasons, doubt). See the module docstring, "Frozen head". `doubt` is
    None when the value is the one the thread establishes for this target
    (a vouched re-freeze, the author cover's accepted line, or the root's
    own line when no author cover set the target), else one sentence on
    why the returned value is only a fallback."""
    root_sha = roster["frozen_head"]
    fallback = {"sha": root_sha, "source": "root"} if root_sha else None
    author = roster["author"]
    no_root = None if root_sha else "the root has no usable Frozen-Head line"
    if target is None or author is None:
        return fallback, [], "the thread has no review target" \
            if target is None else no_root
    if refrozen(target, msgs):
        return {"sha": target["sha"], "source": "upstream"}, [], None
    covers = author_covers(msgs, author, target["sha"])
    if not covers:
        return fallback, [], no_root
    cover = covers[-1]
    raw = keyed_line(cover["body"], FROZEN_HEAD_LINE_RE)
    if raw is None:
        return fallback, [], (f"the cover (seq {cover['seq']}) that set the "
                              f"target has no Frozen-Head line")
    if not FROZEN_HEAD_RE.match(raw):
        # The root's own malformed line already has a roster reason.
        why = [] if cover is msgs[0] else [
            f"cover seq {cover['seq']}: malformed Frozen-Head "
            f"{clip(raw)!r} ignored"]
        return fallback, why, (f"the cover (seq {cover['seq']}) that set the "
                               f"target has a malformed Frozen-Head line")
    cand = raw.lower()
    if cand == root_sha:
        return {"sha": cand, "source": "root"}, [], None
    for m in msgs:
        if m["ok"] and m["seq"] < cover["seq"]:
            for v in header_values(m, "X-Upstream-Head"):
                parsed = parse_target_value(v)
                if parsed is not None and parsed[1] == cand:
                    return {"sha": cand, "source": "upstream"}, [], None
    return fallback, [f"cover Frozen-Head {cand[:8]} is not a stamped "
                      f"X-Upstream-Head on this thread"], (
        f"the cover (seq {cover['seq']}) that set the target names a "
        f"Frozen-Head that is not a stamped X-Upstream-Head")


def carry_chain(seat, msgs, roster, pushes, versions, cur, synthetic):
    """-> (targets, rechecked): the earlier versions, nearest first, whose
    verdicts `seat` may carry forward onto version `cur`. A link in the
    chain exists while the version answers pushes that all let the seat
    carry; a synthetic carry version is all carry pushes by construction.
    rechecked says the walk stopped at the current version because a
    recheck push listed the seat."""
    chain, rechecked, i = [], False, cur
    while i is not None and i > 0:
        q = [] if (synthetic and i == cur) \
            else link_pushes(msgs, roster, pushes, versions, i)
        if q is None:
            break
        if not all(push_permits(p, seat) for p in q):
            rechecked = i == cur and any(
                p["mode"] == "recheck" and seat in p["seats"] for p in q)
            break
        chain.append(versions[i - 1])
        i -= 1
    return chain, rechecked


def respin_taken_candidate(pushes, versions, cur):
    """-> the push that took posted version `cur`'s review target
    unchanged, or None. Some push since `cur` is that push when none since
    is an escalate, its stamped head IS the posted target's sha, and every
    push after it (it is the newest such one) is a carry (a pure rebase of
    the taken content). Whether the version had converged RESPIN by then
    is converged_respin's to say."""
    q = [p for p in pushes if p["seq"] > versions[cur]["seq"]]
    if not q or any(p["mode"] == "escalate" for p in q):
        return None
    sha = versions[cur]["sha"]
    k = next((i for i in range(len(q) - 1, -1, -1) if q[i]["sha"] == sha),
             None)
    if k is None or any(p["mode"] != "carry" for p in q[k + 1:]):
        return None
    return q[k]


def converged_respin(msgs, roster, panel, pushes, versions, cur, posted,
                     frozen_head, suite_seats, answered, questions, advisory,
                     done_states, before):
    """Had posted version `cur` converged RESPIN before seq `before` (the
    taking push): judged on the messages before it alone (`msgs` and
    `answered` come from build_state's as_of_push, so a question settled
    or timed out only after the push still holds its seat), the secretary's
    newest trailer on it CONVERGED / RESPIN, that RESPIN not contradicting
    the version's own frozen head `frozen_head`, no gating ruling error
    since the version was posted, every gating seat of `panel` settled
    on it (as if no push had followed) with nothing outstanding, and no
    question of the Author's on it open (`questions`, also as_of_push's:
    not timed out and not answered by the push, so the answer cannot ask
    for content the push kept)? Messages after the push are the carry
    version's to judge: a later objection blocks there, and a later
    trailer or withdrawal cannot qualify it."""
    msgs = [m for m in msgs if m["seq"] < before]
    sec, _ = judge_secretary(msgs, roster, posted)
    if not (sec and sec["on_target"] and sec["status"] == "CONVERGED"
            and sec["verdict"] == "RESPIN"):
        return False
    if verdict_contradiction("RESPIN", posted, frozen_head):
        return False
    rulings, errors = parse_overrules(msgs, panel, versions[cur]["seq"],
                                      advisory)
    if any(seat not in advisory for seat, _ in errors):
        return False
    author = roster["author"]
    if author is not None:
        mark_open_questions(questions, [], msgs, author, posted)
        if any(q["open"] for q in questions if q["seat"] == author):
            return False
    gating = [a for a in panel if a not in advisory]
    for seat in gating:
        chain, rechecked = carry_chain(seat, msgs, roster, pushes, versions,
                                       cur, False)
        entry, why = judge_seat(seat, msgs, posted, suite_seats, chain,
                                rechecked, answered)
        entry, why = apply_overrule(entry, why, rulings, suite_seats)
        if entry["state"] not in done_states or why:
            return False
    return bool(gating)


def carry_overlay(msgs, pushes, versions, cur, target, frozen_head,
                  taken=False):
    """-> (target, frozen_head, carry_from). When every push since the
    current posted version was a carry (so nobody was asked to look at
    anything) and the newest is not already that version's frozen head,
    the PR is on a synthetic carry version: its target AND frozen head are
    the newest push's stamped head (a carry does not move the postmaster's
    review target; only the author's post does), numbered one past the
    posted version per push (every human push counts). carry_from is the
    posted target the verdicts carry from, None when no overlay applies.
    `taken` says the human took a converged RESPIN's target unchanged
    (respin_taken_candidate and converged_respin): the overlay then
    applies whatever the pushes' modes, with source "respin-taken"."""
    q = [p for p in pushes if p["seq"] > versions[cur]["seq"]]
    if not taken and (not q or any(p["mode"] != "carry" for p in q)):
        return target, frozen_head, None
    newest = q[-1]
    if (not taken and frozen_head is not None
            and frozen_head["sha"] == newest["sha"]):
        return target, frozen_head, None
    mail = next(m for m in msgs if m["seq"] == newest["seq"])
    version = target["version"]
    synthetic = {"branch": newest["branch"], "sha": newest["sha"],
                 "version": None if version is None else version + len(q),
                 "set_by": mail["from"] or None,
                 "set_at": opt_str(mail["date"]),
                 "source": "respin-taken" if taken else "carry"}
    return (synthetic, {"sha": newest["sha"], "source": "upstream"},
            {"sha": target["sha"], "version": target["version"]})


def unanswered_push(msgs, frozen_head):
    """-> reasons. The newest X-Upstream-Head on the thread is the PR's
    current head; when it is not the resolved frozen head, the human
    author's newest push has not been posted as a version, and whatever the
    panel signed off is not the PR as it now stands."""
    newest = None
    for m in msgs:
        if not m["ok"]:
            continue
        for v in header_values(m, "X-Upstream-Head"):
            parsed = parse_target_value(v)
            if parsed is not None:
                newest = (m["seq"], parsed[1])
    if newest is None:
        return []
    if frozen_head is not None and frozen_head["sha"] == newest[1]:
        return []
    have = frozen_head["sha"][:8] if frozen_head else "none"
    return [f"the human author's newest push {newest[1][:8]} (seq {newest[0]}) "
            f"is not the frozen head of the current target ({have}): "
            f"no version has been posted for it"]


def judge_secretary(msgs, roster, target, carry_from=None):
    """-> (secretary entry|None, reasons). `carry_from` is the version a
    carry push moved on from: a secretary trailer that is on THAT version
    carries forward (nobody is woken to write a fresh one)."""
    sec = roster["secretary"]
    if sec is None:
        return None, ["roster has no usable Secretary"]
    cands = [m for m in msgs
             if m["ok"] and m["from"] == sec and parse_trailer(m["body"]) != (None, None)]
    if not cands:
        return None, [f"secretary {sec} has not reported a Panel-Status"]
    m = cands[-1]
    fields, bad = parse_trailer(m["body"])
    entry = {"message_id": m["id"], "version": None, "status": None,
             "verdict": None, "on_target": False, "malformed": bad,
             "carried": False}
    if bad:
        return entry, [f"secretary {sec} message {m['id']}: malformed trailer: {bad}"]
    entry.update(fields)
    reasons = []

    def on(t):
        return (t is not None and m["sha"] == t["sha"]
                and t["version"] is not None and fields["version"] == t["version"])

    entry["on_target"] = on(target)
    if not entry["on_target"] and on(carry_from):
        entry.update(on_target=True, carried=True)
    if not entry["on_target"]:
        said = f"v{fields['version']}" + (f" ({m['sha'][:8]})" if m["sha"] else "")
        reasons.append(f"secretary's Panel-Status is for {said}, "
                       f"not the current target {target_label(target)}")
    elif fields["status"] != "CONVERGED":
        reasons.append("secretary says IN-PROGRESS")
    return entry, reasons


def postmaster_facts(status):
    reasons = []
    unrouted = opt_int(status["unrouted"])
    live = pending = 0
    for r in status["runs"]:
        state = r.get("state") if isinstance(r, dict) else None
        if state == "harvested":
            continue
        live += 1
        if state != "live":
            rid = r.get("run_id") if isinstance(r, dict) else None
            reasons.append(f"run {rid}: unrecognized state {state!r}, treated as live")
    for r in status["retries"]:
        state = r.get("state") if isinstance(r, dict) else "unreadable"
        if state in (None, "exhausted", "recovered"):
            continue
        pending += 1
        if state != "pending":
            agent = r.get("agent") if isinstance(r, dict) else None
            reasons.append(
                f"retry for {agent}: unrecognized state {state!r}, treated as pending")
    held = len(status["held"])
    flag = status["flag"]
    flag_reason = None
    if isinstance(flag, dict):
        flag_reason = opt_str(flag.get("reason"))
    elif flag is not None:
        flag_reason = opt_str(flag)
    if unrouted is None:
        reasons.append("postmaster unrouted count is unreadable")
    elif unrouted:
        reasons.append(plural(unrouted, "unrouted message"))
    if live:
        reasons.append(plural(live, "live run"))
    if pending:
        reasons.append(plural(pending, "pending retry", "pending retries"))
    if held:
        reasons.append(plural(held, "held seat"))
    if flag is not None:
        reasons.append("the thread is flagged for the operator"
                       + (f": {flag_reason}" if flag_reason else ""))
    facts = {"quiescent": unrouted == 0 and not live and not pending and not held,
             "flagged": flag is not None, "flag_reason": flag_reason,
             "live_runs": live, "pending_retries": pending, "held": held,
             "unrouted": unrouted}
    budget, spawns = status.get("budget"), status.get("spawns_total")
    facts.update(
        budget=budget if isinstance(budget, int)
        and not isinstance(budget, bool) else None,
        budget_source=opt_str(status.get("budget_source")),
        spawns_total=spawns if isinstance(spawns, int)
        and not isinstance(spawns, bool) else None,
        grant_mode=opt_str(status.get("grant_mode")))
    return facts, reasons


def seat_note_lines(status, advisory):
    """The postmaster's seat_notes for the seats in `advisory`, oldest
    first, as advisory_notes lines. A note of any other seat is left out."""
    out = []
    for n in status.get("seat_notes") or []:
        if not (isinstance(n, dict) and isinstance(n.get("agent"), str)):
            continue
        seat = "@" + n["agent"]
        if seat not in advisory:
            continue
        run = f" (run {n['run_id']})" if isinstance(n.get("run_id"), str) else ""
        out.append(f"{seat}: postmaster note {opt_str(n.get('reason'))} "
                   f"at {opt_str(n.get('at'))}{run}")
    return out


def upstream_state_of(status):
    u = status.get("upstream_state")
    if not isinstance(u, dict):
        return None
    return {"state": opt_str(u.get("state")),
            "message_id": opt_str(u.get("message_id")),
            "at": opt_str(u.get("at"))}


def covers_of(msgs, roster):
    """One entry per author cover, in thread order: whether the cover's
    Described-Tip line (the branch as the last leg left it) is the sha of
    its own X-Review-Target-Set. A cover without the line is matches=None,
    not a mismatch. Reporting only."""
    if roster["author"] is None:
        return []
    out = []
    for m in author_covers(msgs, roster["author"]):
        sha = single_target_header(m, "X-Review-Target-Set")[1]
        raw = keyed_line(m["body"], DESCRIBED_TIP_LINE_RE)
        tip = None if raw is None else clip(raw.lower(), 64)
        matches = None if raw is None else raw.lower() == sha
        out.append({
            "version": int_header(m, "X-Version"), "message_id": m["id"],
            "sha": sha, "described_tip": tip, "matches": matches,
            "note": None if matches is not False else (
                f"cover {m['id']}: Described-Tip {tip} is not its "
                f"X-Review-Target {sha}")})
    return out


def newest_unanswered_push(msgs, roster, pushes):
    """The newest push that is not a carry and that no later cover from the
    author answers (a cover whose first Frozen-Head line is the push's sha),
    else None. See "Integration wake"."""
    p = next((p for p in reversed(pushes) if p["mode"] != "carry"), None)
    if p is None:
        return None
    for m in author_covers(msgs, roster["author"]):
        if m["seq"] > p["seq"]:
            raw = keyed_line(m["body"], FROZEN_HEAD_LINE_RE)
            if raw is not None and raw.lower() == p["sha"]:
                return None
    return p


def owed_on_posted(msgs, roster, pushes, posted_seq, root_advisory,
                   versions, cur):
    """The seats owed on the current version as it was posted: the root's
    panel and the seats escalate pushes before the posting added, less
    the seats advisory then; when the version answers recheck pushes only
    (carries aside), only the seats those pushes listed, together with
    any unlisted seat that has no verdict to carry forward (persona step
    6: a seat with none owes one). An escalate push that arrived later
    excuses only a seat it adds; a seat already owed stays owed."""
    before = [p for p in pushes if p["seq"] < posted_seq]
    panel = list(roster["panel"])
    for p in before:
        if p["mode"] == "escalate":
            panel += [a for a in p["seats"] if a not in panel]
    escalated = escalated_seats(msgs, before)
    owed = [a for a in panel if a not in root_advisory or a in escalated]
    q = link_pushes(msgs, roster, pushes, versions, cur) \
        if cur is not None else None
    asked = [p for p in q or () if p["mode"] != "carry"]
    if asked and all(p["mode"] == "recheck" for p in asked):
        def carries(seat):
            chain, _ = carry_chain(seat, msgs, roster, pushes, versions,
                                   cur, False)
            shas = {v["sha"] for v in chain}
            return any(m["ok"] and m["from"] == seat and m["tags"]
                       and m["sha"] in shas for m in msgs)
        owed = [a for a in owed
                if any(a in p["seats"] for p in asked) or not carries(a)]
    return owed


def integration_of(msgs, roster, pushes, posted, posted_seq, owed_seats):
    """-> (push, why not): the push the author's next wake integrates, when
    that wake is an integration wake, else None. The persona's checklist
    ("Has the human author pushed?") is the spec: (a) the newest push that
    is not a carry, (b) unanswered, (c) every owed seat (owed_on_posted)
    has replied on the current version, or the author has already asked
    the secretary for it. Replied is receipt (step 4): a valid message
    from the seat carrying the posted version's X-Version (its
    X-Review-Target when the version is unknown), whatever it says."""
    p = newest_unanswered_push(msgs, roster, pushes)
    if p is None:
        return None
    n = posted["version"] if posted else None
    tsha = posted["sha"] if posted else None

    def replied(seat):
        return any(m["ok"] and m["from"] == seat
                   and (m["version"] == n if n is not None
                        else tsha is not None and m["sha"] == tsha)
                   for m in msgs)
    sec = roster["secretary"]
    asked = sec is not None and any(
        m["ok"] and m["from"] == roster["author"] and m["seq"] > posted_seq
        and sec in m["to"] + m["cc"] for m in msgs)
    if all(replied(a) for a in owed_seats) or asked:
        return p
    return None


def author_wake_of(msgs, roster, pushes, posted, gating, floor, floor_doubt,
                   posted_seq, owed_seats):
    """What the spawner needs to know about the author's next wake, as the
    thread stands (the gate decides whether the wake happens, and which
    of these it hands over). None when the thread has no author."""
    if roster["author"] is None:
        return None
    sizes = [s["fix_size"] for s in gating if s["fix_size"] in FIX_SIZES]
    p = integration_of(msgs, roster, pushes, posted, posted_seq, owed_seats)
    full = p is not None and FROZEN_HEAD_RE.match(p["sha"]) is not None
    return {
        "fix_size": max(sizes, key=FIX_SIZES.index) if sizes else None,
        "floor": floor["sha"] if floor_doubt is None and floor else None,
        "floor_note": floor_doubt,
        "integration": p is not None,
        "push": p["message_id"] if p else None,
        "checkout": p["sha"] if full else None,
        "checkout_note": (f"the pushed sha {p['sha']} is not a full sha"
                          if p is not None and not full else None),
    }


def parse_ensemble_opt_in(root, child):
    """The root's X-Lkml-Ensemble -> (required, reasons). Any value but
    exactly `required` is a reason and still requires the pass (fail
    closed). On a sub-panel root the header is a reason and nothing else."""
    if root is None or not root["ok"]:
        return False, []
    vals = set(header_values(root, ENSEMBLE_HEADER))
    if not vals:
        return False, []
    shown = " / ".join(repr(clip(v)) for v in sorted(vals))
    if child:
        return False, [f"root {ENSEMBLE_HEADER} {shown} on a sub-panel is "
                       f"ignored: an ensemble pass gates a main thread"]
    if vals == {"required"}:
        return True, []
    return True, [f"root {ENSEMBLE_HEADER} {shown} is not 'required'; the "
                  f"ensemble pass is required anyway"]


def plain_lines(body):
    """A body's non-empty, unquoted lines, surrounding whitespace stripped."""
    return [ln.strip(SPACE) for ln in body.split("\n")
            if ln.strip(SPACE) != "" and not QUOTED_RE.match(ln)]


def parse_ensemble_markers(msgs):
    """-> (markers, ignored). A marker is X-Lkml-Ensemble-Started:
    <child thread> <sha> <attempt> on a message from exactly
    @ensemble-opener; `ignored` says why each other one did not count."""
    markers, ignored = [], []
    for m in msgs[1:]:
        if not m["ok"]:
            continue
        vals = set(header_values(m, ENSEMBLE_STARTED_HEADER))
        if not vals:
            continue
        where = f"message seq {m['seq']} ({m['id']})"
        if m["from"] != ENSEMBLE_OPENER:
            ignored.append(f"{where} from {clip(m['from'] or 'an unknown sender')} "
                           f"carries {ENSEMBLE_STARTED_HEADER}; only "
                           f"{ENSEMBLE_OPENER}'s counts; ignored")
            continue
        parts = next(iter(vals)).split() if len(vals) == 1 else []
        attempt = parse_uint(parts[2]) if len(parts) == 3 else None
        if (len(parts) != 3 or not THREAD_ID_RE.fullmatch(parts[0])
                or not FROZEN_HEAD_RE.match(parts[1])
                or attempt is None or attempt < 1):
            shown = " / ".join(repr(clip(v)) for v in sorted(vals))
            ignored.append(f"ensemble marker {where}: {shown} is not "
                           f"'<child thread> <full sha> <attempt>'; ignored")
            continue
        markers.append({"seq": m["seq"], "message_id": m["id"],
                        "child": parts[0], "sha": parts[1].lower(),
                        "attempt": attempt, "date": parse_when(m["date"])})
    return markers, ignored


def item_key(kind, n):
    return f"{kind}{int(n)}"


def item_order(ids):
    return sorted(ids, key=lambda i: int(i[1:]))


def parse_ensemble_body(body):
    """A digest body -> (B ids, Q ids, Digest-Blocking N|None, incomplete
    seats, malformed-reason|None)."""
    blocking, questions, counts, incomplete = set(), set(), [], []
    for ln in plain_lines(body):
        mt = DIGEST_ITEM_RE.fullmatch(ln)
        if mt and mt.group(1) == "B":
            blocking.add(item_key("B", mt.group(2)))
        elif mt and mt.group(1) == "Q":
            questions.add(item_key("Q", mt.group(2)))
        if ln.startswith(DIGEST_BLOCKING_PREFIX):
            counts.append(ln)
        if ln.startswith(DIGEST_INCOMPLETE_PREFIX):
            for tok in re.split(r"[," + SPACE + "]+",
                                ln[len(DIGEST_INCOMPLETE_PREFIX):]):
                if tok and tok not in incomplete:
                    incomplete.append(tok)
    n, bad = None, None
    parsed = {DIGEST_BLOCKING_RE.fullmatch(c) for c in counts}
    values = {int(p.group(1)) for p in parsed if p}
    if not counts:
        bad = "no Digest-Blocking line"
    elif None in parsed or len(values) != 1:
        bad = "Digest-Blocking is not one number"
    else:
        n = next(iter(values))
        if n != len(blocking):
            bad = (f"Digest-Blocking: {n} but {plural(len(blocking), 'B item')}")
    return item_order(blocking), item_order(questions), n, incomplete, bad


def ensemble_base(msgs, frozen_head):
    """-> (base sha|None, why-null|None, the message that set the frozen
    head|None): the Base: line of that message (the root, or the newest
    push naming it)."""
    if frozen_head is None:
        return None, "no frozen head is known", None
    if frozen_head["source"] == "root":
        src = msgs[0] if msgs and msgs[0]["ok"] else None
        what = "the root"
    else:
        src = None
        for m in msgs:
            head = upstream_head(m) if m["ok"] else None
            if head is not None and head[1] == frozen_head["sha"]:
                src = m
        what = (f"the push (seq {src['seq']})" if src else
                f"no push names {frozen_head['sha'][:8]}")
    if src is None:
        return None, what, None
    raw = keyed_line(src["body"], BASE_LINE_RE)
    if raw is None:
        return None, f"{what} has no Base: line", src
    if not FROZEN_HEAD_RE.match(raw):
        return None, f"{what} has a malformed Base: {clip(raw)!r}", src
    return raw.lower(), None, src


def ensemble_digest_rulings(msgs, roster, panel, by_child):
    """The gate's Digest-Overrule matching -> (overrules, matched).

    overrules: @operator's unquoted `Digest-Overrule:` lines, in thread
    order then line order, each {"target" (the digest id as written),
    "id" (B<n>), "message_id", "reason"}. matched: one tuple per ensemble
    digest (a relayed digest whose X-Lkml-Sub-Panel is a marker's child,
    from neither a seat nor @operator), in thread order: (message,
    child thread, its X-Lkml-Digest-Of or None, parse_ensemble_body's
    result, {B id: index in overrules of the first line that closes
    it}). A line closes a B when it names the digest's relayed id or its
    X-Lkml-Digest-Of and the digest has that B. lkml-prior-rulings.py
    reads this too, so its ruling list is the gate's."""
    seats = set(panel) | {s for s in (roster["author"], roster["secretary"]) if s}
    overrules = []
    for m in msgs:
        if not (m["ok"] and m["from"] == OPERATOR):
            continue
        for ln in plain_lines(m["body"]):
            mt = DIGEST_OVERRULE_RE.fullmatch(ln)
            if mt:
                overrules.append({"target": mt.group(1),
                                  "id": item_key("B", mt.group(2)),
                                  "message_id": m["id"],
                                  "reason": mt.group(3)})
    matched = []
    for m in msgs[1:]:
        if not m["ok"] or m["from"] in seats or m["from"] == OPERATOR:
            continue
        subs = set(header_values(m, SUB_PANEL_HEADER))
        if len(subs) != 1 or next(iter(subs)) not in by_child:
            continue
        child_id = next(iter(subs))
        of = set(header_values(m, DIGEST_OF_HEADER))
        digest_of = next(iter(of)) if len(of) == 1 else None
        parsed = parse_ensemble_body(m["body"])
        ruled = {}
        for i, o in enumerate(overrules):
            if (o["target"] in (m["id"], digest_of) and o["id"] in parsed[0]
                    and o["id"] not in ruled):
                ruled[o["id"]] = i
        matched.append((m, child_id, digest_of, parsed, ruled))
    return overrules, matched


def ensemble_of(msgs, roster, panel, frozen_head, secretary, now):
    """The ensemble pass for the frozen head -> (ensemble object, gate),
    `gate` holding what the status step needs and nothing reported. See
    the module docstring, "Ensemble pass"."""
    sha = frozen_head["sha"] if frozen_head else None
    base, base_why, head_msg = ensemble_base(msgs, frozen_head)
    markers, ignored = parse_ensemble_markers(msgs)
    by_child = {}
    for mk in markers:
        by_child[mk["child"]] = mk
    author = roster["author"]
    overrules, matched = ensemble_digest_rulings(msgs, roster, panel, by_child)
    waivers = []
    for m in msgs:
        if not (m["ok"] and m["from"] == OPERATOR):
            continue
        for ln in plain_lines(m["body"]):
            mt = DIGEST_WAIVE_RE.fullmatch(ln)
            if mt and sha is not None and sha.startswith(mt.group(1).lower()):
                waivers.append(m["id"])

    digests, overruled = [], []
    for m, child_id, digest_of, (blocking, questions, n, incomplete, bad), \
            ruled_at in matched:
        ruled = {b: overrules[i]["message_id"] for b, i in ruled_at.items()}
        overruled += [{"id": b, "digest": m["id"], "message_id": ruled[b]}
                      for b in item_order(ruled)]
        later = [x for x in msgs if x["ok"] and x["seq"] > m["seq"]
                 and author is not None and x["from"] == author]
        answered = {item_key("Q", mt.group(1)) for x in later
                    for ln in plain_lines(x["body"])
                    if (mt := DIGEST_ANSWER_RE.match(ln))}
        covered = any(header_values(x, "X-Version") for x in later)
        b_open = [b for b in blocking if b not in ruled]
        q_open = [q for q in questions if q not in answered]
        digests.append({
            "message_id": m["id"], "digest_of": digest_of,
            "child_thread": child_id, "sha": m["sha"],
            "attempt": by_child[child_id]["attempt"],
            "blocking": blocking, "questions": questions,
            "incomplete": incomplete, "malformed": bad,
            "blocking_open": b_open, "questions_open": q_open,
            "owed": (not incomplete and bad is None
                     and (bool(b_open and not covered) or bool(q_open))),
            "_n": n})

    on_sha = sorted((mk for mk in markers if sha is not None and mk["sha"] == sha),
                    key=lambda mk: (mk["attempt"], mk["seq"]))
    marker = on_sha[-1] if on_sha else None
    counted = None
    if marker is not None:
        mine = [d for d in digests
                if d["child_thread"] == marker["child"] and d["sha"] == sha]
        counted = mine[-1] if mine else None

    # The clock: the later of the secretary's on-target CONVERGED
    # SIGNED-OFF message and the newest marker for the sha.
    sec_at = None
    if (secretary is not None and secretary["on_target"]
            and secretary["status"] == "CONVERGED"
            and secretary["verdict"] == "SIGNED-OFF"):
        sm = next((m for m in msgs if m["ok"] and m["id"] == secretary["message_id"]),
                  None)
        sec_at = parse_when(sm["date"]) if sm else None
    # A carry version keeps an older version's trailer: the convergence on
    # this head is no older than the push that set it.
    head_at = parse_when(head_msg["date"]) if head_msg else None
    if sec_at is not None and head_at is not None:
        sec_at = max(sec_at, head_at)
    starts = [t for t in (sec_at, marker["date"] if marker else None) if t]
    clock_from = max(starts) if starts else None
    run_out = (clock_from is not None
               and now >= clock_from + timedelta(minutes=ENSEMBLE_CLOCK_MINUTES))

    cause = None
    if waivers:
        state = "waived"
    elif marker is None and run_out:
        state, cause = "failed", (f"never started: no "
                                  f"{ENSEMBLE_STARTED_HEADER} from "
                                  f"{ENSEMBLE_OPENER} "
                                  f"{ENSEMBLE_CLOCK_MINUTES} minutes after "
                                  f"{stamp(clock_from)}")
    elif marker is None:
        state = "missing"
    elif counted is not None:
        if counted["incomplete"]:
            state, cause = "failed", ("incomplete seats: "
                                      + ", ".join(counted["incomplete"]))
        elif counted["malformed"]:
            state, cause = "failed", "malformed digest: " + counted["malformed"]
        else:
            state = "finished"
    elif run_out:
        state, cause = "failed", (f"timeout: no digest "
                                  f"{ENSEMBLE_CLOCK_MINUTES} minutes after "
                                  f"{stamp(clock_from)}")
    else:
        state = "running"

    ens = {
        "sha": sha, "base": base, "state": state,
        "attempt": marker["attempt"] if marker else None,
        "child_thread": marker["child"] if marker else None,
        "started_at": stamp(marker["date"]) if marker and marker["date"] else None,
        "clock_from": stamp(clock_from) if clock_from else None,
        "digest_message_id": counted["message_id"] if counted else None,
        "digest_blocking": counted["_n"] if counted else None,
        "blocking_open": list(counted["blocking_open"]) if counted else [],
        "questions_open": list(counted["questions_open"]) if counted else [],
        "overruled": overruled,
        "waived_by": waivers[0] if waivers else None,
        "digests": [{k: v for k, v in d.items() if k != "_n"} for d in digests],
    }
    gate = {"cause": cause, "run_out": run_out, "base_why": base_why,
            "ignored": ignored}
    return ens, gate


def ensemble_gate(ens, gate):
    """A would-be CONVERGED/SIGNED-OFF on an opted-in thread -> (status
    word|None, pending_reason|None, reasons). None keeps CONVERGED when
    reasons is empty; reasons alone make it IN-PROGRESS or STALLED."""
    sha8 = ens["sha"][:8] if ens["sha"] else "none"
    state = ens["state"]
    if state == "waived":
        return None, None, []
    base = ([f"ensemble pass base is unknown: {gate['base_why']}"]
            if ens["base"] is None else [])
    clock = (f" (clock from {ens['clock_from']}, "
             f"{ENSEMBLE_CLOCK_MINUTES} minutes)" if ens["clock_from"] else "")
    if state == "missing":
        why = (f"no {ENSEMBLE_STARTED_HEADER} from {ENSEMBLE_OPENER} for "
               f"{sha8}" if ens["sha"] else
               "no frozen head is known, so no pass can start")
        return "PENDING", "ensemble-pass-missing", [
            f"awaiting the ensemble pass on {sha8}: {why}{clock}"
        ] + base + gate["ignored"]
    if state == "running":
        return "PENDING", "ensemble-pass-running", [
            f"awaiting the ensemble pass on {sha8}: attempt {ens['attempt']} "
            f"(child {ens['child_thread']}) has relayed no digest yet{clock}"
        ] + base
    if state == "failed" and ens["attempt"] is None:
        return "FAILED", None, [
            f"ensemble pass did not finish on {sha8}: {gate['cause']}{clock}"
        ] + base + gate["ignored"]
    if state == "failed":
        return "FAILED", None, [
            f"ensemble pass did not finish on {sha8} (attempt "
            f"{ens['attempt']}): {gate['cause']}"] + base
    parts = []
    if ens["blocking_open"]:
        parts.append(", ".join(ens["blocking_open"]) + " open")
    if ens["questions_open"]:
        parts.append(", ".join(ens["questions_open"]) + " unanswered")
    return None, None, ([f"ensemble digest {ens['digest_message_id']}: "
                         + "; ".join(parts)] if parts else []) + base


def build_state(export, status, now):
    if not isinstance(export, dict) or not isinstance(export.get("thread"), str) \
            or not isinstance(export.get("messages"), list):
        raise InputError("mail export is not a thread object "
                         "(want 'thread' and 'messages')")
    if not isinstance(status, dict) or not isinstance(status.get("thread"), str):
        raise InputError("postmaster status is not a thread object "
                         "(want 'thread')")
    for key in ("unrouted", "flag", "review_target", "runs", "retries", "held"):
        if key not in status:
            raise InputError(f"postmaster status is missing '{key}'")
    for key in ("runs", "retries", "held"):
        if not isinstance(status[key], list):
            raise InputError(f"postmaster status: '{key}' is not a list")
    if export["thread"] != status["thread"]:
        raise InputError(
            f"thread ids disagree: export is {export['thread']!r}, "
            f"postmaster status is {status['thread']!r}")

    msgs = sorted((normalize_message(r) for r in export["messages"]),
                  key=lambda m: m["seq"])
    reasons = []
    root = msgs[0] if msgs else None
    if root is None:
        reasons.append("the thread has no messages")
    roster, roster_reasons = parse_roster(root)
    reasons += roster_reasons
    child, parent_thread, parent_reasons = parse_parent_thread(root)
    reasons += parent_reasons
    if child and roster["author"] is not None:
        reasons.append(f"a sub-panel root names an Author ({roster['author']}); "
                       f"a sub-panel has no author")
    # What a gating seat must hold for the panel to be done: on a main
    # thread a settled verdict, on a sub-panel any verdict at all.
    done_states = ANSWERED_STATES if child else SETTLED_STATES
    ens_required, ens_reasons = parse_ensemble_opt_in(root, child)
    reasons += ens_reasons
    tier, tier_reasons = parse_tier(root)
    reasons += tier_reasons
    pushes, panel, tier, push_reasons = parse_pushes(msgs, roster["panel"], tier)
    reasons += push_reasons
    # Advisory seats are judged like any other, but whatever they do or
    # fail to do goes to advisory_notes, never to reasons. An escalate
    # push asked for a seat's verdict on purpose, so it gates.
    notes = []
    escalated = escalated_seats(msgs, pushes)
    root_advisory = list(roster["advisory"])
    for a in roster["advisory"]:
        if a in escalated:
            notes.append(f"{a}: named on Advisory, but push {escalated[a]} "
                         f"escalated it in; it gates")
    roster["advisory"] = [a for a in roster["advisory"] if a not in escalated]
    advisory = set(roster["advisory"])
    notes += seat_note_lines(status, advisory)

    def note_or_reason(seat, why):
        (notes if seat in advisory else reasons).append(why)
    source, source_reasons = parse_suite_source(root)
    reasons += source_reasons
    trusted, from_reasons = parse_ci_from(root)
    reasons += from_reasons
    ci_records, ci_mail_reasons = parse_ci_mails(msgs, source == "ci", trusted)
    reasons += ci_mail_reasons
    timeout, timeout_reasons = parse_question_timeout(root)
    reasons += timeout_reasons
    askers = panel + ([roster["author"]] if roster["author"] else [])
    # The two question passes below drop tags IN PLACE, judged on the whole
    # thread at `now`; converged_respin must see the thread as it stood at
    # the taking push, so it starts again from these tags (as_of_push).
    tags_before = {m["seq"]: list(m["tags"]) for m in msgs}

    def as_of_push(seq):
        """-> (messages before seq, {question id: answer id}, questions),
        every question judged on those messages alone, its timeout at seq's
        date. Only a run harvested at or before that date can settle a
        question: one that ended silent after the push, or is still in
        flight (no readable harvested_at), had shown nothing at the push.
        A push whose Date cannot be read admits no run at all and times
        out no question: measured at `now` instead, the snapshot would age
        on every read until a question open at the push lapsed."""
        pre = [dict(m, tags=list(tags_before[m["seq"]]))
               for m in msgs if m["seq"] < seq]
        at = parse_when(next(m["date"] for m in msgs if m["seq"] == seq))
        qs, _ = operator_questions(pre, askers,
                                   timeout if at is not None else None,
                                   at or now)
        def harvested_by_push(r):
            when = (parse_when(r.get("harvested_at"))
                    if isinstance(r, dict) else None)
            return at is not None and when is not None and when <= at
        done = [r for r in status["runs"] if harvested_by_push(r)]
        settle_answered_questions(qs, pre, done, roster["author"])
        return pre, {q["message_id"]: q["answered_by"] for q in qs
                     if q["answered_by"] is not None}, qs
    questions, question_reasons = operator_questions(msgs, askers, timeout, now)
    settle_answered_questions(questions, msgs, status["runs"], roster["author"])
    answered = {q["message_id"]: q["answered_by"] for q in questions
                if q["answered_by"] is not None}
    for seat, why in question_reasons:
        note_or_reason(seat, why)

    bad = [str(m["seq"]) for m in msgs if not m["ok"]]
    if bad:
        reasons.append(f"{len(bad)} unreadable message(s) in the export "
                       f"(seq {', '.join(bad)})")

    target, target_reasons = resolve_target(status, msgs)
    reasons += target_reasons

    frozen_head, fh_reasons, floor_doubt = resolve_frozen_head(msgs, roster, target)
    reasons += fh_reasons
    # The frozen head of the POSTED target: a carry push does not move it.
    posted_head = frozen_head

    versions = posted_versions(msgs)
    cur = next((i for i in range(len(versions) - 1, -1, -1)
                if target is not None and versions[i]["sha"] == target["sha"]),
               None)
    posted_seq = (versions[cur]["seq"] if cur is not None
                  else versions[-1]["seq"] if versions else 0)
    owed_seats = owed_on_posted(msgs, roster, pushes, posted_seq,
                                root_advisory, versions, cur)
    posted = target
    carry_from = None
    # Under `ci` the suite's truth is CI's result, not a seat's claim: no
    # seat owes a Suite-Run line, and none is read.
    suite_seats = () if source == "ci" else roster["suite_seats"]
    took = (respin_taken_candidate(pushes, versions, cur)
            if cur is not None and not child else None)
    taken = False
    if took is not None:
        pre, pre_answered, pre_questions = as_of_push(took["seq"])
        taken = converged_respin(
            pre, roster, panel, pushes, versions, cur, target, frozen_head,
            suite_seats, pre_answered, pre_questions, advisory, done_states,
            took["seq"])
    if cur is not None:
        target, frozen_head, carry_from = carry_overlay(
            msgs, pushes, versions, cur, target, frozen_head, taken)
        if carry_from is not None:
            versions.append(dict(sha=target["sha"], version=target["version"],
                                 seq=pushes[-1]["seq"], branch=target["branch"]))
            cur = len(versions) - 1
    reasons += unanswered_push(msgs, frozen_head)

    ci, ci_reasons = ci_result(ci_records, frozen_head, target, source, trusted)
    reasons += ci_reasons
    rulings, overrule_reasons = parse_overrules(
        msgs, panel, versions[cur]["seq"] if cur is not None else 0, advisory)
    for seat, why in overrule_reasons:
        note_or_reason(seat, why)

    seats = []
    for seat in panel:
        chain, rechecked = carry_chain(seat, msgs, roster, pushes, versions,
                                       cur, carry_from is not None)
        entry, why = judge_seat(seat, msgs, target, suite_seats,
                                chain, rechecked, answered)
        entry, why = apply_overrule(entry, why, rulings, suite_seats)
        if taken and entry["sha"] == posted["sha"]:
            # The taken target's sha is the posted version's: a verdict
            # on it was given on that version and carries.
            entry["carried"] = True
        entry["advisory"] = seat in advisory
        seats.append(entry)
        if child and entry["state"] in ANSWERED_STATES:
            why = None
        if why:
            note_or_reason(seat, why)
    gating = [s for s in seats if not s["advisory"]]

    mark_open_questions(questions, seats, msgs, roster["author"], target)
    for q in questions:
        if q["open"] and q["seat"] in advisory:
            # The panel does not wait on an advisory seat's question.
            q["open"] = False
            notes.append(f"{q['seat']}: operator question {q['message_id']} "
                         f"is unanswered")

    secretary, sec_reasons = judge_secretary(msgs, roster, target, carry_from)
    reasons += sec_reasons
    digest_blocking = None
    if child and secretary is not None and not secretary["malformed"]:
        dm = next(m for m in msgs if m["ok"] and m["id"] == secretary["message_id"])
        digest_blocking, bad = parse_digest_blocking(dm["body"])
        if bad:
            reasons.append(f"secretary {roster['secretary']} digest "
                           f"{secretary['message_id']}: {bad}")

    pm, pm_reasons = postmaster_facts(status)
    reasons += pm_reasons
    # The verdict the secretary's trailer reads as: a carried RESPIN on a
    # target the human took unchanged reads as SIGNED-OFF (see "Carry").
    read_verdict = secretary["verdict"] if secretary is not None else None
    if (taken and secretary is not None and secretary["carried"]
            and read_verdict == "RESPIN"):
        read_verdict = "SIGNED-OFF"
    ensemble = ens_gate = None
    if ens_required:
        ensemble, ens_gate = ensemble_of(
            msgs, roster, panel, frozen_head,
            secretary and dict(secretary, verdict=read_verdict), now)

    push = None
    if pushes:
        push = dict(pushes[-1], answered=(frozen_head is not None
                                          and frozen_head["sha"] == pushes[-1]["sha"]))
    if cur is not None and (push is None or push["answered"]):
        for seat, why in unaddressed_seats(seats, msgs, target,
                                           versions[cur]["seq"]):
            note_or_reason(seat, why)
    # A seat whose wake failed for good is what a stuck panel waits on, and
    # a flag names whichever seat was being woken (often the author): the
    # reason naming the stuck seat goes first, where a reader looks.
    failed = failed_seats(seats, msgs, status, target) if target else []
    notes += [why for seat, why in failed if seat in advisory]
    reasons[:0] = [why for seat, why in failed if seat not in advisory]

    seats_ok = bool(gating) and all(s["state"] in done_states for s in gating)
    sec_says_converged = (secretary is not None and secretary["on_target"]
                          and secretary["status"] == "CONVERGED")
    if sec_says_converged:
        for s in gating:
            if s["state"] not in done_states:
                reasons.append(
                    f"secretary says CONVERGED but {s['seat']} {SEAT_PHRASE[s['state']]}")
        if not pm["quiescent"]:
            reasons.append("secretary says CONVERGED but the thread is not quiescent")
        if pm["flagged"]:
            reasons.append("secretary says CONVERGED but the thread is flagged")
        contradiction = verdict_contradiction(read_verdict, target, frozen_head)
        if contradiction:
            reasons.append(contradiction)

    reasons = list(dict.fromkeys(reasons))
    notes = list(dict.fromkeys(notes))
    facts_ok = (bool(roster["panel"]) and target is not None and seats_ok
                and sec_says_converged and bool(pm["quiescent"]))
    if not facts_ok and not reasons:
        reasons.append("internal: not converged for a cause that was not "
                       "recorded; treat as IN-PROGRESS")

    upstream = upstream_state_of(status)
    if pm["flagged"]:
        status_word = "NEEDS-OPERATOR"
    elif any(q["open"] for q in questions):
        status_word = "AWAITING-OPERATOR"
    elif not reasons:
        status_word = "CONVERGED"
    elif pm["quiescent"]:
        status_word = "STALLED"
    else:
        status_word = "IN-PROGRESS"
    # An opted-in thread signs off only past its ensemble pass. A RESPIN
    # converges as before: its bundle step must not stall.
    pending_reason = None
    if (status_word == "CONVERGED" and ensemble is not None
            and read_verdict == "SIGNED-OFF"):
        held, pending_reason, held_reasons = ensemble_gate(ensemble, ens_gate)
        reasons += list(dict.fromkeys(held_reasons))
        if held is not None:
            status_word = held
        elif reasons:
            status_word = "STALLED" if pm["quiescent"] else "IN-PROGRESS"
    # After the CONVERGED test, so the closing reason cannot block it.
    if (status_word != "CONVERGED" and upstream is not None
            and (upstream["state"] or "").lower() == "closed"):
        status_word = "CLOSED"
        reasons.insert(0, "the thread is upstream closed"
                       + (f" at {upstream['at']}" if upstream["at"] else "")
                       + (f" (msg {clip(upstream['message_id'])})"
                          if upstream["message_id"] else "")
                       + ": no seat will wake")

    # A sub-panel's outcome is digest_blocking: its trailer's SIGNED-OFF
    # closes the thread and must never read as a sign-off of the change.
    verdict = read_verdict if status_word == "CONVERGED" and not child else None
    if status_word != "PENDING":
        pending_reason = None
    bundle = None
    if verdict == "RESPIN" and frozen_head:
        bundle = {"base": frozen_head["sha"], "tip": target["sha"],
                  "branch": target["branch"]}

    return {
        "schema": SCHEMA,
        "thread": export["thread"],
        "parent_thread": parent_thread,
        "subject": opt_str(root["subject"]) if root and root["ok"] else None,
        "status": status_word,
        "verdict": verdict,
        "pending_reason": pending_reason,
        "target": target,
        "roster": roster,
        "tier": tier,
        "panel": panel,
        "push": push,
        "frozen_head": frozen_head,
        "ci": ci,
        "question_timeout_hours": timeout,
        "questions": questions,
        "now": stamp(now),
        "seats": seats,
        "secretary": secretary,
        "digest_blocking": digest_blocking,
        "ensemble": ensemble,
        "postmaster": pm,
        "bundle": bundle,
        "upstream_state": upstream,
        "reasons": reasons,
        "advisory_notes": notes,
        "covers": covers_of(msgs, roster),
        "author_wake": author_wake_of(msgs, roster, pushes, posted, gating,
                                      posted_head, floor_doubt, posted_seq,
                                      owed_seats),
    }


def read_json(path, label):
    try:
        if path == "-":
            text = sys.stdin.read()
        else:
            with open(path, encoding="utf-8") as f:
                text = f.read()
    except (OSError, UnicodeDecodeError) as e:
        raise InputError(f"cannot read {label} {path}: {e}")
    return parse_json(text, label)


def parse_json(text, label):
    try:
        return json.loads(text)
    except ValueError as e:
        raise InputError(f"{label} is not valid JSON: {e}")


def run_fork_sandbox(argv, label):
    try:
        p = subprocess.run(argv, stdin=subprocess.DEVNULL,
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except OSError as e:
        raise InputError(f"cannot run {argv[0]}: {e}")
    if p.returncode != 0:
        err = p.stderr.decode("utf-8", "replace").strip().splitlines()
        raise InputError(f"{label} failed (exit {p.returncode})"
                         + (f": {err[-1]}" if err else ""))
    return parse_json(p.stdout.decode("utf-8", "replace"), label)


def parse_when_iso(text):
    """--now's value: ISO-8601 only (a mail Date is not one)."""
    iso = text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text
    try:
        when = datetime.fromisoformat(iso)
    except ValueError:
        raise UsageError(f"--now {text!r} is not an ISO-8601 timestamp")
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return when.astimezone(timezone.utc)


def parse_args(argv):
    opts = {"thread": None, "remote": False, "export": None, "status": None,
            "help": False, "now": None}
    i = 0
    while i < len(argv):
        a = argv[i]
        if a in ("-h", "--help"):
            opts["help"] = True
        elif a == "--remote":
            opts["remote"] = True
        elif a in ("--export-file", "--status-file"):
            if i + 1 >= len(argv):
                raise UsageError(f"{a} requires a file")
            opts["export" if a == "--export-file" else "status"] = argv[i + 1]
            i += 1
        elif a == "--now":
            if i + 1 >= len(argv):
                raise UsageError("--now requires an ISO-8601 timestamp")
            opts["now"] = parse_when_iso(argv[i + 1])
            i += 1
        elif a.startswith("--now="):
            opts["now"] = parse_when_iso(a[len("--now="):])
        elif a.startswith("-") and a != "-":
            raise UsageError(f"unknown option '{a}'")
        elif opts["thread"] is None:
            opts["thread"] = a
        else:
            raise UsageError(f"only one thread id may be given "
                             f"(got '{opts['thread']}' and '{a}')")
        i += 1
    if opts["help"]:
        return opts
    files = opts["export"] is not None or opts["status"] is not None
    if opts["thread"] is not None and files:
        raise UsageError("a thread id and --export-file/--status-file "
                         "are different forms; give one")
    if files:
        if opts["export"] is None or opts["status"] is None:
            raise UsageError("--export-file and --status-file are both required")
        if opts["remote"]:
            raise UsageError("--remote applies to the <thread-id> form only")
        if opts["export"] == "-" and opts["status"] == "-":
            raise UsageError("at most one input may be '-' (stdin)")
    elif opts["thread"] is None:
        raise UsageError("give a thread id, or --export-file and --status-file")
    return opts


def main(argv):
    try:
        opts = parse_args(argv)
    except UsageError as e:
        sys.stderr.write(f"Error: {e}\n{USAGE}\n")
        return 2
    if opts["help"]:
        sys.stdout.write(__doc__)
        return 0
    try:
        if opts["thread"] is not None:
            tid = opts["thread"]
            remote = ["--remote"] if opts["remote"] else []
            export = run_fork_sandbox(
                ["fork-sandbox", "mail", *remote, "export", tid, "--json"],
                "fork-sandbox mail export")
            status = run_fork_sandbox(
                ["fork-sandbox", "postmaster", *remote, "status",
                 "--thread", tid, "--json"],
                "fork-sandbox postmaster status")
        else:
            export = read_json(opts["export"], "mail export")
            status = read_json(opts["status"], "postmaster status")
        state = build_state(export, status,
                            opts["now"] or datetime.now(timezone.utc))
    except InputError as e:
        sys.stderr.write("Error: " + " ".join(str(e).split()) + "\n")
        return 1
    sys.stdout.write(json.dumps(state, separators=(",", ":")) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
