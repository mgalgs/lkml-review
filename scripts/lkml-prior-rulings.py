#!/usr/bin/env python3
"""lkml-prior-rulings.py — the operator's prior rulings on a pull
request's ensemble digests, as the markdown file an ensemble verifier reads.

Usage: lkml-prior-rulings.py --export-file <f>
       lkml-prior-rulings.py -h|--help

<f> is a main thread's `fork-sandbox mail export <thread> --json` (the
document lkml-panel-state.py --export-file reads; '-' is stdin). The
output, on stdout, is prior-rulings.md: every blocking item @operator has
overruled on that thread's ensemble digests, each with the overrule line,
the head its digest reviewed and the item's full text quoted. The
ensemble opener runs this when it opens a pass and attaches the output to
the pass's child root; fleet/personas/ens-verifier.md (step 5) lists a
finding the operator already ruled on under "Already ruled" instead of
raising it again.

Why this exists: each ensemble pass is a fresh set of reviewers. Without
the rulings, the next pass raises an overruled finding again, its digest
blocks the panel again, and the operator overrules it again -- for as
many passes as the finding keeps being found.

A ruling is exactly what the gate honours. The (digest, B<n>) pairs
printed are the ones lkml-panel-state.py puts in ensemble.overruled for
the same export: @operator's unquoted `Digest-Overrule: <digest id> B<n>
-- <reason>` lines (whoever typed them), matched to a relayed ensemble
digest by its message id or its X-Lkml-Digest-Of, whose B item exists,
on a child thread an @ensemble-opener marker names -- on every head, not
just the current one. The matching itself is the gate's: this script
loads its sibling lkml-panel-state.py and calls its message
normalisation and its digest and overrule matching
(ensemble_digest_rulings). The matching's inputs -- the opt-in, the
roster, the tier, the panel and the markers -- it re-derives by calling
the same lkml-panel-state.py helpers build_state calls, in the same
way; that preamble is repeated here, not shared. The suite's
pair-equality tests (every fixture's pairs against the gate's
ensemble.overruled) are what keep it in step with build_state. An
overrule the gate ignored decided nothing, and a list that drifted from
the gate would suppress findings nobody ruled on.

An overrule line that closes nothing -- it names no ensemble digest, or a
B the digest lacks, or a B an earlier line already closed -- is left out
of the file, with a one-line note on stderr. So is the note for an
unreadable message in the export (the gate skips it too). On a thread
the gate does not run an ensemble pass on -- a sub-panel, or a root
without X-Lkml-Ensemble -- the gate honours no overrule, so the file
says "None" and stderr says why.

Output, rulings in thread order of the overrule message, then line order
within it:

    # Prior operator rulings

    @operator overruled these blocking items from earlier ensemble ...

    ## Ruling 1: digest <first 8 chars of the id as written> B<n> (reviewed head <sha>)

    Digest-Overrule: <digest id as written> B<n> -- <reason>

    > ### B<n>. <summary>
    > - Where: ...

The quote is the item's text in the first digest the line closes it on:
from its `### B<n>.` heading up to the next unquoted line the gate reads
as an item heading (`### B<n>.`, `### Q<n>.`, `### N<n>.`), the next
unquoted section heading (`##`, blanks, text; not `###`), or a
Digest-Blocking:/Digest-Incomplete: trailer, trailing blank lines
dropped. A `### Repro` or other `###` subheading inside the item is part
of it. The reviewed head is that digest's X-Review-Target sha, else the
sha of the @ensemble-opener marker that names its child thread (the one
the gate matched it by), else the <head> on its first line `Sub-panel
digest: <k> reviews of <base>..<head>`, else `unknown`. With no rulings the file says "None: ..."
-- which is printed only after the export was read and judged.

Exit 0 when the file was printed; 1 when the export is unreadable or
malformed -- including a message record that is neither a readable
message nor the mail store's `error` placeholder ("Error: <file>: ..."
on stderr, nothing on stdout); 2 on a
usage error. Python 3 stdlib only; writes nothing anywhere.
"""

import importlib.util
import os
import re
import sys

USAGE = """\
Usage: lkml-prior-rulings.py --export-file <f>
       lkml-prior-rulings.py -h|--help"""

