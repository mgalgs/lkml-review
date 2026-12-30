# Running a PR panel in a cluster

This page describes a review panel that runs with nobody driving it. A
kickoff mail opens a thread for an open pull request. Reviewer seats run as
Kubernetes Jobs, and an author seat decides after every round whether to post
a new version or close the panel. A secretary seat writes the final summary.
Between the kickoff and that summary, no orchestrator is involved: the round
protocol lives in the personas, and fork-sandbox's postmaster does the
routing.

The laptop flow in the [README](../README.md) is different. There, an
orchestrating session schedules each round. The cluster flow uses the same
personas and the same verdict tags, but the scheduling moves into the mail
itself.

Three pieces in this repo make it work:

| Piece | Role |
|---|---|
| `lkml-fleet-kickoff.sh --template pr-review` | opens the thread: roster, review target, grant |
| `fleet/personas/pr-author.md`, `fleet/personas/secretary.md` | run the round loop and close the panel |
| `lkml-panel-state.py` | reads the thread and says where the panel stands, as JSON; the gate |

Everything else comes from fork-sandbox's agent-mail subsystem: the store,
the postmaster, the `backend: k8s` seats, grants, and the review target. Its
`docs/agent-mail.md` is the authoritative reference for all of that. This
page covers only what lkml-review builds on top of it.

## The protocol

### The kickoff

The kickoff mail is the thread root. Its body opens with the roster, one key
per line:

    Author: @pr-author
    Panel: @architecture, @core, @devils-advocate, @docs, @newcomer, @operability, @second-opinion, @security, @tests
    Secretary: @secretary
    Version-Limit: 4
    Frozen-Head: <40-hex sha of the PR's head>

Every seat reads the roster from the root and never from the message that
woke it. A later message cannot change who is on the panel.

The kickoff also sets the thread's **review target** to the PR head as
version 1 (`--review-target <branch>:<sha>`). Each reviewer is spawned with
its checkout already at the current target. So nobody fetches a branch, and
nobody posts per-patch mail. The code under review is simply the reviewer's
working tree.

`Frozen-Head` marks where the human author's commits end. The author seat
never rewrites anything at or below it. Its own work is a series of commits
on top. The root's value is where the review starts; each later version has
a frozen head of its own (see "The human author pushes").

A typical kickoff from CI:

```bash
lkml-fleet-kickoff.sh "$WORKSPACE" "$BASE_SHA..$HEAD_SHA" \
  --from @ci-example --template pr-review \
  --subject "<PR title> (#<n>)" --summary "<one paragraph>" \
  --review-target "<head branch>:$HEAD_SHA" \
  --context-secret "example-ns-context" \
  --allow-namespace "example-ns" \
  --reach-probe "svc-a.example-ns.svc.cluster.local:8080" \
  --header "X-Preview-PR: <n>" \
  --remote --send --unless-exists
```

`--unless-exists` makes a re-run of the same CI job safe. Before sending,
the kickoff looks for a thread whose root carries every `--header` given
and the same review target. If one exists, open or closed, nothing is sent:
the existing thread's id is printed on stdout, where a fresh send prints
its new id, and the kickoff exits 0. A new head sha is a new review target,
so a push to the PR still opens a new panel.

The lookup needs a `fork-sandbox` whose `mail list` honours `--header`
filters. An older one ignores them and returns every thread; the kickoff
notices that and refuses, rather than reading it as "no panel yet".

