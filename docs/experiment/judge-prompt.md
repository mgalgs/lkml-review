# Score one code review against a fixed defect list

## Commit contract

You make no commits. Your output is two files in the outbox, `score.json`
and `score.md`. Write `score.json` first, as soon as you have scored every
defect, then `score.md`. A run that ends without `score.json` in the outbox
has produced nothing.

## Task

The attachments directory holds three files, sometimes a fourth:

- `rubric.md`: how to score. Follow it exactly. It is the whole method.
- `review.md`: one reviewer's reply to one version of a patch series.
- `defects.md`: the defects that exist at the reviewed commit, one per
  `##` heading, the first word of the heading being the defect's id. For
  a control case it says there are no defects to score.
- `context.md` (only for some cases): the thread as it stood when the
  reviewer was woken. If it is present, use it read-only to check what
  the review claims about the discussion (who said what, what an earlier
  version did, what was already answered). Never score text that appears
  only in `context.md`: a defect counts only if `review.md` raises it.

The clone is checked out at the reviewed commit. Use it read-only, only to
check whether a sentence in the review refers to the same code as a
defect, and to make the `real`/`plausible`/`wrong` call on other blocking
points.

You do not know which reviewer instructions produced the review, and you
should not guess. Score the text.

## Rules

- Do not edit, commit or run the project's test suite. This is a reading
  task.
- Quote the review verbatim, at most three lines per quote.
- Use the ids from `defects.md` as the keys under `"defects"` in
  `score.json`. A control case has none: leave `"defects"` empty and list
  every blocking point in `"other_blocking"`.
- `score.json` must carry `defects`, `verdict` and `other_blocking`
  exactly as the rubric's output section shows. A score file missing a
  defect id, or with a call outside `real`, `plausible` and `wrong`, is
  discarded and the run repeated.

## Final message

Five lines: the score per defect id, the verdict tag, the count of other
blocking points by call, anything in the rubric you found ambiguous for
this review, and anything you are unsure of.