TITLE = "# Prior operator rulings"
INTRO = ("@operator overruled these blocking items from earlier ensemble "
         "digests of this pull request. Each item was judged against the "
         "head its digest reviewed, named below.")
NONE = ("None: @operator has overruled no blocking item on this pull "
        "request's ensemble digests.")
# A section heading as the gate's template writes one: `##`, blanks the
# way the gate matches them, then text. `###` is a subheading, not this.
SECTION_RE = re.compile(r"##[ \t]+\S.*")
DIGEST_TITLE_RE = re.compile(
    r"Sub-panel digest:[ \t]+\S+[ \t]+reviews?[ \t]+of[ \t]+(\S+)\.\.(\S+)")


def load_panel_state():
    """The sibling lkml-panel-state.py, as a module."""
    here = os.path.dirname(os.path.realpath(__file__))
    path = os.path.join(here, "lkml-panel-state.py")
    spec = importlib.util.spec_from_file_location("lkml_panel_state", path)
    if spec is None or not os.path.isfile(path):
        raise SystemExit(f"Error: cannot load {path}")
    mod = importlib.util.module_from_spec(spec)
    sys.dont_write_bytecode = True
    spec.loader.exec_module(mod)
    return mod


def reviewed_head(ps, m, marker_sha):
    """The head a digest reviewed: its X-Review-Target sha, else the sha
    of the @ensemble-opener marker for its child thread, else the head on
    its `Sub-panel digest:` first line, else 'unknown'."""
    if m["sha"]:
        return m["sha"]
    if marker_sha:
        return marker_sha
    for ln in m["body"].split("\n"):
        if ln.strip(ps.SPACE) == "":
            continue
        mt = DIGEST_TITLE_RE.match(ln.strip(ps.SPACE))
        if mt and ps.HEX_SHA_RE.match(mt.group(2)):
            return mt.group(2).lower()
        break
    return "unknown"


def item_text(ps, body, bid):
    """B item `bid`'s lines in a digest body: its unquoted heading (the
    gate's DIGEST_ITEM_RE) up to the next unquoted item heading the gate
    recognises, the next unquoted `## ` section heading, or a
    Digest-Blocking:/Digest-Incomplete: trailer. A `### Repro` or other
    `###` subheading that is not an item heading stays in the item."""
    lines = body.split("\n")
    out = None
    for ln in lines:
        bare = ln.strip(ps.SPACE)
        if out is None:
            mt = (None if ps.QUOTED_RE.match(ln)
                  else ps.DIGEST_ITEM_RE.fullmatch(bare))
            if mt and ps.item_key(mt.group(1), mt.group(2)) == bid:
                out = [ln.rstrip("\r")]
            continue
        quoted = ps.QUOTED_RE.match(ln)
        if ((not quoted and (ps.DIGEST_ITEM_RE.fullmatch(bare)
                             or SECTION_RE.fullmatch(bare)))
                or bare.startswith(ps.DIGEST_BLOCKING_PREFIX)
                or bare.startswith(ps.DIGEST_INCOMPLETE_PREFIX)):
            break
        out.append(ln.rstrip("\r"))
    out = out or []
    while out and out[-1].strip(ps.SPACE) == "":
        out.pop()
    return out


