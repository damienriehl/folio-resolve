---
title: Make Same-IRI Cascades a No-Op - Plan
type: fix
date: 2026-12-10
artifact_contract: ce-unified-plan/v1
product_contract_source: ce-plan-bootstrap
execution: code
---

# Make Same-IRI Cascades a No-Op - Plan

## Goal Capsule

Keep a reviewer's dismissal and history intact when a cascade supplies the same concept IRI as its source and destination.

## Product Contract

### Summary

Return an empty changed-items list for a cascade from an IRI to itself.

### Problem Frame

On `origin/main` at `6b66b4e`, matching the current primary concept at index zero invokes `promote()`, which confirms a rejected annotation, clears its dismissal timestamp, and adds a promotion event. The cascade then adds a second lineage event.

### Requirements

- R1. Identical IRIs yield an empty list on the first call and on repeats, preserving annotation state, dismissal time, candidate order, and lineage.
- R2. A cascade to a different concept still confirms matching annotations, clears their dismissal timestamps, and records the promotion.

## Planning Contract

### Key Technical Decisions

- KTD1. Check IRI equality before iterating over annotations in `cascade_promote()`. This preserves the shared promotion behavior for direct calls and cascades to a different concept.

## Implementation Units

### U1. Guard cascades with identical IRIs

**Files** `tests/test_annotate.py` and `src/folio_resolve/annotate/lifecycle.py`.

**Execution note** Run the new regression against the original implementation before adding the guard.

**Test scenarios**

- Reject an annotation with a matching primary IRI and a secondary candidate. Compare the full annotation to a deep copy and check for an empty result after each of two calls with identical IRIs. Covers R1.
- Run the existing different-IRI cascade test that checks confirmation, dismissal, concept order, and lineage after bulk rejection. Covers R2.

## Verification Contract

Run the focused annotation suite serially with the installed Python environment and the worktree source. Keep full-suite verification in CI. Record commands, counts, exit statuses, and any base failures in the worker report.

## Definition of Done

The regression reproduces the defect before the change and passes with it. The plan, test, and implementation are committed locally, and the untracked worker report records the evidence.
