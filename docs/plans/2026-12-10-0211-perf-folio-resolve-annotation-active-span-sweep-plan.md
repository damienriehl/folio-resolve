---
title: Sweep active annotation spans - Plan
type: perf
date: 2026-12-10
artifact_contract: ce-unified-plan/v1
product_contract_source: ce-plan-bootstrap
execution: code
---

# Sweep active annotation spans - Plan

## Goal Capsule

Generate display segments efficiently for large documents with sparse annotations. Use boundary events to track which spans cover each segment (KTD1). The worker owns tests, implementation and local commits. The orchestrator owns review and publication.

## Product Contract

### Summary

A display consumer should receive exactly the same segments, including uncovered text and the order of annotation IDs, with less work on sparse inputs.

### Problem Frame

`render_segments` in `src/folio_resolve/annotate/render.py` visits every annotation for every adjacent boundary pair. On the checked `main` tip (`209b69b`), disjoint spans produce more boundaries without increasing the number of annotations covering each segment.

### Requirements

- R1. Preserve segment offsets, text and annotation IDs, including gaps, clipped or out-of-bounds spans, duplicate concepts and confidence ties.
- R2. Visit only active annotations during segment ranking. Demonstrate sparse scaling with a deterministic work count.
- R3. Validate output against a small full-scan reference using synthetic data.

## Planning Contract

- KTD1. Index starts and ends by offset and update the active set before ranking each half-open segment. Preserve the existing individual boundary rules even when a span has zero or reversed width. Such spans can split text without covering it.
- KTD2. Key active spans by input position and visit them in ascending position order. This preserves the first winner on a same-concept tie and the first active appearance of an IRI when its stronger duplicate replaces it.

## Implementation Units

### U1. Pin output and sparse work

**Goal and requirements** Cover R1–R3 with test-first evidence in `tests/test_annotate.py`.

**Approach and scenarios** Compare full segments against a reference for nested, adjacent, clipped, out-of-range, zero-width and reversed spans, plus duplicate concepts and equal confidence. Cover ties where a later span starts earlier and where a stronger duplicate replaces an earlier annotation. In a large disjoint fixture, assert coverage and gap placement and count span reads with a linear bound.

**Verification** On the base, output comparisons pass and the sparse work bound fails.

### U2. Sweep active spans

**Goal and requirements** Meet R1 and R2 in `src/folio_resolve/annotate/render.py`.

**Approach and scenarios** Apply KTD1 and KTD2 with the existing deduplication and ranking rules. At a shared boundary, expire outgoing spans and include incoming spans for the segment on the right.

**Verification** The focused annotation suite passes, including the full-scan comparisons and sparse work bound.

## Verification Contract

Run the focused annotation tests and the documented core pytest, mypy and Ruff checks with the installed development environment. Compare any gate failures with the base. Record the measured span reads, test counts, exit statuses and any offline gate limits in the worker report.

## Definition of Done

The plan and implementation are in scoped local commits. The differential fixtures match the reference, the sparse fixture demonstrates linear span reads, and the report records the evidence and any remaining orchestrator gates.