`--template pr-review` takes its roster from `fleet/kickoffs/pr-review.roster`.
`--author`, `--panel`, `--secretary` and `--version-limit` override it one
key at a time. The panel becomes the cover's `To:` and its `X-Seats` header,
so the recipients and the roster cannot drift apart. `--remote` sends through
the mail API; the client reads `FORK_SANDBOX_MAIL_API_URL` and
`FORK_SANDBOX_MAIL_API_TOKEN_FILE` from the environment. The grant flags
(`--allow-namespace`, `--reach-probe`, `--host-alias`, `--seat-resources`,
`--context-secret`) attach to the new
thread, as do `--no-grant` (open the thread with no environment; refused with
any grant flag), `--grant-pending` (the grant follows later through
`fork-sandbox mail grant`; refused with `--no-grant` and with any grant flag)
and `--budget <n>` (the thread's own cap on seat spawns).
`--services-env KEY=VALUE` stores a services-hook setting on the thread for
its local seats (refused with `--remote`).
`--header` adds headers of the caller's own; the headers the mail
layer or this script owns are refused. `lkml-fleet-kickoff.sh --help` has
the full rules.

`--suite "<command>"` and `--suite-seats "@a,@b"` add `Suite:` and
`Suite-Seats:` lines to the root (the roster file defaults the seats to
`@tests`; the command is never defaulted). A suite seat must run the command
and put `Suite-Run: <N> passed, <M> failed` (or `could-not-run <error>`) on
its verdict reply. They exist because a seat whose environment cannot run the
suite must not converge: one once signed off on a stub harness. A suite seat
that is positive without a clean run (N of at least 1, M of 0) makes
`lkml-panel-state.py` refuse `CONVERGED`, and `STALLED` once the thread is
quiet, so an operator fixes the environment. The seat's `state` stays
`positive`, since it has answered. The command comes from the repository under
review, never from this repo, so the caller passes it on each kickoff.
A root that says `X-Lkml-Suite-Source: ci` takes the suite's result from CI
instead; see "Suite source, CI results and operator questions".

`--advisory "@a,@b"` (or `ADVISORY=` in the roster file; the flag wins) adds
an `Advisory: @a, @b` line to the root. An advisory seat is woken and reviews
like any other, but its verdict never gates convergence: nothing it does or
fails to do keeps the panel from `CONVERGED`. It is for an experimental
reviewer whose opinion is worth reading but whose crash, silence or stale
answer must not cost a review. `lkml-panel-state.py` still judges it and
reports it with `"advisory": true` on its seat entry; each condition that
would have been a reason for a gating seat goes to `advisory_notes`, never
to `reasons`. The wake gate does not wait for it, and the render labels it
and lists its standing apart, under a heading that says it does not block.
The secretary may adopt an advisory finding as its own blocking one. Its
summary goes only to `@operator`, so an adopted finding holds the panel for
the operator to decide; it does not send the series back to the author.

The kickoff refuses an advisory entry that is not on the panel, one that is a
suite seat (the suite must be run by a seat whose verdict counts), and a list
that covers the whole panel. Panel-state applies the same rules to the root
it reads, as reasons, keeping such a seat gating; and a seat an escalate push
adds gates even when the root names it advisory. `pr-review.roster` sets no
`ADVISORY`: callers choose it per panel. Without the line nothing changes.

### Sizing the panel

Not every PR needs nine reviewers. Sizing is the caller's job: whatever kicks
off the panel picks a **tier** (`quick`, `standard` or `full`) and the
roster that goes with it, and passes them to `lkml-fleet-kickoff.sh` as the
roster flags, `--header "X-Lkml-Tier: <tier>"`, `--header
"X-Lkml-Tier-Reason: <why>"` and `--attach-file tier-focus.md`. On a push to
a PR that already has a panel, it also decides the push mode. This repo only
reads the result; what the headers mean, and how the gate reads them, is
under "Tiers and push modes" below.

### One round

1. **Reviewers reply to the author.** Each panel seat replies once per
   version, `To:` the author, and ends its reply with exactly one verdict on
   the last non-empty line: `Reviewed-by:`, `Acked-by:` or `Tested-by:`
   (non-blocking), or `Changes-requested`, `Question` or `NAK` (blocking).
   A verdict reply also goes `Cc:` the root's `Secretary:` seat.
   The postmaster stamps each reply with `X-Review-Target` and `X-Version`
   for the target the seat was spawned at, so a reply always says which
   version it is about.
2. **The author waits for a full set.** The author seat wakes on each
   review. It does nothing until every panel seat has replied on the current
   version N. A missing reply is never read as agreement.
3. **The author decides.** With every reply in:
   - if every panel seat's verdict on vN is non-blocking, the reply that
     made it so has already reached the secretary by its `Cc:`. The wake
     gate (below) wakes the secretary on it to close the panel, and skips
     the author. If that reply missed the secretary, the gate wakes the
     author instead, which asks the secretary for the panel verdict
     (`To: @secretary` only);
   - if it disputes a block, it argues the block first and does not re-roll
     (see "Arguing a block" below);
   - if some seat still blocks and the version count has reached
     `Version-Limit`, it asks the secretary to close the panel as it stands,
     naming what still blocks. The count is the version number: every
     version counts, and so does every human push, whatever its push mode
     (below);
   - otherwise it re-rolls. It posts version N+1 as one cover reply, `To:`
     the panel, with a `Version: N+1` key in its reply stanza. The body holds
     a `Frozen-Head:` line, a changelog answering each review point, a
     `## Testing` section, and a `## Since vN` range-diff.
4. **The target moves.** The postmaster stamps the re-roll cover with the
   branch and sha the author committed, and moves the thread's review target
   to them. The panel wakes on the cover, each seat checked out at the new
   sha, and the round repeats. A verdict on an old version does not carry
   forward, except as a human push's push mode says (below).

### Arguing a block

The author is expected to argue a block that names no concrete failure,
rather than comply to reach convergence. The argument happens in a
**sidebar** on the current version, not in a new version:

1. The author replies to the seat's blocking message, `To:` that seat
   alone, with no `Version:` key. A rebuttal costs nothing against
   `Version-Limit`.
2. The seat answers. It either withdraws, with a non-blocking verdict, or
   holds with a concrete failure scenario and its blocking verdict again.
3. A held block goes to `@core`, which rules as maintainer. A block that is
   `@core`'s own goes to the operator as a `Question` `To: @operator` from
   the author, which shows as `AWAITING-OPERATOR`.
4. A ruling that overturns a block is a line `Overrule: <message-id>`,
   alone and unquoted at the left margin, naming the seat's blocking
   message. Only `@core` (while on the panel) and `@operator` can rule,
   and `@core` never rules on its own block. A ruling without that line
   upholds the block, and the author fixes it.

The gate reads the ruling: the overruled seat's state is `overruled`, and
it counts toward `CONVERGED` as a positive one does. A ruling binds to one
message, so a seat that blocks again afterwards is blocking again. The
secretary reports each dispute under "Disputes", with both sides, and
never as a defect unless a ruling upheld it.

### The human author pushes

The panel never pushes to the PR, but its human author may integrate part of
what the panel produced and push a new head H. When that happens, an
upstream-moved mail arrives on the existing thread, `To: @pr-author`, carrying
the header `X-Upstream-Head: <branch> <sha>`. Only the postmaster stamps that
header, so a sender cannot forge it. A thread run in tiers (below) may also
say how the push is handled; a mail that says `carry` is addressed
`To: @operator`, which resolves to no seat, so it wakes nobody. The sender and the mechanism that
notices the push live outside this repo; this repo only reads the result.
The mail may also carry a `Base: <sha>` line (the commit the PR now sits on)
and the human's own integration notes, between the lines
`--- lkml-integration begin ---` and `--- lkml-integration end ---`. In the
author's clone, H is the local branch `upstream`; the wake branch is still
vN's tip. The postmaster accepts a new target that is not a descendant of the
previous one.

The author seat treats the newest `X-Upstream-Head` as unanswered until a
later cover of its own carries `Frozen-Head: <that sha>`. Once every panel
seat has replied on vN, or the secretary has already been asked for vN, it
does not ask for or wait on a verdict: it posts H, unchanged, as version N+1.
That reopens a converged thread. A push never aborts a round in progress; it
is integrated after the seats have replied. A seat the author's handoff lists
under "Seats whose wake failed for good" (fork-sandbox names a seat there once
it has spent its retries and has no run in progress) is not waited for here:
its reply will never come, so the author integrates the push without it and
says so in the cover. The new version wakes that seat again, whatever its
push mode: a full version goes to the whole roster, and a `recheck` version
goes to the seats its pushes list plus every seat with nothing to carry
onto it, which a seat that never answered a full version is. Convergence
still waits for every seat.

A failed seat must not wait for a push to be woken. When a reviewer blocks
or asks a question and every seat still waited on has either run silent on
the current target or had its wake fail for good, the wake gate wakes the
author (rule g, under "Gating the author's and the secretary's wakes"
below). The author then answers the block without the failed seat, counts
that seat as blocking, and its re-roll goes to the whole roster, which
wakes the seat again. With nothing to answer, no reviewer objecting, the
author is not woken: the gate defers,
the postmaster flags the thread `wake-deferred` on the author once nothing
else wakes it, and `lkml-panel-state.py` puts a reason naming the failed
seat first, for example `@newcomer has no verdict on v9: its wake failed on
v7 and no version has woken it since`. A mail From `@operator` To that seat
wakes it.

A version like this is a **human-integration version**. Its cover says that a
human author sits above the author persona and made the calls, gives
`Frozen-Head: <H>`, and classifies every panel commit of vN as taken,
changed or not taken, with the method that decided it (ancestry in H, a
patch-id match, a reverse-apply, a forward-apply, or none of those) and the
human's reason where the notes give one. A commit that is an ancestor of H
is classified by comparing H's tree with the panel's over the paths the
commit touched, not by ancestry alone and not by applying the commit's own
diff, which misreads a stack: a commit the human pulled and then reverted is
not taken, and one they pulled and then edited is changed. A patch-id match
counts as taken only while the copy's change is still in H's tree. Where
they give no reason, the
reason is exactly `not taken
by the human author; no reason given`; the persona never invents one and never
asks. Notes are used only when their marker line names this version and the
thread's series: the root's `X-Lkml-Series` value (ignoring case) when the
root carries one, else a name ending in the first 7 hex characters of the
root's `Frozen-Head`. A restarted thread is named by whoever restarted it,
so its name need not contain its frozen head.
Nothing the human did not take is rebased forward: it counts as rejected, and
the version's target is exactly H. Human-integration versions count toward
`Version-Limit` like every other version.

With no push mode on the mail, the panel reviews it like any version, and
every seat reviews it afresh; verdicts do not carry forward. A suggestion the human author did not take is
**decided**: a seat may raise it again only as a blocking objection that says
why the decision is wrong. Otherwise the author answers it as decided and
changes nothing.

#### Per-version `Frozen-Head`

The frozen head of a version is the `Frozen-Head:` line of the author's cover
that set it, else the root's. Every cover the author posts carries one. The
author is a model, so the line alone is not trusted. `lkml-panel-state.py`
accepts a value other than the root's only when a message earlier on the
thread carries an `X-Upstream-Head` with that same sha. Otherwise it reports
the mismatch as a reason and falls back to the root's frozen head: the author
cannot declare its own commits frozen and so earn a `SIGNED-OFF`.

#### Tiers and push modes

A thread may say how big a panel it needs and how a push is to be handled.
Both are headers; the CI side that kicks off the thread and notices the push
sets them (`lkml-fleet-kickoff.sh --header` and `--attach-file`), and this
repo only reads them.

On the root (kickoff) message:

| Header | Value | Meaning |
|---|---|---|
| `X-Lkml-Tier` | `quick`, `standard` or `full` | the tier the tier step chose |
| `X-Lkml-Tier-Reason` | one line, at most 200 characters | why, for the dashboard |
| `X-Lkml-Series` | a series name, optional | the name a human's integration notes must carry; absent, the name ends in the root frozen head's first 7 hex |

The roster is still the root's `Panel:` line (stamped as `X-Seats` too). A
smaller tier is a smaller *named* roster, never "fewer seats happened to
answer": convergence needs a positive verdict from every seat in the roster.
Per-seat focus text travels as an attached file `tier-focus.md`, one
`## @<seat>` section per seat; the gate never reads it.

On an upstream-moved mail, `X-Lkml-Push-Mode` says how the push is handled:

| `X-Lkml-Push-Mode` | Extra headers | Who is woken | Verdicts on the new version |
|---|---|---|---|
| `carry` | none | nobody (`To: @operator`) | every seat's latest verdict carries forward unchanged |
| `recheck` | `X-Lkml-Recheck-Seats: core, tests` | `@pr-author`, who posts the version to those seats, and to every other seat with nothing to carry, scoped to the new commits | seats not listed carry forward; listed seats, and a seat with nothing to carry, need a fresh verdict |
| `escalate` | `X-Lkml-Add-Seats: security` (may be empty) and `X-Lkml-Tier: <new tier>` | `@pr-author`, who posts the version to the whole new roster | the roster becomes the root's `Panel:` plus every `X-Lkml-Add-Seats` so far; every seat needs a fresh verdict |
| absent | none | as above | every seat needs a fresh verdict |

A carry mail is identified by its header, never by who it is addressed to. It
is `To: @operator` so that it wakes no one, and is not a question for the
operator and never flags the thread. Seat names in the two seat headers may be
bare or `@`-prefixed.

Rules that hold in every mode:

- The tier only ratchets up within a thread. An `escalate` may name the
  current tier (to add seats) or a higher one; one that names a lower tier,
  or none, is ignored as malformed and treated as absent.
- A carried verdict is only ever a verdict that seat actually gave on an
  earlier version of the same thread. A seat with nothing to carry still owes
  one. A version that owed a seat a fresh verdict (a full version, or a
  recheck listing it) ends its chain: a seat that never answered it has
  nothing to carry past it, however old its last verdict is. That is the
  seat a recheck cover must also be addressed to, since nothing else wakes
  it. A `carry` push wakes nobody, so it cannot: a push sender that sees
  such a seat in `lkml-panel-state.py`'s output (a gating seat `stale` or
  `silent` with `carried` false) should send `recheck` instead, which wakes
  the author, who addresses that seat.
