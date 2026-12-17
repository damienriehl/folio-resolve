"""Require a deliberate review provenance version for changes to job production."""

import hashlib
from pathlib import Path

from folio_eval.harness_version import HARNESS_SOURCE_DIGESTS, HARNESS_VERSION

JOB_SOURCES = (
    "folio_eval/concept_card.py",
    "folio_eval/enrich_job_export.py",
    "folio_eval/lookup_labels.py",
    "folio_eval/panel_merge.py",
    "folio_eval/panel_tag.py",
    "folio_eval/span_ontology.py",
    "folio_eval/span_schema.py",
    "run_panel_tag.py",
)


def test_harness_version_matches_job_producer_sources():
    root = Path(__file__).resolve().parents[1] / "eval"
    digest = hashlib.sha256()
    for filename in JOB_SOURCES:
        # Text mode normalizes platform line endings while preserving Python literals.
        source = (root / filename).read_text(encoding="utf-8")
        digest.update(filename.encode("utf-8") + b"\0" + source.encode("utf-8") + b"\0")
    actual = digest.hexdigest()
    assert max(HARNESS_SOURCE_DIGESTS) == HARNESS_VERSION
    assert actual == HARNESS_SOURCE_DIGESTS[HARNESS_VERSION], (
        f"Job producer sources changed. Bump HARNESS_VERSION and append the digest {actual}."
    )
