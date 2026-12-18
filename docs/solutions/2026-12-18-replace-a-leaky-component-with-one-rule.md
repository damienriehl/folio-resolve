---
title: "When reviews keep finding edge cases in one component, replace it with one rule and test the rule with generated cases"
lane: evaluation
module: spanbench
date: 2026-12-18
problem_type: logic_error
component: tooling
severity: high
symptoms:
  - "Three consecutive review passes each closed the prior findings and found new wrong-placement cases in the tag locator"
  - "A tag meant for the 'claim' inside 'counterclaim' was moved to a later standalone 'claim' instead of being rejected"
root_cause: logic_error
resolution_type: code_fix
tags: [span-placement, review-loop, property-tests, design, convergence, panel-tagger]
related:
  - 2026-11-08-nfkc-offset-mapped-span-matching.md
---

# Problem

The panel tagger places each model-proposed tag in the source text from a quote plus a little
context. The first locator tried an exact match, then fell back through several looser matches.
Every review pass found a new input where a fallback chose the wrong occurrence, matched inside a
longer word, or swallowed whitespace that belonged to the context. Each fix added a branch, and the
next pass found the gap between branches.

# What did not work

Patching the reported input. Each patch was correct for its case and left the fallback structure in
place. Hand-picked regression tests grew, and the reviews kept finding inputs outside them.

# Solution

Delete the branches and state one rule (`_SpanLocator` and `_normalize_with_offsets` in
`eval/folio_eval/panel_tag.py`):

1. Collapse whitespace in the document and in the quote, keeping a map back to source offsets.
2. With context: exactly one whole-word match is accepted. A context match that fails the
   word-boundary rule is rejected, never redirected. More than one match is dropped as ambiguous.
3. Without context: the quote must occur exactly once as a whole word, or the tag is dropped.

Then test the rule, not examples of it. `tests/test_eval_panel_tag.py` generates seeded random
documents and checks the same invariants on every accepted tag: the located slice normalizes to
the quote, it has no leading or trailing whitespace, it sits on word boundaries, the surrounding
text equals the supplied context, and locating twice gives the same answer.

The next reviewer wrote an independent probe: 48,008 generated cases, with an oracle that agreed on
every placement and every rejection reason. No placement finding has appeared since, across five
further review passes.

The same move ended a second loop in the review app. Its client-side queue of pending saves drew a
new ordering bug in five consecutive passes. Replacing the queue with one blocking save at a time,
settled by the server, ended them.

# Prevention

- **Count the passes.** Two review passes that each find new cases in the same component mean the
  design is the defect. Stop patching on the third.
- **Prefer a rule that drops over a rule that guesses.** The single rule rejects more tags as
  ambiguous. Every drop is counted in the report, and a missing tag costs less than a tag on the
  wrong word in gold.
- **Tell the builder to delete the old paths** and to report lines removed. A replacement that
  keeps a fallback keeps the bug class.
- **Ask the reviewer for its own generated probe**, not a reading of the builder's tests.
