---
title: Restore shared heading modifiers at word boundaries
type: fix
date: 2026-12-10
artifact_contract: ce-unified-plan/v1
product_contract_source: ce-plan-bootstrap
execution: code
---

# Restore shared heading modifiers at word boundaries

## Goal Capsule

Give the resolver the intended candidates from compound headings even when a conjunct contains a modifier-like stem or the conjunction is capitalized. The worker delivers local commits and verification evidence for one change. The orchestrator owns review and publication. The task and wrapper govern scope and safe stops.

## Product Contract

### Summary

Split supported word conjunctions across letter cases and restore shared modifiers when the matching word is absent at the relevant edge.

### Problem Frame

The decomposition code on `origin/main` at `58fa0b7` splits only lowercase conjunctions and treats substrings such as the end of “Contract” as if they were complete modifiers. The affected source blob also matches the scouted base `3d6a456b7`.

### Requirements

- R1. Match the supported word conjunctions case-insensitively. Preserve existing separator punctuation and spacing rules.
- R2. Count a shared modifier as present only when the complete modifier word occurs at the relevant edge. Preserve authored casing in existing and restored modifiers.
- R3. Keep the trimmed original heading first, keep candidate order and deduplication, and preserve the existing preference for a shared head when both readings are possible. A single heading yields only itself after trimming.

## Planning Contract

### Key Technical Decisions

- KTD1. Keep the current separator alternatives and their ordering, and apply case-insensitive matching during splitting. Covers R1.
- KTD2. Check the boundary at the inner edge of the existing head or tail match. Keep recognition of the source modifier on the first or last whitespace-delimited token. This preserves how punctuation affects source recognition and keeps standalone modifier words touching punctuation recognizable in another conjunct. Covers R2 and R3.

## Implementation Units

### U1. Correct compound heading candidates

**Goal** Satisfy R1–R3 through the existing decomposition function.

**Files** `src/folio_resolve/decompose.py` and `tests/test_decompose.py`. The test seam observes full candidate lists returned to the resolver.

**Approach** Apply KTD1 and KTD2 in the current splitter and expansion loop.

**Execution note** Add parameterized tests first and show that the regression cases fail against the original code before changing the implementation.

**Test scenarios**

- Split uppercase and mixed-case forms of `and`, `or` and `and/or`, including comma forms, while retaining the original as the first candidate.
- Restore a shared head before a longer word such as “Drafting” and a shared tail after a longer word such as “Contract”. Preserve the source spelling of each modifier.
- Preserve already-expanded conjuncts with differently cased copies of the modifier and a modifier adjacent to a hyphen.
- Pass through ordinary single headings with internal conjunction letters or bare punctuation.

**Verification** All decomposition regressions pass while the existing candidate-order, punctuation and head-precedence tests continue to pass.

## Verification Contract

Run the supplied decomposition acceptance check and the README's default pytest suite before each commit using the existing virtual environment. Compare any failures to the branch base. Record the documented static checks and any offline limits.

## Definition of Done

The plan, implementation, and regression tests are locally committed by explicit path. The untracked worker report captures test counts, baseline differences, and remaining orchestrator gates. Temporary worktree artifacts are removed.
