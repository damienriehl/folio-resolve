---
title: "fix: Drop malformed judge candidate fields"
date: 2026-12-10
type: fix
artifact_contract: ce-unified-plan/v1
product_contract_source: ce-plan-bootstrap
execution: code
---

# Drop malformed judge candidate fields

## Goal Capsule

Callers receive valid judge decisions from mixed responses and an empty list when every row is unusable. The task brief governs behavior and local delivery. The orchestrator owns full-suite verification and publication.

## Product Contract

### Summary

Discard malformed judge rows and retain the existing score clamp and verdict defaults for usable rows.

### Problem Frame

On main at `246682ad8`, an object-valued identifier or list-valued verdict can raise during membership checks. A non-finite score can become a plausible score when it reaches the clamp.

### Requirements

- R1. Skip rows whose selected identifier is missing, malformed, or outside the original rankings. Continue to support both `iri_hash` and `iri`.
- R2. Skip rows with an explicitly non-string verdict. A missing verdict or unrecognized verdict string defaults to `confirmed`.
- R3. Skip scores that cannot be represented as finite numbers. Keep the original-score default and existing clamp and verdict rules.
- R4. Return surviving rows from a mixed response and an empty list when no rows survive.

## Planning Contract

### Key Technical Decisions

- KTD1. Validate identifier and verdict types before testing membership in the ranking dictionary or verdict set. (R1, R2)
- KTD2. Decode JSON integers in the float domain of the score so even oversized integer literals can be rejected per row. Check finiteness before applying the existing clamp and verdict enforcement. (R3, R4)

## Implementation Units

### U1. Harden judge response parsing

- **Goal** Keep malformed rows inside the parser's fall-through contract. Covers R1–R4.
- **Files** `src/folio_resolve/judge.py` and `tests/test_judge.py`. The tests exercise raw response parsing with synthetic input and a small ranking dictionary.
- **Approach** Apply KTD1 and KTD2 within `parse_judge_json`. Start with failing regression tests.
- **Test scenarios** A mixed response contains malformed identifiers, non-string verdicts, and non-finite or oversized scores alongside one usable candidate. It returns only that candidate with its finite score clamped. An all-invalid response returns an empty list. Existing tests cover missing and unknown verdicts, the score default, and the legacy identifier alias.
- **Verification** The new cases fail on the base parser and pass with the fix. Run the focused judge tests serially.

## Verification Contract

Use the installed main-checkout interpreter with this worktree's `src` on `PYTHONPATH`. Run `tests/test_judge.py` with `--noconftest` before each commit and record test counts and exit status. The orchestrator runs the full documented gates.

## Definition of Done

Commit the plan and verified fix locally. Leave the worker report untracked with the commit SHAs, test evidence, and remaining host gates.