- A blocking verdict carries forward as blocking. Carry never turns a
  blocker into a pass.
- `carry` is only correct when every commit on the new head is patch-identical
  to the previous head's (a pure rebase). The tier step decides that from
  `git patch-id`; the gate trusts the header and does not recompute it.
- Every human push counts toward `Version-Limit`, whatever the mode.
- A malformed push mode (an unknown value, a `recheck` with no seat on the
  panel, an `escalate` naming a lower or unknown tier, or a push mode on a
  message with no `X-Upstream-Head`, which only the postmaster stamps) is
  treated as absent and reported as a reason in the gate's output. It is
  never silently honoured, and, being a reason, blocks `CONVERGED`.

How the gate reads a carry:

- **A carry version.** When every push since the posted version is a `carry`,
  the PR is on a synthetic next version. A carry does not move the review
  target (only the author's post does), so the gate takes that version's
  target and its frozen head from the newest push's `X-Upstream-Head`:
  `target.source` is `carry`, `target.version` is the posted version plus one
  per push, and `frozen_head` is `{sha, "upstream"}`. A panel that carries to
  convergence therefore signs off at the new head. Every seat's latest verdict
  and the secretary's trailer carry forward. A carried `RESPIN` contradicts a
  target that is its own frozen head, so it blocks `CONVERGED` like any other
  such verdict, with one exception, below.
- **A taken `RESPIN`.** When the posted version had converged `RESPIN`
  before the push (judged on the messages before it: every gating seat
  settled on it, with a `Question` settled only by an answer, a silent wake
  or a timeout that came before the push, a silent wake counting only when
  its run was harvested by the push's date, no question of the author's on
  it open at the push (not timed out and not answered before it: the answer
  might drop a commit the push kept), no gating `Overrule` error, the
  secretary's trailer
  `CONVERGED` / `RESPIN` and not contradicting that version's own frozen
  head) and the human then pushes that version's review target unchanged (the
  pushed head's sha equals the target's sha, followed only by `carry`
  pushes), the gate reads it as a carry version whatever the pushes' modes,
  unless any push since the posted version is an `escalate`. `target.source`
  is `respin-taken`. The carried `RESPIN` does not contradict here: the
  frozen head is the content the panel approved, so the gate reports the
  panel `CONVERGED` `SIGNED-OFF` on it without a new version or a fresh
  review (`secretary.verdict` still says `RESPIN`). A later objection on
  it blocks as on any carry version. CI and, on an ensemble-required root,
  the ensemble pass gate the new head as usual. A later `carry` push
  chains from it like any carry version.
  The wake gate skips the author seat on the taking push (its rule c0):
  when `target.source` is `respin-taken` and the push's stamped head is
  `target.sha`, there is nothing to integrate, so no new version is posted
  and no seat re-reviews. Any other push still wakes the author.
- **A posted version that answers a push.** The author's first post after a
  push, whose `Frozen-Head` is that push's head, carries every seat the pushes
  since the previous version do not withhold: `recheck` withholds the seats it
  lists, `escalate` and a missing or malformed mode withhold all. The
  secretary's trailer is not carried here; the post needs a fresh one.
- Carrying chains: a seat that carried onto a recheck version carries through
  a later carry push too.
- `seats[].carried` says whether a seat's verdict was given on this version
  (`false`) or carried (`true`), and `seats[].version` is the version it was
  given on, so a display can say "carried from v3".

#### Suite source, CI results and operator questions

A panel on a PR whose suite needs the preview environment's services cannot
run that suite in a seat's sandbox, and a seat that cannot run it only ever
reports its own environment. The thread can instead say that the PR's own CI
run is the suite's source of truth, and that a seat's question for the human
stops blocking after a set time. Three headers on the root and three on a CI
result mail; the CI side that kicks off the thread and posts the results sets
them, and this repo only reads them. Under `ci` no seat re-runs the project's
tests: the personas and the pr-review kickoff send the seats to verify the
change by hand instead, every variant of each changed path, against a live
environment when the thread names one.

On the root (kickoff) message:

| Header | Value | Meaning |
|---|---|---|
| `X-Lkml-Suite-Source` | `ci` | the CI gate below replaces the per-seat `Suite-Run` gate for this thread; any other value is a reason and leaves the `Suite-Run` gate in force |
| `X-Lkml-CI-From` | one address, `@ci` or `ci` | the one sender whose CI headers count on this thread; absent, `@operator`; anything else is a reason and falls back to `@operator` |
| `X-Lkml-Question-Timeout` | `<N>h`, whole hours, N of at least 1 | an operator question stops blocking once it is that old; malformed is a reason and no timeout |

On a CI result mail, one per result, `To: @operator` so that it wakes nobody,
with a short human summary (failing jobs and tests) as the body:

| Header | Value | Meaning |
|---|---|---|
| `X-Lkml-CI-Status` | `success`, `failure` or `pending` | what CI said |
| `X-Lkml-CI-Head` | `<branch> <sha>`, the syntax of `X-Upstream-Head` | the commit CI ran on |
| `X-Lkml-CI-Url` | a URL, optional | where a human can read the run |

Rules for the CI gate (only under `X-Lkml-Suite-Source: ci`; without it the
`Suite-Run` gate in the kickoff section is unchanged, byte for byte):

- **Trust.** A CI header counts only on a mail from the trusted sender,
  and there is exactly one: `@operator`, unless the root's `X-Lkml-CI-From`
  names an address, in which case that address instead (`@operator`'s CI mail
  then no longer counts). A recipient is not required. Only the root may name
  it, because no seat can change the root; `X-Lkml-CI-From` on any other
  message is ignored and reported as a reason. Any seat can set an `X-*`
  header, so a CI header from any other sender is ignored and reported as a
  reason. A mail from the trusted sender with an unknown status, or a head
  that is not exactly one `<branch> <sha>`, is ignored with a reason too.
- **The gate.** `CONVERGED` needs the newest trusted CI mail whose head sha
  equals the current frozen head's to say `success`. None, or `pending`, is
  "CI has not reported on `<sha8>`"; `failure` is "CI failed on `<sha8>`". A
  result on any other sha says nothing about this one: a carry version's
  frozen head is the pushed head, so a rebase needs CI success on the new head.
- **Seats.** No seat owes a `Suite-Run` line and none is read (every
  `seats[].suite_run` is null); `Suite-Seats` is ignored for gating. The
  personas follow: the tests seat reviews test code and reads the CI mail, and
  the author does not run the full suite.
- **The panel's own commits are never CI-tested.** A `RESPIN`'s bundle sits
  above the frozen head CI ran on; `ci.covers_target` is false there, and the
  cover says the author's commits are not CI-tested.

A question for the human is a message from a panel seat that carries the
`Question` tag and names `@operator` in `To:` or `Cc:`. The seat still gives
its code verdict on the same message, so a question alone leaves the seat
owing one. The gate lists every such question whatever the timeout, in
`questions`, so a dashboard can show it. With `X-Lkml-Question-Timeout` set, a
question at least that old stops blocking: the `Question` tag on that message
is dropped before any seat is judged and the strongest remaining tag on the
same message decides. A message whose only tag was the question leaves the seat
with no verdict from it, so it still owes one and falls back to its earlier
verdicts by the usual rules, carry included. **A timeout never manufactures a
positive verdict.** A question an `@operator` reply answered stays the seat's
verdict until its next one, with one exception. The postmaster wakes the seat
the answer names, and a wake that ends clean having posted nothing, on a target
the seat already replied on, is `silent ... reason=replied-on-target`: neither
flagged nor retried, so nothing wakes the seat again. When the postmaster
status lists such a run of the asking seat -- harvested clean, `replies` and
`reply_files` both 0, `review_target_sha` the question message's own target,
`trigger` the answer or a later message on the thread -- the seat has kept its
verdict with the answer in hand: the `Question` tag drops as it does on a
timeout, and the strongest remaining tag decides. Settling, like a timeout,
never manufactures a positive verdict.

