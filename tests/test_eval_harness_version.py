"""Require a deliberate review provenance version for changes to job production."""

import ast
import hashlib
import subprocess
from pathlib import Path

from folio_eval.harness_version import HARNESS_SOURCE_DIGESTS, HARNESS_VERSION

ROOT = Path(__file__).resolve().parents[1]
VERSION_MODULE = "eval/folio_eval/harness_version.py"
JOB_SOURCES = (
    "folio_eval/concept_card.py",
    "folio_eval/enrich_job_export.py",
    "folio_eval/leakcheck.py",
    "folio_eval/lookup_labels.py",
    "folio_eval/panel_merge.py",
    "folio_eval/panel_tag.py",
    "folio_eval/resolve_labels.py",
    "folio_eval/span_ontology.py",
    "folio_eval/span_schema.py",
    "folio_eval/synthetic_checkpoint.py",
    "folio_eval/verifier_collect.py",
    "run_folio_lookup.py",
    "run_panel_tag.py",
    "spanbench/h0/prompt_template_v2.md",
)


def test_harness_version_matches_job_producer_sources():
    digest = hashlib.sha256()
    for filename in JOB_SOURCES:
        # Text mode normalizes platform line endings.
        source = (ROOT / "eval" / filename).read_text(encoding="utf-8")
        digest.update(filename.encode("utf-8") + b"\0" + source.encode("utf-8") + b"\0")
    actual = digest.hexdigest()
    assert max(HARNESS_SOURCE_DIGESTS) == HARNESS_VERSION
    assert actual == HARNESS_SOURCE_DIGESTS[HARNESS_VERSION], (
        f"Job producer sources changed. Bump HARNESS_VERSION and append the digest {actual}."
    )


def _git(*args: str) -> str:
    return subprocess.check_output(["git", *args], cwd=ROOT, encoding="utf-8")


def test_harness_digest_history_is_append_only():
    # Check the committed base and earlier changes on the branch. Checking only
    # HEAD would let a same-version replacement pass as soon as it was committed.
    revisions = _git("log", "--first-parent", "--format=%H", "--", VERSION_MODULE).splitlines()
    assert revisions, f"No committed history found for {VERSION_MODULE}"
    for revision in revisions:
        module = ast.parse(_git("show", f"{revision}:{VERSION_MODULE}"))
        prior = next(
            ast.literal_eval(node.value)
            for node in module.body
            if isinstance(node, ast.Assign)
            and any(isinstance(target, ast.Name) and target.id == "HARNESS_SOURCE_DIGESTS" for target in node.targets)
        )
        prefix = {version: digest for version, digest in HARNESS_SOURCE_DIGESTS.items() if version <= max(prior)}
        assert prefix == prior, (
            f"Harness digest history through {revision[:12]} changed. Keep the recorded entries "
            "and append the new digest with a new HARNESS_VERSION."
        )
