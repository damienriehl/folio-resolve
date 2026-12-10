---
title: Validate evaluation split membership - Plan
type: fix
date: 2026-12-10
artifact_contract: ce-unified-plan/v1
product_contract_source: ce-plan-bootstrap
execution: code
---

# Validate evaluation split membership - Plan

## Goal Capsule

- Evaluation runs use the intended firm cohorts when they load a saved split.
- Enforce the membership rules against verified gold at load time (KTD1).
- The task and repository instructions govern this worker's commits. Stop if the fix is already on main or the wrapper requests a stop. Hand the local commits and verification evidence to the orchestrator for review and delivery.

## Product Contract

### Summary

Reject a saved split that assigns a row to the wrong firm cohort or omits a scored Firm 2 row.

### Problem Frame

A saved manifest can pass its digest, count, and leakage checks even when its directional results represent an incomplete or mixed cohort.

### Requirements

- R1. Accept only scored Firm 1 rows in tune and frozen. Preserve the existing group, flag, and surface checks, including the exclusion of Firm 1 surface duplicates from scoring.
- R2. The directional slice contains every scored Firm 2 row and only those rows.
- R3. Raise `SplitIntegrityError` with the offending slice or omission count and keep source surface strings out of the message.
- R4. Preserve the emitted manifest format and load valid producer-generated manifests.

## Planning Contract

### Key Technical Decisions

- KTD1. Check a row's firm in the loader's existing membership pass. Use that validated membership to count missing scored Firm 2 IDs from gold. Keep construction and serialization with the existing producer. Governs R1–R4.

## Implementation Units

### U1. Verify saved manifests against the gold cohort

- Covers R1–R4.
- Edit `tests/test_eval_splits.py` first, then `eval/folio_eval/splits.py`.
- Exercise `load_split_manifest` with rehashed swaps between Firm 2 and each Firm 1 slice, an equal-count Firm 1 substitution in the directional slice, and a dropped directional row with the count and digest regenerated. Extend the producer round-trip to check the full directional membership, including exclusion of a blank Firm 2 row.
- Confirm the malformed cases fail to raise on the base before updating `assert_split_invariants`. Follow the existing fixture and digest helpers.

## Verification Contract

- Use the main checkout's installed interpreter with this worktree's `src` and `eval` on `PYTHONPATH`. Run `python -m pytest tests/test_eval_splits.py` and the documented full `python -m pytest -ra --junitxml=test-results/core.xml` before the implementation commit. Run the full suite before any separate plan commit and compare failures against the unmodified code.
- Run the documented mypy and Ruff checks where available, and check the diff for whitespace errors.

## Definition of Done

The saved-manifest regressions pass, the producer round-trip preserves valid cohorts, and the worker report records local commits, test results, and any remaining orchestrator checks.
