---
title: Bound the span walk to eligible regions
type: perf
date: 2026-12-10
artifact_contract: ce-unified-plan/v1
product_contract_source: ce-plan-bootstrap
execution: code
---

# Bound the span walk to eligible regions

## Goal Capsule

Reduce candidate work in `NGramIndex.lookup` when callers supply narrow text regions. Keep the change in one local branch for orchestrator review.

## Product Contract

### Problem Frame

At `origin/main` commit `e12a4fd`, lookup repeats the same region search for each candidate length and keeps extending candidates after they exceed the region end.

### Requirements

- R1. Resolve the furthest eligible region end once per starting token. Skip uncovered starts and stop extending as soon as a token crosses the bound.
- R2. Return immediately for an empty region iterable. Preserve unrestricted lookup for `None` and require each restricted match to fit in one original region.
- R3. Preserve match output under the existing brute-force region matrix. Prove the narrow-window work bound with a deterministic count and several long indexed phrases.

## Planning Contract

- KTD1. Reuse the sorted starts and prefix maximum ends already in `src/folio_resolve/spans/index.py`. A single search by source start selects the greatest end among regions starting by that offset. Token ends are nondecreasing, including tokens sharing one source character.
- KTD2. Check the bound before building a longer key or evaluating content. Keep the whole-source-character checks from `docs/solutions/2026-11-08-nfkc-offset-mapped-span-matching.md` for candidates that reach the boundary exactly.

## Implementation Units

### U1. Establish regression evidence

**Files** `tests/spans/test_index.py`

**Execution note** Write and run tests first. Count indexed token reads for a two-token window in a longer input with several indexed prefixes. Assert the exact in-window hits and bound reads by input tokens plus a fixed allowance for the narrow window. Verify that empty lists and iterators bypass tokenization and that a complete Unicode expansion can end exactly at the region boundary.

### U2. Bound the candidate loop

**Files** `src/folio_resolve/spans/index.py`

Apply KTD1 and KTD2 after materializing the region iterable once. Run the brute-force matrix for unrestricted, empty, overlapping, nested, adjacent, unsorted, duplicate and one-shot regions alongside the operation-count test.

## Verification Contract

Run the assigned index and affected span tests serially with the installed environment and offline helper. Compare unexpected failures with the base. Record test counts, exit statuses and remaining host gates in the worker report.

## Definition of Done

The operation-count and empty-region tests fail before implementation and pass afterward. The region matrix and affected tests pass. The worktree contains scoped local commits and the worker report.
