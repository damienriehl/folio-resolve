---
title: OpenGloss Crosswalk Confidence Validation - Plan
type: fix
date: 2026-12-10
artifact_contract: ce-unified-plan/v1
product_contract_source: ce-plan-bootstrap
execution: code
---

# OpenGloss Crosswalk Confidence Validation - Plan

## Goal Capsule

Crosswalk consumers can rely on every supplied link confidence being in the publisher's range. A malformed TSV points maintainers to the physical line they need to correct.

Validate at the reader boundary (KTD1). Deliver a local commit for orchestrator review. Stop if upstream already enforces this contract.

## Product Contract

### Summary

Validate confidence while loading the OpenGloss SSSOM TSV.

### Problem Frame

The reader currently converts confidence using an unchecked float conversion. Nonfinite and out-of-range numbers can reach mapping links, and conversion errors lack the TSV line number.

### Requirements

- R1. Keep an empty confidence cell or an omitted confidence field as `None`.
- R2. Accept supplied confidence only when it parses as a finite float in `(0, 1]`.
- R3. Raise `ValueError` for invalid confidence and report its physical, one-based TSV line number.

## Planning Contract

### Key Technical Decisions

- KTD1. Validate before creating a `MappingLink` in `src/folio_resolve/spans/crosswalk.py`. Use the publisher's ordered interval check, which also rejects NaN and both infinities. Use the reader's existing physical line number for both conversion and range errors.

## Implementation Units

### U1. Validate optional confidence in the TSV reader

Add regression cases in `tests/spans/test_crosswalk.py` using the checked-in fixture. Confirm the invalid cases fail before updating the reader (R1–R3, KTD1).

- An empty cell, an omitted column, and an omitted trailing cell each yield `None`.
- Confidence `1` and a positive value close to zero produce their expected floats.
- NaN, positive and negative infinity, zero, a negative number, a number above one, and nonnumeric text raise a confidence error identifying the physical line after a skipped line.

## Verification Contract

Run the focused crosswalk tests and the README's core verification gates using the installed environment offline. Reproduce any gate failures on the assigned base.

## Definition of Done

The reader meets R1–R3, the focused tests pass, and the worker report records the core verification results and commit for the orchestrator.
