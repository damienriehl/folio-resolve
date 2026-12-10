---
title: Treat equal FOLIO Resolve calibration scores alike - Plan
type: fix
date: 2026-12-10
artifact_contract: ce-unified-plan/v1
product_contract_source: ce-plan-bootstrap
execution: code
---

# Treat equal FOLIO Resolve calibration scores alike - Plan

## Goal Capsule

The same labeled samples yield the same calibrated probabilities and weak-band bounds in any order. Fit one weighted group per distinct score (KTD1). The worker delivers local commits and focused test evidence. The orchestrator owns review and full-suite verification. The wrapper's scope governs execution.

## Product Contract

### Summary

Calibrate tied raw scores using all their verdicts and preserve each observation's weight when neighboring scores are pooled.

### Problem Frame

On `origin/main` at `16b51d1`, the fit seeds a pool per observation. Sorting preserves arrival order at tied scores, so the last step at a score can depend on which verdict arrived last. The existing order-independence test uses distinct scores.

### Requirements

- R1. Permuting mixed verdicts at an identical score produces the same probabilities and weak-band bounds.
- R2. A merged pool's probability is the mean across all its observations, including partial credit for weak verdicts.
- R3. Preserve the existing right-edge step representation, probability lookup, and band thresholds.

## Planning Contract

KTD1. Group adjacent equal scores in the sorted input to pool-adjacent-violators. Seed each pool with the target sum, observation count, and score. The existing merge adds the sums and counts and retains the right edge.

## Implementation Units

### U1. Fit weighted score groups and verify permutation invariance

- **Requirements.** R1–R3.
- **Files.** `tests/test_calibration.py` and `src/folio_resolve/calibration.py`, plus tie-handling comments in `eval/folio_eval/clusters.py` and `tests/test_eval_clusters.py`.
- **Execution note.** Write the permutation regressions first and observe their failures before editing the fit.
- **Approach.** Apply KTD1 within the existing fit. Preserve the eval sample order and update its explanation to reflect that the fitter handles ties directly.
- **Test scenarios.** Check a tied correct/wrong pair in both orders. Check permutations of an unequal-size neighboring block where the observation-weighted result reaches the default weak threshold. Assert probabilities and band bounds for both scenarios.
- **Verification.** The new cases reproduce the fault on the starting revision and pass alongside the rest of the calibration module after the fix.

## Verification Contract

With `PYTHONPATH="$PWD/src"`, use the installed read-only venv interpreter to run `python -m pytest -q tests/test_calibration.py` and `python -m pytest -q tests/test_eval_clusters.py -k 'calibration or tied_score'` serially before each commit. Record counts and exit codes, and attribute any failure against the starting revision. The orchestrator runs the full development gates in the README.

## Definition of Done

Both permutation cases and the existing calibration tests pass. The plan, tests, and fix are committed locally and the untracked worker report records the evidence and remaining gates.