def rulings_of(ps, export, notes):
    """An export -> [(overrule, digest message, marker sha)], the gate's
    rulings in overrule-line order; the marker sha is that of the
    @ensemble-opener marker naming the digest's child thread. Raises ps.InputError on a malformed export."""
    if not isinstance(export, dict) or not isinstance(export.get("thread"), str) \
            or not isinstance(export.get("messages"), list):
        raise ps.InputError("mail export is not a thread object "
                            "(want 'thread' and 'messages')")
    pairs = [(r, ps.normalize_message(r)) for r in export["messages"]]
    msgs = sorted((m for _, m in pairs), key=lambda m: m["seq"])
    # The mail store marks a message it could not read with an `error`
    # placeholder; that is an unreadable message, noted below. A record
    # without one that still lacks what a message needs is a malformed
    # export, and a ruling it held would vanish into a "None" file.
    broken = sorted(m["seq"] for r, m in pairs
                    if not m["ok"] and "error" not in r)
    if broken:
        raise ps.InputError(
            "malformed message record(s) (seq "
            + ", ".join(map(str, broken))
            + "): want string 'from' and 'body' and a 'headers' list")
    if not msgs:
        raise ps.InputError("the thread has no messages")
    root = msgs[0]
    if not root["ok"]:
        raise ps.InputError("the thread root is unreadable")
    bad = [str(m["seq"]) for m in msgs if not m["ok"]]
    if bad:
        notes.append(f"{len(bad)} unreadable message(s) in the export "
                     f"(seq {', '.join(bad)}); the gate skips them too")
    # The gate judges an ensemble pass, and so honours an overrule, only
    # on a main thread whose root opts in; elsewhere it rules on nothing.
    child, _, _ = ps.parse_parent_thread(root)
    required, _ = ps.parse_ensemble_opt_in(root, child)
    if not required:
        notes.append("the thread is not an ensemble-gated main thread "
                     f"(no {ps.ENSEMBLE_HEADER} on a main-thread root); "
                     "the gate honours no overrule here")
        return []
    # The panel a digest must not come from, as the gate computes it.
    roster, _ = ps.parse_roster(root)
    tier, _ = ps.parse_tier(root)
    _, panel, _, _ = ps.parse_pushes(msgs, roster["panel"], tier)
    markers, _ = ps.parse_ensemble_markers(msgs)
    by_child = {mk["child"]: mk for mk in markers}
    overrules, matched = ps.ensemble_digest_rulings(msgs, roster, panel,
                                                    by_child)
    out = []
    for i, o in enumerate(overrules):
        line = f"Digest-Overrule: {o['target']} {o['id']}"
        closes = [(m, by_child[child]["sha"])
                  for m, child, _, _, ruled in matched
                  if ruled.get(o["id"]) == i]
        if closes:
            out.append((o,) + closes[0])
            continue
        named = [(m, parsed[0], ruled) for m, _, of, parsed, ruled in matched
                 if o["target"] in (m["id"], of)]
        if not named:
            why = "names no relayed ensemble digest"
        elif not any(o["id"] in blocking for _, blocking, _ in named):
            why = f"the digest has no {o['id']}"
        else:
            why = f"an earlier line already overruled {o['id']} there"
        notes.append(f"skipped {line} (message {o['message_id']}): {why}")
    return out


def render(ps, rulings):
    if not rulings:
        return f"{TITLE}\n\n{NONE}\n"
    parts = [TITLE, INTRO]
    for n, (o, m, marker_sha) in enumerate(rulings, 1):
        quoted = "\n".join("> " + ln if ln.strip(ps.SPACE) else ">"
                           for ln in item_text(ps, m["body"], o["id"]))
        parts.append(f"## Ruling {n}: digest {o['target'][:8]} {o['id']} "
                     f"(reviewed head {reviewed_head(ps, m, marker_sha)})")
        parts.append(f"Digest-Overrule: {o['target']} {o['id']} -- "
                     f"{o['reason']}")
        parts.append(quoted)
    return "\n\n".join(parts) + "\n"


def parse_args(argv):
    export, i = None, 0
    while i < len(argv):
        a = argv[i]
        if a in ("-h", "--help"):
            return None
        if a == "--export-file":
            if i + 1 >= len(argv):
                raise ValueError("--export-file requires a file")
            export = argv[i + 1]
            i += 1
        elif a.startswith("--export-file="):
            export = a[len("--export-file="):]
        else:
            raise ValueError(f"unknown argument '{a}'")
        i += 1
    if not export:
        raise ValueError("--export-file is required")
    return export


def main(argv):
    try:
        export_file = parse_args(argv)
    except ValueError as e:
        sys.stderr.write(f"Error: {e}\n{USAGE}\n")
        return 2
    if export_file is None:
        sys.stdout.write(__doc__)
        return 0
    ps = load_panel_state()
    notes = []
    try:
        export = ps.read_json(export_file, "mail export")
        rulings = rulings_of(ps, export, notes)
    except ps.InputError as e:
        msg = " ".join(str(e).split())
        sys.stderr.write(f"Error: {export_file}: {msg}\n")
        return 1
    for note in notes:
        sys.stderr.write(f"lkml-prior-rulings: {note}\n")
    sys.stdout.write(render(ps, rulings))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
