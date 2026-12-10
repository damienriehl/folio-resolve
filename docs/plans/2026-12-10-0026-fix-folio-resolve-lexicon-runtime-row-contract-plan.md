---
title: Validate OpenGloss Runtime Rows - Plan
type: fix
date: 2026-12-10
artifact_contract: ce-unified-plan/v1
product_contract_source: ce-plan-bootstrap
execution: code
---

# Validate OpenGloss Runtime Rows - Plan

## Goal Capsule

A successful offline OpenGloss verification means the artifact's sense rows can be loaded into the runtime lexicon. The shared reader supplies that guarantee (KTD1). This task ends with local commits and verification evidence for the orchestrator.

## Product Contract

### Problem Frame

On main at `b041cac6d`, `verify_lexicon` checks the digest and count, then returns. `load_lexicon` alone decodes JSON and constructs senses, so a malformed row can pass verification with a recomputed manifest.

### Requirements

- R1. Both entry points enforce the documented eight-field sense shape and report the one-based physical row for an invalid record. IDs and headwords must be readable and nonblank, headwords must produce a lookup key, and indices must be JSON integers. Domain may be null.
- R2. Preserve the uncompressed-byte digest, row count, lookup normalization, and sense order. The builder and artifact format are outside this change.

## Planning Contract

- KTD1. Decode one UTF-8 JSONL row at a time in a shared reader. Hash and count raw lines while streaming, and retain the first row error until the digest and count have been checked. The verifier consumes validated records without indexing them. The loader groups the same records by their normalized keys.

## Implementation Units

### U1. Share validation between verification and loading

**Requirements** R1 and R2.

**Files** `tests/spans/test_lexicon_runtime_rows.py` and `src/folio_resolve/spans/lexicon.py`.

**Approach** Follow the existing `Sense` field definitions and use `tokenize.normalize` and the loader's current sort key.

**Execution note** Write the synthetic tests first and confirm the malformed rows are accepted or misreported on the base.

**Test scenarios**

- Both APIs report row 2 with a matching digest and count when the second row has invalid JSON, invalid text, an invalid field shape, or a non-integer index.
- A null domain survives loading. Case and hyphen variants share a key and retain the current index, part-of-speech, and ID order.
- A bad digest takes precedence over an invalid row, followed by a count mismatch when the digest matches.

## Verification Contract

Use the installed Python environment offline. Run the two lexicon test files with the three PyArrow builder cases deselected, then run the README's default pytest, mypy, and Ruff gates. Compare suite failures with the base.

## Definition of Done

The focused tests pass, the full-suite results are compared with the base, and the local commits and remaining host checks are recorded in the worker report.