The gate's output gains `ci` (`{"source", "status", "sha", "branch", "url",
"message_id", "covers_target"}`: the newest trusted result on the frozen head,
reported on every thread, with `source` `ci` only when the root opted in),
`question_timeout_hours`, `questions` (`{"seat", "message_id", "asked_at",
"age_seconds", "timed_out", "subject", "open", "answered_by", "settled_by"}`),
and `now`. `lkml-panel-state.py`
takes `--now <ISO-8601>` to pin the clock the ages are taken at; the display
tools take theirs from `SOURCE_DATE_EPOCH`. `lkml-render.py` and
`lkml-fleet-status.sh` show the newest trusted result and the questions with
their ages as one compact line each.

### Closing

The secretary verifies the panel's state from the thread itself; it does not
take the author's word for it. It then posts one summary `To: @operator`,
which wakes nobody. The body ends with a machine-readable trailer block:

    Panel-Version: <N>
    Panel-Status: CONVERGED | IN-PROGRESS
    Panel-Verdict: SIGNED-OFF | RESPIN

`Panel-Verdict` appears only with `CONVERGED`. It follows the frozen head of
the version under review. It is `SIGNED-OFF` when that version's target is
its frozen head: the human's commits are good as they stand, whether that is
the PR's head at v1 or a later human integration. It is `RESPIN` when the
target differs, meaning the author's commits above the frozen head are the
recommended change, and the operator pulls them as a bundle. The panel never pushes to the PR, and no seat can: it has no
credential for anything remote.

## The gate: `lkml-panel-state.py`

`lkml-panel-state.py <thread-id> [--remote]` reads the thread export and the
postmaster's status for the thread, and prints one JSON object (schema
`lkml-panel-state/1`). Anything that acts on a panel's outcome, such as a CI
job or a dashboard, should read this object and nothing else.

| `status` | Meaning | What to do |
|---|---|---|
| `CONVERGED` | every panel seat holds a positive verdict on the current target, or a block a ruling overruled; the secretary agrees, and the postmaster is quiet | act on `verdict`; for `RESPIN`, `bundle` gives the base (the frozen head), tip and branch |
| `IN-PROGRESS` | work is still pending or running | wait |
| `STALLED` | nothing is pending, but the panel has not converged | a human looks; `reasons` says why |
| `NEEDS-OPERATOR` | the postmaster flagged the thread | a human looks; the flag reason is in `postmaster`, and a seat whose wake failed for good is named first in `reasons` |
| `AWAITING-OPERATOR` | a seat or the author asked @operator a question that is still open | answer it; `questions` lists them, open ones with `open: true` |
| `CLOSED` | the postmaster has the thread upstream closed (the pull request was closed or merged, or the thread was restarted), and it had not converged | nothing; no seat will wake. `upstream_state` names the closing message, which a caller can read for why |
| `PENDING` | only on a root that opts into the ensemble pass: the panel would sign off, but the pass for its head has not finished | wait; never merge. `pending_reason` says whether the pass is missing or running. See "Ensemble pass" |
| `FAILED` | only on a root that opts into the ensemble pass: the panel would sign off, but the pass for its head did not finish (incomplete, malformed, or out of time) | a human re-runs the pass or waives it. See "Ensemble pass" |

`CLOSED` outranks every status but `CONVERGED`: a panel that converged
before its thread closed keeps its verdict. `AWAITING-OPERATOR` ranks below
`NEEDS-OPERATOR` and above the rest. A
question is open until it times out, the seat gives a newer verdict (for
the author's question, a new version is posted), or an @operator mail
replies to it or is addressed to the asking seat.

Every string in `reasons` names a condition that blocks `CONVERGED`. A
`CONVERGED` object has none. A seat that owes a verdict on the current
target and whose wake the postmaster gave up on (its retries spent, no run
live, pending or held) is named first, ahead of any flag: the flag names
whichever seat was being woken, often a deferred author, and the failed seat
is the one a human must wake. The script's `--help` documents the full field
list and the precedence rules.

Two keys describe the frozen head. `roster.frozen_head` is the root's value.
The top-level `frozen_head` is `{"sha", "source"}` (null when unknown) for the
current target, where `source` is `root` or `upstream` (a value vouched for by
an earlier `X-Upstream-Head`, as above). With a frozen head known, a
secretary verdict of `SIGNED-OFF` is valid only when the target sha equals it
and `RESPIN` only when it differs; the other is a contradiction, named in
`reasons`, and never `CONVERGED`. With none known, `SIGNED-OFF` is valid only
on v1 and `RESPIN` only above it. The change is additive, so the schema stays
`lkml-panel-state/1`.

The same additive change gives the object `tier` (`{"name", "reason",
"source", "message_id"}`: the root's, superseded by the newest valid
`escalate`), `panel` (the effective roster: the root's `Panel:` plus
escalated-in seats; `roster.panel` stays the root's), `push` (the newest
upstream-moved mail: its `mode`, `seats`, `malformed` text and whether it is
`answered`, or null), `seats[].carried`, `secretary.carried`, and a
`target.source` of `carry` or `respin-taken`. A carry version's frozen head is the pushed head,
so a panel that carries to convergence is `SIGNED-OFF` at the new head. See
"Tiers and push modes".

It also has `ci` (with `ci.trusted_from`, the sender whose CI mail counts),
`question_timeout_hours`, `questions` and `now`; see "Suite source, CI results
and operator questions".

`postmaster` carries the postmaster's budget facts as well: `budget`,
`budget_source` (`thread` or `global`), `spawns_total` (never reset) and
`grant_mode` (`none`, `file` or `missing`). Each is null when the status JSON
lacks it or has it in the wrong type (an older postmaster). They are for a
dashboard: they raise no reason and change no status.

The gate also compares the newest `X-Upstream-Head` on the thread with the
resolved frozen head. When they differ, the human author's newest push has no
version posted for it, so a sign-off on an older head does not describe the PR
as it now stands. That is a reason and the thread is not `CONVERGED`. It covers
an author that has not run yet, one that failed to post, and one that answered
a push with a mismatch report to the operator.

Three more outputs are reporting only: no status, verdict, reason or wake
depends on them. `seats[].fix_size` is `xs`, `s`, `m` or `l` for a seat whose
state is `blocking` and null otherwise (see "The fix size and the author
wake's handovers"). `author_wake` is null on a thread with no author and
otherwise `{"fix_size", "floor", "floor_note", "integration", "push",
"checkout", "checkout_note"}`: the largest fix size over the gating seats,
the frozen head of the posted target (null with a `floor_note` when the
thread does not establish it: no target, or an author cover with no usable
`Frozen-Head:` line), and whether the author's next wake integrates the
human's push, with that push's message id and, when its sha is a full one,
the head to check out. `covers` has one entry per author cover, in thread
order: `{"version", "message_id", "sha", "described_tip", "matches",
"note"}`. `matches` compares the cover's `Described-Tip:` line with the sha
of its own `X-Review-Target-Set`; it is null when the cover has no such line
(older versions, other sites), and a `note` names both shas when it is
false. A mismatch is not a reason and does not block `CONVERGED`.

### Why the gate and the personas read verdicts differently

Three readers judge verdicts: the author seat, the secretary, and
`lkml-panel-state.py`. They do not use exactly the same rule.

- The **personas** take the tag on the *last* non-empty, non-quoted line of a
  seat's latest reply on vN. A reply with no tag there counts as blocking.
- **`lkml-panel-state.py`** accepts a `-by:` trailer on *any* line (at the
  left margin, not quoted), and a bare verdict on the first or last line. It
  matches replies by the target sha rather than by `X-Version`. When a reply
  carries several tags, the most severe one wins. These are
  `lkml-fleet-status.sh`'s rules, matched exactly.

The two rules can disagree in edge cases. For example, a reply might carry
`Reviewed-by:` mid-body and then end in prose. That disagreement is safe,
because `CONVERGED` needs both readers to agree. `lkml-panel-state.py`
reports `CONVERGED` only when its own reading shows every seat positive
*and* the secretary's on-target trailer says `CONVERGED`. When the secretary
says `CONVERGED` and the script's own reading disagrees, the result carries
a named reason instead. That is the false green this tooling exists to
catch. **The gate is `lkml-panel-state.py`**, never the secretary's trailer
alone.

## Sub-panel

A sub-panel is a second review thread, a **child**, that runs beside a main
panel thread on the same change. It adds reviewers, for example on a cheap
self-hosted model, without slowing the main panel or letting their findings
block it. Its seats have no author to argue with. Its secretary writes one
digest, which a deployment relays into the main thread. There the main
panel's author verifies each finding and decides what to take. This section
is the contract; the personas and the template point here. The one
sub-panel whose digest can block is an opt-in ensemble pass ("Ensemble
pass", below).

lkml-review builds the child thread, its rules, the gate's view of it and
the author's handling of a digest. The relay that carries the digest from
child to parent, and the deployment's choice of seats, live outside this
repo.

### The child thread

A child's root carries the header `X-Lkml-Parent-Thread: <parent thread
id>`, in the mail store's id shape. Its body opens with a roster that has
**no `Author:` line**, and no `Version-Limit` or `Frozen-Head` either:

    Parent-Thread: <parent thread id>
    Panel: @devils-advocate, @operability, @second-opinion
    Secretary: @secretary

```bash
lkml-fleet-kickoff.sh "$WORKSPACE" "$BASE_SHA..$HEAD_SHA" \
  --from @ci-example --template sub-panel --parent-thread "$MAIN_THREAD" \
  --subject "<PR title> (#<n>)" --summary "<one paragraph>" \
  --review-target "<head branch>:$HEAD_SHA" --remote --send --unless-exists
