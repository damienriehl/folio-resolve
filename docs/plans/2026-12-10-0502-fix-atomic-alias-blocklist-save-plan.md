---
title: Preserve Alias Vetoes on Save Failure - Plan
type: fix
date: 2026-12-10
artifact_contract: ce-unified-plan/v1
product_contract_source: ce-plan-bootstrap
execution: code
---

# Preserve Alias Vetoes on Save Failure - Plan

## Goal Capsule

Callers can still load their previously saved alias vetoes after a failed save. Publish the completed blocklist by atomic sibling replacement (KTD1). Deliver a local commit for orchestrator review.

## Product Contract

### Summary

Keep the last readable blocklist in place until its replacement is ready.

### Problem Frame

On `origin/main` at `8b32d4b`, `AliasBlocklist.save()` writes directly to the destination. An interrupted write can leave truncated JSON and make the saved vetoes unreadable. The existing persistence tests cover successful saves.

### Requirements

- R1. A successful save publishes complete UTF-8 JSON with the existing v1 schema and supports both string and `Path` destinations.
- R2. A serialization, write, or replace error propagates to the caller and preserves the previous file. The save removes any temporary file it created.

## Planning Contract

- KTD1. Serialize before creating a temporary file. Write to a unique sibling, close it, and atomically replace the destination. Putting both files in the same directory keeps the replace on one filesystem (R1, R2).
- KTD2. Give each save ownership of its temporary path and clean it up on exit. The caller can retry without encountering stale files from the previous save (R2).

## Implementation Units

### U1. Protect the saved file during publication

**Goal** Implement R1 and R2 through the existing `AliasBlocklist.save()` API.

**Files** `tests/test_blocklist.py` and `src/folio_resolve/blocklist.py`.

**Approach** Follow the sibling-file publication pattern in `src/folio_resolve/annotate/feedback_store.py`. Use the current payload construction and let the filesystem errors propagate.

**Execution note** Add the publication failure test first and confirm it fails against the old save path.

**Test scenarios**

- Save a readable blocklist with global and domain-specific vetoes. Add another veto, inject an error at replacement, and verify the staged file holds the new veto. Verify the earlier file is byte-for-byte intact, its original vetoes still load, and the temporary file is gone.
- Retain the existing v1 JSON and round-trip checks for ordinary saves.

**Verification** The focused blocklist suite passes with the new regression and the existing tests.

## Verification Contract

Run `tests/test_blocklist.py` serially with the main checkout's read-only Python environment and this worktree's source on `PYTHONPATH`. The orchestrator owns the full README checks.

## Definition of Done

The plan, regression, and fix are committed by explicit path. The worktree report records the regression against the old code, the passing focused run, and the remaining host checks.
