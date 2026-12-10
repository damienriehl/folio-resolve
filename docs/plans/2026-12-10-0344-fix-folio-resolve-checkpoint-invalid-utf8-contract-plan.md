---
title: Report invalid UTF-8 as checkpoint corruption - Plan
type: fix
date: 2026-12-10
---

# Report invalid UTF-8 as checkpoint corruption - Plan

## Goal Capsule

Operators resuming synthetic scoring or attribution receive the usual checkpoint corruption error when persisted bytes cannot be decoded. The worker delivers one local change for orchestrator review, following the task scope and repository eval guidance. If the fix is already on `origin/main`, stop and report the evidence.

## Product Contract

### Summary

Both stores read manifests and items as UTF-8. Their JSON error handling lets `UnicodeDecodeError` escape from all four read paths on `origin/main` at `6525571`.

### Requirements

- R1. Report invalid UTF-8 through the same `CheckpointError` message and exception chaining used for malformed JSON at each read path.
- R2. A missing item remains pending, and a valid manifest and item can be replayed from a reopened store.
- R3. Preserve strict UTF-8 encoding, digest rules, and the checkpoint schema.

## Planning Contract

KTD1. Extend the existing exception handlers at the read sites. In the scoring item reader, retain the distinction between I/O errors and malformed content.

## Implementation Units

### U1. Preserve the checkpoint read contract

- Start in `tests/test_eval_synthetic_checkpoint.py` with temporary stores. Exercise the manifest and item readers in both stores using one invalid byte per case. Assert the existing malformed-JSON error at each site and check missing-item and valid-replay behavior.
- Confirm the four corruption tests fail with `UnicodeDecodeError`, then apply KTD1 in `eval/folio_eval/synthetic_checkpoint.py`.

## Verification Contract

Run the focused corruption selection, the checkpoint test module, and the documented offline development gates with the installed interpreter. Compare any failures against the requested base and record command results before committing.

## Definition of Done

All four decoding regressions pass, both stores replay and recognize pending work, and the worker records local commits and verification evidence for the orchestrator.
