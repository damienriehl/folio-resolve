---
title: Recompute malformed lemma caches - Plan
type: fix
date: 2026-12-10
artifact_contract: ce-unified-plan/v1
product_contract_source: ce-plan-bootstrap
execution: code
---

# Recompute malformed lemma caches - Plan

## Goal Capsule

Recover lemma-based matches when a saved index contains malformed values. Deliver one local commit with a test-first regression. The orchestrator owns review and the full development gates.

## Product Contract

### Summary

Rebuild and save the lemma map when a decoded cache object contains a non-string value.

### Problem Frame

On `origin/main` at `e54db14`, `load_lemma_cache` turns JSON `null` into the string `"None"`. The resulting cache hit bypasses the rebuild and can hide the correct lemma match.

### Requirements

- R1. Any non-string value invalidates the entire decoded cache object and returns the existing miss result.
- R2. With a cache miss, `augment_labels` recovers the match and saves a valid map through its existing computation path.
- R3. Empty and nonempty string maps remain valid cache hits.

## Planning Contract

- KTD1. Validate values at the JSON cache reader. Its decoder supplies string object keys. `augment_labels` already distinguishes `None` from an empty dictionary and owns recomputation and saving.

## Implementation Units

### U1. Validate cached lemma values and cover recovery

- **Requirements.** R1–R3.
- **Files.** `tests/test_lemma.py` and `src/folio_resolve/lemma.py`.
- **Execution note.** Add the temporary-cache regressions and observe their results before editing the reader.
- **Approach.** Reuse `fake_lemmatize`, the existing cache version, and the existing ruler fixture pattern.
- **Test scenarios.** Exercise an object containing valid entries and a non-string value. Verify a cache miss, a correct ruler match after augmentation with the injected lemmatizer, and the repaired map on disk. Save an empty map with the existing writer and verify that augmentation skips the lemmatizer.

## Verification Contract

Run `tests/test_lemma.py`, `tests/test_determinism.py`, and `tests/uat/test_uat_ontology_maintainer.py` serially with the supplied offline helper and the read-only interpreter. Check any unexpected failure on the starting revision. The orchestrator runs the full development gates from the README.

## Definition of Done

The focused tests verify repair and empty-cache behavior. The plan, code, and tests are committed locally. The untracked worker report records commands, results, and remaining gates.
