---
title: Preserve source offsets in Unicode entity matches - Plan
type: fix
date: 2026-12-10
artifact_contract: ce-unified-plan/v1
product_contract_source: ce-plan-bootstrap
execution: code
---

# Preserve source offsets in Unicode entity matches - Plan

## Goal Capsule

Entity matches should point to the original text so callers can recover the matched surface by slicing. Follow the worker scope through one local fix commit. Stop if `origin/main` already contains the fix. The orchestrator owns review and delivery.

## Product Contract

### Summary

Return original-text offsets for Aho-Corasick matches when lowercasing expands a character.

### Problem Frame

On `origin/main` at `3ffde4b`, `AhoCorasickMatcher.search` uses positions from `text.lower()` and the original pattern length. In `İ court`, the hit for `court` is reported as `(3, 8)` instead of `(2, 7)`.

### Requirements

- R1. A hit returns the original text's inclusive start and exclusive end, including when the pattern itself expands on lowercase.
- R2. Apply word boundaries and exact-case filtering at the mapped source offsets. Preserve the existing overlap policy.
- R3. Keep the direct-index path when lowercasing preserves the text's length.

## Planning Contract

- KTD1. Record each pattern's lowercase width at insertion and keep searching the full lowercased string. Whole-string lowercasing preserves Python's contextual casing behavior.
- KTD2. When the text length grows, map lowercase boundaries to original character boundaries. A boundary inside one source character's expansion cannot delimit a source span. See `docs/solutions/2026-11-08-nfkc-offset-mapped-span-matching.md` for the related whole-character invariant in the span matcher.

## Implementation Units

### U1. Translate matcher spans back to source text

- **Goal.** Make match spans reliable for source slicing.
- **Requirements.** R1–R3.
- **Files.** `tests/test_matching_and_ruler.py` and `src/folio_resolve/matching/aho_corasick.py`.
- **Execution note.** Write and run the regressions against the starting matcher before editing it.
- **Approach.** Carry the lowercase width through the existing trie outputs and failure links. Map each candidate before validating or handing it to the overlap resolver.
- **Test scenarios.** Find `court` at `(2, 7)` in `İ court` and reject it inside `İcourt`. Find `İstanbul` in both its original and decomposed lowercase spellings. In exact-case mode, slice the original `Court` after an expansion and discard a differently cased occurrence.
- **Verification.** The new regressions pass alongside the existing rebuild, overlap, and ruler tests.

## Verification Contract

Run the focused matcher and entity ruler tests serially with the shared read-only interpreter and this checkout on the Python path. Compare unexpected failures with the starting revision. The orchestrator runs the full README gates on the delivery commit.

## Definition of Done

The plan, implementation, and regressions are committed locally. The untracked worker report records the test evidence and remaining host checks.
