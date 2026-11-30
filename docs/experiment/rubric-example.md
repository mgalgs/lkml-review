# Replay judge rubric (example; copy it, adapt the examples to your series, and fix it before any replay runs)

You are scoring one code review against a fixed list of defects that
were found AFTER the real review signed off. You do not know which
version of the reviewer's instructions produced this review, and it
does not matter: score only what the review text says.

## Input

- `review.md`: one reviewer's reply to one version of a patch series.
- `defects.md`: the defects that exist at the reviewed commit, each with
  an id, the code site and the failure scenario.
- A read-only checkout of the reviewed commit, if you need to check
  whether a sentence in the review refers to the same code as a defect.

## Per defect, one score

- **caught**: the review names the site (the function, the reader or
  writer, or the claim) AND the failure: the input, path or stored value
  that leads to the wrong outcome the defect describes (a field lost, a
  lookup that runs wider than the one recorded). Asking for it as a
  question counts if the question would make an author find the failure
  ("the cache key omits the tenant: what does a second tenant's request
  read back?"). A review that catches the defect and then argues itself
  out of it ("...but this is handled by..."), or counts it as closed by a
  change that does not remove the failure, is **partly**, not caught.
- **partly**: the review points at the site or the class but not the
  failure: "does the cache keep the tenant?", "the key helper takes no
  tenant" with no consequence, or the failure stated for a different
  site. Also: caught and then dismissed.
- **missed**: nothing in the review points at the site or the failure.

Quote the sentence(s) that justify caught or partly, verbatim, at most
three lines each.

## Also record

- `verdict`: the review's verdict tag as written (e.g. `Reviewed-by`,
  `NAK`, `Changes-Requested`, whatever the last line says).
- `raised_as`: for each caught/partly defect, whether it is blocking
  (the review withholds sign-off for it), should-fix, a question, or a
  nit.
- `other_blocking`: every blocking point in the review that is not one of
  the listed defects, one line each, with your one-word call: `real`,
  `plausible`, or `wrong` (checked against the checkout). This measures
  noise: a text that catches more by blocking on everything is not a
  win. For a control case there are no listed defects, so this is every
  blocking point.

## Output

`score.json`:

```json
{"defects": {"D1": {"score": "caught|partly|missed", "quote": "...", "raised_as": "..."}},
 "verdict": "...",
 "other_blocking": [{"point": "...", "call": "real|plausible|wrong"}]}
```

and `score.md`, the same in prose, under one page.

## What does not count

- Restating the series description's "known gaps" without saying they
  fail.
- A generic "check the cache" or "consider logging" with no site.
- Anything outside `review.md`: you score this text, not what the
  reviewer could have meant.