```

`fleet/kickoffs/sub-panel.md` is the template and `sub-panel.roster` its
default roster; `--panel` and `--secretary` override the seats as they do
for pr-review. The kickoff refuses the template without `--parent-thread`,
refuses `--parent-thread` on a template without `${PARENT_THREAD}`, and
refuses an author from any source. The parent header joins the
`--unless-exists` filter, so a re-run finds this parent's child.

On the child:

1. **Each seat replies once** on the version under review, with its usual
   verdict trailer, `To:` the root's `From:` (which wakes nobody) and `Cc:`
   the secretary. There is no next version and nobody argues a block, so
   each finding must stand on its own: location, concrete failure scenario,
   and what was run versus only read.
2. **The secretary wakes once every panel seat has replied** on that
   version, whatever the verdicts. It writes exactly one message, `To:` the
   root's `From:`: the digest. The digest lists the findings deduplicated
   across seats. For each finding it gives the seats that raised it, the
   location, the failure scenario, and whether it was reproduced or only
   read. The secretary marks each one **blocking** (a concrete failure if
   this merges as it stands) or **non-blocking**, on its own judgement and
   not from a seat's trailer. The body ends with one line
   `Digest-Blocking: <N>`, the number of findings marked blocking, directly
   above the usual `Panel-*` trailer (see "Closing"). With every seat in,
   that trailer is `Panel-Version: 1`, `Panel-Status: CONVERGED`,
   `Panel-Verdict: SIGNED-OFF`, so the child closes the way any panel does.
   On a child that trailer means "finished", not "the change is good":
   `Digest-Blocking` carries the outcome.

### The relayed digest

The relay posts the digest into the **parent** thread as a reply:

| Field | Value |
|---|---|
| From | a sender that is neither a panel seat nor `@operator` |
| To | the author seat only |
| `X-Lkml-Sub-Panel` | the child thread's id |
| `X-Lkml-Digest-Of` | the child digest's message id |
| body | the digest, with the secretary's `Panel-*` trailer removed |

A digest can also reach the author a second way. On a draft change, the
main panel's root may carry it as an attachment named
`sub-panel-digest.md`, listed under "Attached context".

Either way the digest is advice from reviewers who are not on the main
panel. It is never a verdict, never counted toward convergence, and never
waited for. The author verifies each finding against the current version,
takes what it agrees with into the next version, and answers every finding
in that version's changelog under `## Sub-panel`. A digest that arrives
after the main panel converged (a deployment relays only blocking findings
then) gets a new version when the author agrees with any finding. If the
author declines them all, it posts one short message `To:` the digest's
sender saying which and why. `fleet/personas/pr-author.md` has the rules.

### What the gate reports

`lkml-panel-state.py` reports two keys on every thread. They are null on a
main thread, and nothing else about a main thread changes:

| Key | Value |
|---|---|
| `parent_thread` | the root's `X-Lkml-Parent-Thread`, else null. A malformed value is a reason, and null |
| `digest_blocking` | on a child, the `N` of the counted secretary message's `Digest-Blocking:` line, else null. A missing, misplaced or malformed line is a reason |

On a child, a seat that blocks or asks has answered: its finding goes into
the digest and is not a reason. A silent seat still is. The child is
`CONVERGED`, meaning finished, once every seat has answered and the digest
is on target, saying `CONVERGED`, with the thread quiet. Its `verdict`
stays null, because the trailer's `SIGNED-OFF` is not a sign-off of the
change. A root `Author:` line on a child is a reason.

The wake gate (`lkml-wake-gate.py`, below) handles both sides. On a main
thread, a message `To:` the author carrying `X-Lkml-Sub-Panel` from a
non-seat wakes the author whatever the panel's state (rule p), after
convergence too. While a digest is unanswered on a main thread, relayed or
attached to the root, the secretary is not woken to close the panel (rule
q); the reply that settles the panel wakes the author instead, which takes
or declines the digest before asking for the verdict. A digest is answered
once a later message from the author is a cover, or is `To:` the secretary
or `To:` the digest's sender. On a child, which has no author, the
secretary wakes once every seat has answered, whatever the verdicts, and
not before.

### Sub-panel capacity

A child's seats run on a self-hosted model, so they should run only when
its server has room, and should yield to interactive load. Every seat on a
child, reviewers and secretary alike, carries the same `wake-when:
lkml-panel` gate as the main thread's author and secretary. On a child, a wake that the
gate's rules decide is held until the model server has capacity. A defer
or skip stands without that check, and a main thread never makes it.

The server is busy while
`sum(vllm:num_requests_waiting<SEL>)` is over its threshold, or
`sum(increase(vllm:num_preemptions_total<SEL>[<WINDOW>]))` is over its
own. KV-cache use is not counted: under prefix caching it reads high
without the server being saturated. These settings configure the check:

| Variable | Meaning | Default |
|---|---|---|
| `LKML_CAPACITY_PROMETHEUS` | Prometheus base URL | none: required |
| `LKML_CAPACITY_SELECTOR` | label matcher with braces, e.g. `{instance=~"gpu-a:.*"}` | empty |
| `LKML_CAPACITY_MAX_WAITING` | requests waiting allowed | `0` |
| `LKML_CAPACITY_MAX_PREEMPTIONS` | preemptions in the window allowed | `0` |
| `LKML_CAPACITY_WINDOW` | PromQL duration of the preemption window | `5m` |
| `LKML_CAPACITY_EXEMPT_SEATS` | comma list of bare fleet names that skip the check, e.g. `be-security` | empty |

The gate reads each setting from its environment, or from
`lkml-capacity.env` in `$FORK_SANDBOX_HOOKS_DIR` (else beside the gate
script), the environment winning. The file holds `KEY=value` lines and
is parsed, never sourced. A missing file sets nothing, so on a child the
unset URL defers every wake.

The check **fails closed**. The postmaster wakes a seat whose gate errors,
so every failure to read capacity defers the wake instead: an unset URL, a
malformed variable, an unreachable server, an HTTP error, a timeout (4 s
per query), a malformed answer, an empty result (a server with no series is
misconfigured, not idle), or a non-numeric value. The gate's stderr line
says why, for example `capacity: defer: 3 requests waiting (max 0)`, so
the postmaster log shows why a child stalls. The reads go to the server
directly, ignoring any `http_proxy` in the environment.

On a child, an error of the gate itself defers too, where a main thread
would exit 2 and be woken: panel-state failing, a missing input, a root
rule a refuses. The line then reads `child: defer: gate error: <reason>`.
A thread is a child when the export's root carries
`X-Lkml-Parent-Thread` with any value, malformed included, judged before
panel-state runs; an export whose root cannot be read leaves the gate
unable to tell, and it errors as on a main thread.

A child seat that runs on another model (a codex or hosted-API seat)
needs no room on the model server. Name it in
`LKML_CAPACITY_EXEMPT_SEATS` and its wake skips the read, the decision
line ending `; capacity: exempt`; its gate errors exit 2 as on a main
thread, since there is no check to protect. The gate's rules judge it like
any other seat. A seat not named stays gated, so a missing or misspelt
entry costs a deferred wake, never an unchecked one on the model server.

The gate keeps no state and never retries: re-asking a deferred wake is
the postmaster's job. fork-sandbox's postmaster re-runs a deferred seat's
gate on a backoff timer, a bounded number of times
(`FORK_SANDBOX_WAKE_REGATE_BASE`, default 300 s, and
`FORK_SANDBOX_WAKE_REGATE_ATTEMPTS`, default 4). Once those are spent the
thread is flagged `wake-deferred`, and `lkml-panel-state.py` reports
`NEEDS-OPERATOR` until an operator wakes the seat. A deployment whose
postmaster has no re-gate timer gets that outcome on the first defer that
nothing else follows.

Two exceptions: the postmaster runs no wake gate for mail from the
operator, nor for a retry of a failed or silent wake or a held seat's
release. Operator mail on a child therefore wakes every seat it
addresses without a capacity check, busy server or not, and a child
seat whose run dies can respawn once without one.

