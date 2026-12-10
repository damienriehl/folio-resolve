---
title: Handle Concurrent Feedback Removal - Plan
type: fix
date: 2026-12-10
artifact_contract: ce-unified-plan/v1
product_contract_source: ce-plan-bootstrap
execution: code
---

# Handle Concurrent Feedback Removal - Plan

## Goal Capsule

Callers can delete feedback concurrently with reads, annotation lookup, and insights calculations while retaining visibility into corrupt data and unexpected filesystem errors. The worker delivers local commits for orchestrator review.

## Product Contract

### Summary

Treat an entry removed by another caller as absent and continue enumerating the remaining entries.

### Problem Frame

At `c57cc84`, `load` and `delete` check for existence before operating on the file. `list_all` assumes every glob result still exists when read. A removal in any of these gaps can raise `FileNotFoundError` to the caller, including through `find_by_annotation` and `get_insights`.

### Requirements

- R1. `load` returns `None` if its read encounters a missing record. `delete` returns `True` when its unlink succeeds and `False` when the record is already gone.
- R2. `list_all` skips entries that disappear before reading and returns the remaining entries in filename order. Annotation lookup and insights use those remaining records.
- R3. Preserve identifier validation, JSON validation errors, and other filesystem errors.

## Planning Contract

- KTD1. Attempt the read or unlink directly. Handle `FileNotFoundError` at the filesystem operation so a stale existence check cannot affect the result (R1, R3).
- KTD2. Share the path-based read between `load` and `list_all`, with model validation outside the exception handler. Continue to read sorted glob paths so filename ordering and enumeration semantics carry through to the consumers (R2, R3).

## Implementation Units

### U1. Handle removal at the filesystem operation

**Goal** Give all store callers the missing-record behavior in R1–R3.

**Files** `tests/test_feedback_store.py` and `src/folio_resolve/annotate/feedback_store.py`.

**Approach** Implement KTD1 and KTD2 with the existing store and model APIs.

**Execution note** Inject removal at the read and unlink boundaries with pytest monkeypatching and real temporary files. Verify that the new race tests fail against the base before changing the store.

**Test scenarios**

- Remove a saved entry immediately before the read and verify that `load` returns `None`.
- Let a competing delete remove a saved entry immediately before the original unlink and verify both return values.
- Remove a listed entry before reading and verify the surviving entries stay in filename order.
- Remove an entry during annotation lookup and verify a surviving match is returned.
- Remove a downvote during insights enumeration and verify the totals, concept counts, and recent feedback reflect the survivor.
- Verify that malformed JSON raises during individual reads and enumeration and that unrelated I/O errors raise during reads and deletes.

**Verification** The focused feedback suite passes, including existing ID and ordering tests. The injected races require no threads or timing assumptions.

## Verification Contract

Run the feedback acceptance suite, the README's default pytest suite, strict mypy, and Ruff offline using the main checkout's installed environment. Run the documented wheel smoke check if its build prerequisites are available. Compare failures with the baseline at `c57cc84` and record unresolved host checks.

## Definition of Done

The plan and tested fix are committed locally by explicit path. The untracked worker report records the commits, test results, baseline comparison, and remaining orchestrator actions.
