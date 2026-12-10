---
title: Clear Dismissal Metadata on Promotion - Plan
type: fix
date: 2026-12-10
artifact_contract: ce-unified-plan/v1
product_contract_source: ce-plan-bootstrap
execution: code
---

# Clear Dismissal Metadata on Promotion - Plan

## Goal Capsule

A reviewer who promotes a concept sees an annotation with a consistent confirmed status and can still inspect its review history. Use the shared transition in KTD1. Deliver local commits and verification evidence to the orchestrator. Stop if the fix already exists on `origin/main` or if the worker receives a stop request.

## Product Contract

### Summary

Clear the dismissal timestamp when an annotation is confirmed by direct or cascade promotion.

### Problem Frame

On `origin/main` at `3d6a456`, promotion changes `state` to `confirmed` but leaves the timestamp set by rejection. Consumers of the serialized annotation can receive both signals at once.

### Requirements

- R1. Direct promotion and cascade promotion clear the dismissal timestamp on each annotation they confirm.
- R2. Promotion preserves feedback and earlier lineage entries, then appends the existing promotion events.
- R3. Invalid concept indexes raise before any annotation field changes.
- R4. Explicit restore continues to clear both dismissal metadata and feedback while retaining the lineage history.
- R5. Verify the serialized annotation and the renderer with synthetic data.

## Planning Contract

### Key Technical Decisions

- KTD1. Apply R1 inside `promote` after index validation. Cascade already delegates to it, so both paths use the same update.

### High-Level Technical Design

| Operation | State after success | Dismissal timestamp | Feedback |
| --- | --- | --- | --- |
| Reject | Rejected | Set | Kept |
| Promote directly or in a cascade | Confirmed | Cleared | Kept |
| Restore | Confirmed | Cleared | Cleared |

## Implementation Units

### U1. Verify and correct the promotion transition

**Goal** Restore a consistent confirmed state. Covers R1–R5.

**Files** `tests/test_annotate.py` owns lifecycle and JSON checks. `src/folio_resolve/annotate/lifecycle.py` owns the transition. Use `tests/uat/test_uat_annotation_app.py` and `src/folio_resolve/annotate/render.py` to verify the consumer path.

**Execution note** Run the lifecycle regressions against the original transition before applying KTD1.

**Test scenarios**

- Reject an annotation with feedback, then promote a backup or select the current primary. Check the confirmed state, cleared timestamp, candidate order, feedback, lineage, and JSON round trip.
- Bulk reject annotations with the same primary IRI, including one without the replacement. Cascade the replacement and verify that each promoted annotation is confirmed with no dismissal timestamp and retains its review history. Compare the unmatched annotation to its pre-cascade snapshot.
- Request negative and oversized indexes on a rejected annotation and compare all fields to a snapshot after the error.
- Reject and explicitly restore an annotation with feedback. Verify both fields are cleared and the rejection event survives.
- Render the same span with a competing annotation whose primary IRI matches the promoted concept. Check that the renderer identifies the expected annotation and that the corresponding serialized status is confirmed.

**Verification** The direct and cascade promotion regressions each fail on their dismissal timestamp assertions on the original transition and pass after the fix. Existing lifecycle and synthetic annotation UAT pass.

## Verification Contract

Run `scout_pytest "$SCOUT_REPOS/folio-resolve/.venv/bin/python" tests/test_annotate.py`. If the scout wrapper is unavailable, use the installed interpreter with this worktree's `src` on `PYTHONPATH`.

Run the README's default pytest suite before each commit and compare failures to the branch base. Run the documented static checks and synthetic UAT with the existing environment. Record offline limits and test results in the worker report.

## Definition of Done

The plan, implementation, and regression tests are in explicitly scoped local commits. The untracked worker report records exact commands, outcomes, and any orchestrator-owned gates.
