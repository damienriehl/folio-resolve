---
title: FOLIO Resolve Crosswalk Required Cell Diagnostics - Plan
type: fix
date: 2026-12-10
artifact_contract: ce-unified-plan/v1
product_contract_source: ce-plan-bootstrap
execution: code
---

# FOLIO Resolve Crosswalk Required Cell Diagnostics - Plan

## Goal Capsule

A crosswalk maintainer can find the physical TSV line and column to correct when table input is malformed. Use the checks in KTD1 and KTD2. The worker delivers local commits and verification evidence for orchestrator review.

## Product Contract

### Summary

Diagnose duplicate named table columns and missing or empty required cells when loading an SSSOM crosswalk.

### Problem Frame

`load_crosswalk` checks that required column names exist. A duplicate name lets the last cell overwrite earlier cells, and a short row can send `None` to CURIE expansion. An empty required cell can produce a misleading error or an invalid mapping.

### Requirements

- R1. Raise `ValueError` for a duplicate named column and identify that name and the one-based physical table header line.
- R2. Raise `ValueError` for an absent, empty, or whitespace-only required cell and identify the column and one-based physical row line before interpreting any identifiers in that row.
- R3. Continue to accept extra named columns, literal quotes, and optional confidence values under the existing confidence rules.

## Planning Contract

### Key Technical Decisions

- KTD1. Inspect the field names from the existing tab-delimited `DictReader` before consuming rows. Exact, nonempty names define duplicates. Use the existing physical line index for the table header.
- KTD2. After the table header, retain lines that contain tab delimiters so all-empty records reach the row loop. Check the four fields in `_REQUIRED` there. Use stripping only to detect whitespace-only cells and pass the original valid text to the existing parser.

## Implementation Units

### U1. Validate the table header and required cells

- **Goal** Add actionable reader errors for R1–R2 and exercise compatibility under R3.
- **Files** `src/folio_resolve/spans/crosswalk.py` and `tests/spans/test_crosswalk.py`.
- **Approach** Follow KTD1 and KTD2 and match the reader's existing `SSSOM row <line>` diagnostic style.
- **Execution note** Derive inputs from `tests/spans/fixtures/folio-opengloss-mini.sssom.tsv` and observe the new regression cases fail before changing the reader.
- **Test scenarios**
  - Duplicate a required column and an extra named column in separate cases. Each error identifies the column on the table header's physical line.
  - Truncate a row before its predicate cell. The error identifies the missing `predicate_id`.
  - Set a required cell to empty or whitespace only. The error identifies the cell and accounts for skipped physical lines.
  - Replace a mapping with a delimiter-only record. The error identifies the empty `subject_id` and the physical row line.
  - Re-run the existing cases for extra columns, literal quotes, and omitted, blank, valid, and invalid confidence.

## Verification Contract

Run the focused crosswalk suite and the README development gates with the existing environment. Compare failures against the assigned base and record any offline limits.

## Definition of Done

R1–R3 are covered by passing focused tests. The local commits contain the plan, reader change, and regression cases. The worker report records the baseline comparison and the gate results.