## Ensemble pass

An ensemble pass is a sub-panel whose digest can **block** the main panel.
Its seats each run one stock review of the change, unaltered, and post it;
its secretary verifies the pooled findings and writes a digest whose
blocking items hold sign-off until they are fixed or overruled. Several
independent stock reviews, checked by one verifier, catch defects that any
single review finds only some of the time.

It is opt-in per thread. Everything below applies only to a main thread
whose root carries `X-Lkml-Ensemble: required`; every other sub-panel keeps
the advisory contract above, and a thread without the header is judged
exactly as before. Any other value of the header is a reason (fail closed).

lkml-review supplies the rules, the gate's view and the personas
(`fleet/personas/ens-ccr.md`, `ens-cxr.md`, `ens-verifier.md`). The
**opener** that starts a pass, the relay, and the seats' registration live
outside this repo.

### A pass

A pass reviews one sha: the main thread's current frozen head (the PR's
head), never an author's respin tip. A deployment opens one at v1 and one
when the panel would sign off. The opener:

1. Starts a child thread (`fleet/kickoffs/sub-panel.md`) whose root carries
   `X-Lkml-Parent-Thread`, `X-Lkml-Ensemble-Pass: <sha> <attempt>` and
   `X-Lkml-Ensemble-Base: <base sha>`, with the PR description attached as
   `pr-description.md` and the operator's prior rulings as
   `prior-rulings.md` ("Prior rulings", below). The seats and the verifier
   read the base from that header and never compute one.
2. Posts a **marker** into the parent: From `@ensemble-opener`, `To:` the
   root's `From:` (it wakes nobody), carrying
   `X-Lkml-Ensemble-Started: <child thread id> <sha> <attempt>`. It never
   carries `X-Lkml-Sub-Panel` or `X-Lkml-Digest-Of`. A marker from any other
   sender is ignored.

The base comes from the gate (`ensemble.base`, below): the `Base: <sha>`
line of the message that set the frozen head, the root or the newest
upstream-moved mail for that head. With no usable line it is null, and the
opener must not open a pass.

Each seat answers once with a verdict line, so the child never waits on
it. A seat whose tool failed posts `REVIEW FAILED:` or `SKILL
UNAVAILABLE:` and `Question`; the verifier counts it as missing, never as
clean, and writes `Digest-Incomplete: <seats>` above `Digest-Blocking`.

The digest numbers its items `B<n>` (blocking), `Q<n>` (questions for the
author) and `N<n>` (non-blocking), each on a heading line `### B<n>.` and
so on, and `Digest-Blocking` equals the number of `B` items. It is relayed
into the parent as any digest is ("The relayed digest"), carrying the
child's `X-Review-Target`.

### Resolving items

On the parent:

- `Digest-Overrule: <digest id> B<n> -- <reason>` from `@operator`, alone
  on its line, removes that blocking item. The id is the relayed message's
  or its `X-Lkml-Digest-Of`. Nobody else can overrule: not the author, not
  `@core`.
- A line `Q<n>: <answer>` from the author, unquoted, in a message after the
  digest (a cover or a reply) answers that question.
- `Digest-Waive: <sha> -- <reason>` from `@operator` says that sha needs no
  pass.

A blocking item is fixed by a new head: the next sign-off gets a new pass.
`fleet/personas/pr-author.md`, "Ensemble digests", has the author's side.

### Prior rulings

Each pass is a fresh set of reviewers. Left alone, the next pass finds an
overruled item again, its digest blocks again, and the operator overrules
it again, for as many passes as the finding keeps turning up. So the
opener runs, when it opens a pass,

    lkml-prior-rulings.py --export-file <the parent's mail export>

