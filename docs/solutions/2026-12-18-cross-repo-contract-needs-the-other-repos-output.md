---
title: "A contract between two repos is only tested when one side consumes the other side's real output"
lane: evaluation
module: spanbench
date: 2026-12-18
problem_type: integration_issue
component: tooling
severity: high
symptoms:
  - "The review importer required a job marker in every verdict export, and the review app's export did not include one"
  - "Both repos' suites and both repos' independent reviews passed while every real export would have been refused"
root_cause: missing_validation
resolution_type: code_fix
tags: [cross-repo, contract, fixtures, review-export, folio-enrich, integration]
related:
  - 2026-09-30-frozen-evidence-blocks-library-edits.md
---

# Problem

folio-resolve exports review-set jobs that folio-enrich loads, and imports the verdict files
folio-enrich exports. A hardening round made the importer require a binding marker in every
verdict export. The review app did not write that marker. The importer's tests passed because they
used hand-built export files that included it. A second round then told the review app to accept
exactly four keys in the marker, one round before the harness added a fifth.

Neither repo's tests could see either mismatch, and neither could a review scoped to one repo.

# Solution

- **Write the contract down in one place.** `eval/README.md` has a "Review-set job contract"
  section: where the marker lives in the job file, what the review app must preserve and return,
  and what the importer requires.
- **Give the importer a fallback that needs nothing from the other side.** When an export omits
  the marker, `eval/folio_eval/verdict_check.py` takes it from the original job file and runs the
  same checks. A present marker that disagrees is refused.
- **Make the consumer tolerant where the producer will grow.** The review app validates the
  required keys and preserves any additional ones untouched.
- **Pin the other repo's commit and test against its real code.** The exporter records the
  folio-enrich commit it was written against, and
  `tests/test_eval_enrich_job_export.py` checks exported candidates against that commit's models.
- **Run the loop for real before a person depends on it.** Collect a job, load it in the review
  app with the feature switch on and a throwaway job store, decide on each layer, export, and read
  the file. The first such run found nothing broken, and it was the first evidence that the two
  halves fit.

# Prevention

- A fixture that stands in for another repo's output must be produced by that repo's code, with
  the producing commit recorded next to it. A hand-built fixture tests the author's belief.
- When one repo starts requiring a field, check that the other repo writes it before merging the
  requirement, or ship the requirement with a fallback.
- When one repo validates a structure the other repo owns, validate the keys it needs and keep
  the rest. "Exactly these keys" breaks on the producer's next change.
- In a cross-repo change, hand the written contract to both builders. Do not describe it twice
  from memory.
