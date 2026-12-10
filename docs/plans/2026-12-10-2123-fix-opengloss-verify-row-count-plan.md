---
title: Validate OpenGloss Manifest Row Counts - Plan
type: fix
date: 2026-12-10
artifact_contract: ce-unified-plan/v1
product_contract_source: ce-plan-bootstrap
execution: code
---

# Validate OpenGloss Manifest Row Counts - Plan

## Goal Capsule

Make the offline OpenGloss verification gate reject artifacts whose manifest count differs from the number of JSONL rows. The verification API, loader, and verification CLI should agree on the row count.

## Product Contract

`verify_lexicon` checks the digest on `origin/main` at `562ecdb`. Only `load_lexicon` checks the count, and it does so after building the index.

### Requirements

- R1. Both APIs reject a count mismatch and identify the expected and actual row counts. The verification CLI exits nonzero for that mismatch.
- R2. Verify the SHA-256 digest of the uncompressed content before processing rows. Equivalent gzip encodings still verify.
- R3. Verification works offline without constructing the lexicon index.

## Planning Contract

- KTD1. Check the count once in the shared read path after digest validation. Use the loader's current byte-line splitting semantics and pass the resulting rows to the loader for JSON decoding and indexing.

## Implementation Units

### U1. Share the OpenGloss row-count check

**Files** `tests/spans/test_lexicon.py` and `src/folio_resolve/spans/lexicon.py`.

**Execution note** Add the fixture-based regression tests first and confirm the verifier and CLI fail those tests on the base implementation.

**Test scenarios**

- The committed gzip artifact and manifest yield the same row count through both APIs.
- Changing only the fixture manifest count makes both APIs raise a row-count error and the CLI subprocess exit nonzero with that diagnostic.
- Recompressed fixture content verifies. Content with both a bad digest and a different row count reports the digest error first.

## Verification Contract

Run the fixture and runtime selection in `tests/spans/test_lexicon.py` with `-k 'fixture_content_hash or fixture_contains or no_pyarrow_runtime or row_count'`. Run the default pytest suite, strict mypy, and Ruff from the README with the existing environment. Record checks that need unavailable dependencies or data.

## Definition of Done

The focused offline tests pass, including the CLI subprocess. The plan and single behavior change are committed locally, and the worker report records verification results and remaining host checks.