and attaches its stdout to the child root as `prior-rulings.md`. The file
lists every ruling: the overrule line, the head its digest reviewed (the
digest's `X-Review-Target`, else the sha of the `@ensemble-opener` marker
that names the digest's child thread, else the head on its `Sub-panel
digest:` line, else `unknown`) and the overruled item's full text, quoted:
everything from its `### B<n>.` heading to the next item heading, `##`
section heading or trailer, so `###` subheadings inside it stay in. With none it
says so in one line.

A ruling is exactly what the gate honours: the script calls
`lkml-panel-state.py`'s own matching, so its `(digest, B<n>)` pairs are
the gate's `ensemble.overruled` for the same export, across every head and
attempt, whoever posted as `@operator`. An overrule the gate ignored (no
such digest, no such item, a child with no marker) is left out, with a
note on stderr. An unreadable or malformed export exits non-zero; it
never prints an empty file.

The verifier (`ens-verifier.md`, step 5) lists a finding under its
digest's `## Already ruled` section, not as a `B` or `Q` item, only when it
is the same failure as a ruled item, on code that has not changed since
the ruled head in a way that matters. Anything the ruling did not cover is
judged as before. That section is prose for the reader: the gate reads
only the `### B<n>.` and `### Q<n>.` headings, so a bullet there that
mentions `B3` adds no item and does not change `Digest-Blocking`.

### What the gate reports

`lkml-panel-state.py` adds two keys, both null on a thread without the
opt-in:

| Key | Value |
|---|---|
| `pending_reason` | `ensemble-pass-missing` or `ensemble-pass-running` with status `PENDING`, else null |
| `ensemble` | `{"sha", "base", "state", "attempt", "child_thread", "started_at", "clock_from", "digest_message_id", "digest_blocking", "blocking_open", "questions_open", "overruled", "waived_by", "digests"}` |

`ensemble.state` is the pass for `ensemble.sha`, judged from the newest
attempt's marker and its child's digest:

| State | When |
|---|---|
| `missing` | no marker for the sha |
| `running` | a marker, no digest yet, time left |
| `finished` | a complete, well-formed digest |
| `failed` | the digest says `Digest-Incomplete`, or its `Digest-Blocking` disagrees with its `B` items, or 90 minutes passed with no digest (or no marker) |
| `waived` | an `@operator` `Digest-Waive` for the sha |

The 90 minutes run from the later of the secretary's `CONVERGED` message
and the newest marker, so a re-run restarts the clock, and a pass that
never opens still ends in `FAILED` (state `failed`, so it can be re-run).
On a carry, whose secretary trailer is an older version's, the clock
starts no earlier than the push that set the head.

The pass changes the status only where the panel would otherwise be
`CONVERGED` with `SIGNED-OFF`. A `RESPIN` convergence is untouched. In that
place:

- `missing` or `running`: `PENDING`, with `pending_reason`;
- `failed`: `FAILED`, with a reason saying why;
- `finished` with a `B` item not overruled, or a `Q` item unanswered: a
  reason naming the ids, so the thread reads `IN-PROGRESS` or `STALLED`;
- `finished` with nothing open, or `waived`: `CONVERGED`, `SIGNED-OFF`.

`ensemble.digests` lists every ensemble digest on the parent with `owed`:
whether the author still owes it something (a `B` item no later cover of
the author's has addressed, or a `Q` item unanswered). An incomplete or
malformed digest owes nothing.

### The wake gate

For an ensemble digest the gate reads `owed` from the panel state:

- Rule p wakes the author on an ensemble digest only when it is owed. A
  clean pass after sign-off wakes nobody.
- Rule q holds the secretary while an ensemble digest is owed, in place
  of the cover / reply test above.

### Re-running a pass

A `FAILED` pass is re-run by asking the opener for the next attempt; it
opens one only on that explicit ask, never on other activity. With
fork-sandbox's postmaster that is:

    FS_ENSEMBLE_RERUN=1 fork-sandbox-postmaster.sh hook fire --thread <tid> --event on-quiescent

The new attempt's marker restarts the clock, and its digest is the one that
counts. The alternative is an `@operator` `Digest-Waive`.

## Configuring the fleet

In the cluster, each seat needs keys that only fleet.yaml can carry.
fork-sandbox refuses `backend`, `endpoint`, `grant` and `review-target` in
persona frontmatter, because a seat must not be able to choose its own
backend or promote itself to moving the target. The personas in this repo
therefore stay backend-neutral. The cluster placement lives in the fleet
file, which `lkml-fleet.sh` reads from `~/.config/lkml/fleet.yaml` (or from
`LKML_FLEET_FILE`).

An example, with invented names throughout:

```yaml
agents:
  # claude/opus from the persona frontmatter: the seats whose judgment
  # decides the outcome.
  pr-author:
    network: pinned
    backend: k8s
    review-target: sets          # the only seat that moves the target
    grant: required              # only if its tests must reach the preview environment
  core:
    network: pinned
    backend: k8s
    review-target: follow
    grant: required
  secretary:
    network: pinned
    backend: k8s
    review-target: follow        # required; see below
  # pi on a cluster model endpoint for the other reviewers.
  tests:
    harness: pi
    model: example-coder-medium
    network: pinned
    backend: k8s
    endpoint: gpu-pool-a
    review-target: follow
    grant: required
  docs:
    harness: pi
    model: example-coder-medium
    network: pinned
    backend: k8s
    endpoint: gpu-pool-a
    review-target: follow        # reads code only; no grant needed
  # architecture, newcomer and security follow the same shape as docs,
  # with grant: required on any seat that must reach the preview environment.
  # devils-advocate keeps claude/opus from its frontmatter, like core.
  # operability and second-opinion are pi in their frontmatter but name no
  # model, so the fleet entry supplies the model and the endpoint.
  operability:
    model: example-coder-medium
    network: pinned
    backend: k8s
    endpoint: gpu-pool-a
    review-target: follow
  # second-opinion: the same shape as operability.
  # author, ci and distiller are not on the roster; see below.
  author:
    harness: pi
    model: example-coder-medium
    network: pinned
    backend: k8s
    endpoint: gpu-pool-a
  # ci and distiller: the same shape as author.
```

What each key does here:

- **`backend: k8s`** runs the seat's wake as a Job in the cluster.
  `review-target` and `grant` are accepted only on such a seat.
- **`network: pinned`**: a k8s seat cannot run sealed, because its egress is
  governed by the cluster's NetworkPolicy instead.
- **`endpoint`** names one of the model endpoints registered with the
  cluster's model proxy. It is a label, not a URL.
- **`review-target: sets`** goes on the author, and on at most one seat per
  fleet. Only that seat's `Version:` key moves the target.
- **`review-target: follow`** goes on every panel seat **and on the
  secretary**. A `follow` seat is spawned at the current target, and its
  replies carry that target's `X-Review-Target`. If the secretary is not
  `follow`, its summary carries no target. `lkml-panel-state.py` then never
  counts its trailer as on target, and the panel can never reach
  `CONVERGED`.
- **`grant: required`** goes on seats that must reach the thread's preview
  environment. Such a seat waits until the thread has a grant. If the
  kickoff sent none, the postmaster flags the thread (`no-grant`) and
  `lkml-panel-state.py` reports `NEEDS-OPERATOR`. A kickoff sent with
  `--grant-pending` holds the seat quietly instead, until `fork-sandbox mail
  grant` arrives or the postmaster's grant-pending timeout runs out.

- **Every persona file is an agent**, including the ones the pr-review
  roster never addresses (`author`, `ci`, `distiller`). A cluster postmaster
  refuses local seats, so each of those needs a `backend: k8s` entry too.
  Putting them on pi means a stray address never spends a claude
  subscription.

The fleet entry wins over the persona frontmatter field by field, and it
cannot unset a field. `ci`, `operability` and `second-opinion` name
`harness: pi` and no model; every other persona names `harness: claude`,
with `model: opus` for the authors, core, devils-advocate, security and
secretary and `sonnet` for the rest. So a seat moved to pi must name a
model its endpoint serves, or it inherits a claude model name. A pi
persona with no model is where the fleet entry pins `model` and
`endpoint` for the site. Without them, a `backend: k8s` seat falls back to
the k8s install's defaults (`K8S_DEFAULT_ENDPOINT`, `K8S_DEFAULT_MODEL`)
and to discovery of the single endpoint and the single model it serves.
It fails only when those are ambiguous or unavailable. So pin them in the
fleet entry rather than rely on whatever the install happens to serve.

A claude seat in the cluster needs a claude credential installed with the
postmaster. See "Claude seats in a cluster postmaster" in fork-sandbox's
`docs/cluster-postmaster.md`. The personas were written and tuned against
claude. On pi, their behaviour is unproven until a panel has shown it.

The postmaster routing the thread must see this fleet file and this repo's
`fleet/personas/`. `lkml-fleet.sh` exports both as
`FORK_SANDBOX_FLEET_FILE` and `FORK_SANDBOX_PERSONAS_DIR`, and
`install --postmaster` reads the same two variables. It also exports
`FORK_SANDBOX_PROMPTS_DIR` as `fleet/prompts/`, which holds
`protocol-reviewer.md`: the shared protocol every role-only reviewer
persona names with `protocol: reviewer`. That variable is only the
runtime lookup. `install --postmaster` does not read it; it ships the
`prompts/` directory of its own config directory, so `fleet/prompts/`'s
`protocol-*.md` files must be copied there first (a deploy repo's CI
does this). So the cluster install is:

```bash
LKML_FLEET_FILE=<cluster fleet file> lkml-fleet.sh k8s install --postmaster
```

Check the file first with `lkml-fleet.sh fleet check --cluster` under the
same `LKML_FLEET_FILE`. Set `FORK_SANDBOX_CLUSTER_CLAUDE=1` for that check
when the install will carry a claude credential.

### Gating the author's and the secretary's wakes

Reviewers reply `To: @pr-author`, so the postmaster wakes the author on
every reply, and most of those wakes find a reviewer still unanswered. Each
one spends a spawn. Reviewers also Cc the secretary on every verdict, which
would wake it on every one. A `wake-when` gate lets the postmaster ask first:

```yaml
budget-reserve: {spawns: 2, agents: [pr-author, secretary]}
agents:
  pr-author:
    wake-when: lkml-panel
  secretary:
    wake-when: lkml-panel
  # On a sub-panel, every child seat as well: see "Sub-panel capacity".
```

- **`wake-when: lkml-panel`** goes on the main panel's `pr-author` and
  `secretary` agents. A deployment that runs a sub-panel puts it on every
  child seat as well, reviewers included, so their wakes wait for room on
  the model server (see "Sub-panel capacity"); left off a child reviewer,
  that seat spawns with no capacity check. The postmaster runs
  `$FORK_SANDBOX_HOOKS_DIR/wake-when.lkml-panel` before each spawn of a
  gated seat; on a main thread, the gate wakes any seat but the author and
  the secretary unconditionally. For the
  author, the gate asks `lkml-panel-state.py` whether every panel seat
  holds a verdict on the current version, and defers the wake until they
  do. A carried verdict counts as answered, so a `recheck`
  version waits only on the seats it lists and the seats with nothing to
  carry, and a `carry` version only on a seat with nothing to carry;
  a seat escalated in by a push is a panel reviewer like any other. A human
  push, mail from anyone not on the panel, and a thread with no target always
  wake the author. So does a reviewer's block or question once every seat
  still waited on has run on the current target and posted nothing, with no
  retry pending (the postmaster re-runs a deferred gate after each zero-reply
  harvest), or had its wake fail for good: its retries spent, no run live
  or held, no clean run since, and no message To it since its failed run's
  trigger (fork-sandbox's "Seats whose wake failed for good"). No reply is
  coming, and waiting would strand the author.
- **Closing in one wake.** The verdict that settles the panel (every seat
  positive, or overruled, on the current target) reaches both seats. The
  gate wakes the secretary on it to close the panel, and skips the author,
  whose only move would be to ask the secretary. On any other reviewer
  reply the secretary is skipped: a seat not yet settled, a human push not
  yet answered by a version, a secretary run live or due for a retry, or a
  summary already posted on the target. A message from the author or from
  `@operator` always wakes the secretary, so the author's `Version-Limit`
  request and a deliberate request work as before. On a thread that is not
  a PR panel (a root naming no `Author:`, `Panel:` or `Secretary:`, as in a
  series review or a solo `To: @secretary` request) the gate wakes the
  secretary without judging it. The author is skipped only when the
  secretary is woken on the same message; a secretary run already live on
  that message, spawned before the author's gate ran, counts as woken. A settling verdict
  that missed the secretary wakes the author, which asks the secretary as
  it always has; a forgotten `Cc:` costs one wake, and never leaves a
  converged panel with nobody woken. The secretary still verifies the panel
  from the thread, and writes `IN-PROGRESS` if its own reading disagrees.
- **Sub-panels.** A relayed sub-panel digest (`X-Lkml-Sub-Panel`, `To:` the
  author, from a non-seat) always wakes the author. On a child thread the
  secretary wakes once every seat has answered, whatever the verdicts. See
  "Sub-panel".
- **`budget-reserve`** names both seats because the author's final post
  comes before the secretary's verdict. A reserve held for the secretary
  alone would refuse that post, and the secretary would never be woken.
- **Staging.** Run `lkml-wake-gate-install.sh`, then `lkml-wake-gate-install.sh
  --check`, before `install --postmaster`. The gate runs a staged copy of
  `lkml-panel-state.py`, and `--check` fails when that copy has drifted from
  the repo's.
- **Exit codes.** 0 wakes the seat. 1 defers the seat: nothing spawns and
  no budget is spent, and the seat's next wake sees the whole thread. 3
  skips the seat by design: nothing spawns, no budget is spent, no
  `wake-deferred` record is kept, and any standing defer for that seat on
  that thread is cleared. 2 means the gate itself failed (a missing input,
  or `lkml-panel-state.py` erroring); the postmaster wakes the seat anyway
  and logs `wake-gate-error`, so look for that in the postmaster log.
- **Exit 3 needs a postmaster that knows it.** fork-sandbox's postmaster
  adds the skip contract; an older one treats 3 as an unknown exit, fails
  open and wakes the seat. Nothing is lost, but nothing is saved either:
  the secretary wakes on every verdict that Cc's it (and writes an
  `IN-PROGRESS` summary for a panel still open), and the author wakes on the
  settling verdict too. Upgrade the postmaster before putting
  `wake-when: lkml-panel` on the secretary. A defer that no later reply ever wakes shows
  up as a `wake-deferred` flag, which `lkml-panel-state.py` reports as
  `NEEDS-OPERATOR`.

### The fix size and the author wake's handovers

A reviewer's blocking verdict (`Changes-requested` or `NAK`) may state the
size of the fix it asks for as a line of its own, directly above the verdict
line (the verdict stays the last non-empty line of the reply):

```
Fix-Size: s
Changes-requested: the loop leaks the buffer on the error path.
```

The key is case-sensitive and the value is one of `xs`, `s`, `m`, `l`;
surrounding whitespace is ignored, a quoted (`>`) line never counts, and the
last such line of the message wins. A blocking verdict with no such line, or
with a last one that is any other value, counts as `m`, so an unsized review
never gets the smallest pipeline. A `Question` is never sized.

The size of a wake is the largest `Fix-Size` over the open blocking verdicts
of GATING seats: each gating seat's latest verdict on the current version,
when it blocks (a block carried onto the version counts; an overruled one does
not). An advisory seat's verdict sizes nothing, and a wake with no open
blocking verdict (a human push, a question, a dispute) has no size.

When the gate decides to wake the author seat (exit 0), it can hand the
spawner three values, each as one value and nothing else in a file named by an
optional environment variable. A variable that is unset or empty means no
handover and the gate behaves as it does without this feature. Nothing is
written for a skip, a defer, an error, or a wake of any other seat, and a
file already at the path is never touched when there is nothing to write.

With `FS_HOOK_ADVISORY=1` the gate makes no decision and runs no capacity
probe: it writes the author seat's handovers as an author wake would, and
exits 0. The spawner uses this on a wake that skips the gate, so that wake
still gets its finalize floor.

| Variable | The file holds | Not written when |
|---|---|---|
| `FS_HOOK_PIPELINE_SIZE_FILE` | the wake's fix size (`xs`, `s`, `m` or `l`) | no gating seat blocks |
| `FS_HOOK_FINALIZE_FLOOR_FILE` | one full sha: the frozen head of the posted review target, the lowest commit the finalize script may rewrite history down to (an author version: its cover's `Frozen-Head:`; a head the human pushed, the root included: that head) | the thread does not establish it |
| `FS_HOOK_CHECKOUT_FILE` | one full sha: the head the human pushed, for an integration wake | the wake is not an integration wake, or the pushed sha is not a full one |

An **integration wake** is the wake in which the author resets its branch to
the pushed head and posts it unchanged. `lkml-panel-state.py` decides it,
from the persona's checklist ("Has the human author pushed?"): the newest push
that is not a carry (an `X-Upstream-Head` header, `X-Lkml-Push-Mode: carry`
skipped) is unanswered, which means no later author cover carries
`Frozen-Head: <that sha>`; and every seat owed on the current version has
replied, or the author has already asked the Secretary for it. For an
integration wake, when `FS_HOOK_CHECKOUT_FILE` is set, the gate writes the
checkout and neither a floor nor a size; every other author wake writes
nothing there and hands over size and floor as above.

A value that cannot be worked out, or a file that cannot be written, never
changes the decision: the gate writes nothing for it, prints one more line
`lkml-wake-gate: handover: ...` after the decision line saying why, and exits
as it would have without the variable. With no handover variable set, stderr
is the one decision line.

#### `lkml-author-finalize.sh`

The runner calls it once, in the wake's clone, after the last leg of a
composed author wake that made a commit, with no agent session alive. The
legs leave `fixup!` commits so each review reads exactly the new work; the
script folds them once and makes the cover true of the folded branch.

Inputs, each a flag with an environment fallback: `--base` (`FS_FINALIZE_BASE`,
the sha the wake started from, the previous version's review target),
`--floor` (`FS_FINALIZE_FLOOR`, else the base: the lowest commit history may be
rewritten down to, the frozen head when the gate handed one over),
`--reply` (`FS_FINALIZE_REPLY`, the cover the wake wrote, writable), `--repo`
(default the current directory) and `--branch` (default the checked-out
branch; it need not be checked out). The cover carries `Frozen-Head: <sha>`
and `Described-Tip: <sha>`, the branch as the last leg left it, each alone on
its line in the body.

In order: it refuses unless the floor is the base or below it, the base is an
ancestor of the branch and no merge commit lies above the floor; refuses
unless the cover carries `Frozen-Head` and `Described-Tip`, each a full sha
naming a commit, `Described-Tip` is the branch's sha (the stale cover) and
`Frozen-Head` is the floor or below it (above it the cover is false; strictly
below it folding stops at the floor, said on stderr); folds
(`git rebase -i --autosquash <floor>`) in a scratch detached worktree under a
private hooks directory, so the checked-out branch is never rebased in place;
refuses unless the tree is unchanged; runs `lkml-series-check.sh` with the
cover's `Frozen-Head` as the boundary and refuses on its failure; then makes
the cover true: the `0/<K>` commit count, the range-diff in the first
`## Since v<N>` section, every sha naming a rewritten commit, and
`Described-Tip`. The reply is written first and the branch ref moved last, by
compare-and-swap, with the reply put back if the swap loses or the run is
interrupted (TERM, INT, an error) before the ref moved; such a run is re-run
with the same arguments. Only an untrappable kill between the two writes
leaves a cover naming the folded tip over an unfolded branch, which a re-run
refuses as stale. A run that folded nothing writes nothing, and a second run
on a folded branch changes nothing and exits 0.

Exit status: 0 done. 2 means the branch is fine and the reply does not
describe it: `Frozen-Head` or `Described-Tip` is missing or is not a full sha
naming a commit, `Described-Tip` is not the branch's sha, or `Frozen-Head` is
above the floor or unrelated to it. A rewritten reply alone cures each of
these, so a runner may answer exit 2 with one retry that changes only the
reply; the first line of stderr then names the line the cover must carry,
with the full sha. 1 is every other refusal, usage errors included. On any
refusal the reason is the first line of stderr
and the ref and the reply file are byte for byte as they were. It runs
`git rebase` and `git worktree` in `--repo` with the repository's hooks,
editors, pagers and signing neutralised, so call it where the wake's own legs
ran, not on a repository you do not trust.

A runner that executes the finalize step with nothing else from this checkout
present runs a generated file instead. `lkml-author-finalize-bundle.sh
--output FILE` writes one POSIX sh file that carries this script and
everything it runs; `lkml-author-finalize-bundle.sh --check FILE` exits 0
only when FILE is a regular executable file with exactly the bytes `--output`
would write now. The file is run as `sh FILE` in the clone, takes
`FS_FINALIZE_BASE`, `FS_FINALIZE_FLOOR` and `FS_FINALIZE_REPLY` from the
environment, and behaves as the script does given the same values. It needs
`bash`, `python3`, `git` and `grep` on PATH, besides `sed`, `awk` and
coreutils, and writes only under `${TMPDIR:-/tmp}`, the clone and the reply.
The script runs in a process group of its own. A TERM or INT sent to the
file is passed on to that group, so the reply is put back as above; a group
still there five seconds later is killed, because a KILL sent to the file
would not reach it. The file then exits 143 (130 on INT). A deploy stages the
file from a pinned checkout and runs `--check` before relying on it.

## Known limits

- Nothing wakes a thread when an operator question times out: no mail
  arrives, and the gate only reads the clock when it is asked. The secretary
  and the author count a question to `@operator` given beside a positive
  verdict as that verdict, so the secretary's on-target CONVERGED can stand
  with the question open and the gate converges when the question is answered
  or times out, on its next read. A message that is only a question leaves
  the secretary writing IN-PROGRESS, and nothing revisits that after a
  timeout; reviewers are told never to send one.
- A reviewer that Cc's another seat can buy that seat an extra wake on the
  same version. The author and the secretary both read a seat's *latest*
  reply on vN, so an extra reply can replace the seat's earlier verdict.
