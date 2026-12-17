"""Require a deliberate review provenance version for changes to job production."""

import ast
import hashlib
import subprocess
import tomllib
from collections import defaultdict
from pathlib import Path

import pytest
from folio_eval.harness_version import (
    HARNESS_SOURCE_DIGESTS,
    HARNESS_VERSION,
    MIN_COLLECTION_EVIDENCE_VERSION,
    require_supported_job_version,
)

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
    "spanbench/h0/prompt_template_v1.md",
    "spanbench/h0/prompt_template_v2.md",
    "spanbench/h0/prompt_template_v3.md",
    "spanbench/policy_v1.json",
)


@pytest.mark.parametrize("version", [3, 4, 5])
def test_review_jobs_accept_harness_versions_with_verified_reply_evidence(version):
    require_supported_job_version("job", {"harness_version": version})


@pytest.mark.parametrize("version", [2, 6])
def test_review_jobs_refuse_versions_outside_the_supported_range(version):
    with pytest.raises(ValueError, match="requires harness_version 3 through 5"):
        require_supported_job_version("job", {"harness_version": version})


def _lookup_versions(lock):
    packages = defaultdict(list)
    for package in lock["package"]:
        packages[package["name"]].append(package)

    # The lookup uses folio-python's search extra. Include its full runtime
    # closure and all locked variants so the pin covers supported Python versions.
    roots = packages["folio-resolve"][0]["optional-dependencies"]["folio"]
    pending = [(row["name"], tuple(row.get("extra", ()))) for row in roots]
    visited = set()
    versions = set()
    while pending:
        name, extras = pending.pop()
        if (name, extras) in visited:
            continue
        visited.add((name, extras))
        for package in packages[name]:
            versions.add((name, package["version"]))
            dependencies = list(package.get("dependencies", ()))
            for extra in extras:
                dependencies.extend(package.get("optional-dependencies", {}).get(extra, ()))
            pending.extend((row["name"], tuple(row.get("extra", ()))) for row in dependencies)
    return sorted(versions)


def _source_digest(lock: str, *, minimum_evidence_version: int) -> str:
    digest = hashlib.sha256()
    for filename in JOB_SOURCES:
        # Text mode normalizes platform line endings.
        source = (ROOT / "eval" / filename).read_text(encoding="utf-8")
        digest.update(filename.encode("utf-8") + b"\0" + source.encode("utf-8") + b"\0")
    for name, version in _lookup_versions(tomllib.loads(lock)):
        digest.update(f"lookup:{name}=={version}\0".encode())
    digest.update(f"MIN_COLLECTION_EVIDENCE_VERSION={minimum_evidence_version}\0".encode())
    return digest.hexdigest()


def test_harness_version_matches_job_producer_sources():
    actual = _source_digest(
        (ROOT / "uv.lock").read_text(encoding="utf-8"),
        minimum_evidence_version=MIN_COLLECTION_EVIDENCE_VERSION,
    )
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


def test_harness_digest_covers_lookup_pins_and_collection_evidence_floor():
    lock = (ROOT / "uv.lock").read_text(encoding="utf-8")
    baseline = _source_digest(lock, minimum_evidence_version=3)
    changed = lock.replace('name = "folio-python"\nversion = "', 'name = "folio-python"\nversion = "0.', 1)
    assert changed != lock
    assert _source_digest(changed, minimum_evidence_version=3) != baseline
    assert _source_digest(lock, minimum_evidence_version=4) != baseline
    assert {"folio-python", "pydantic", "lxml", "rapidfuzz", "marisa-trie"} <= {
        name for name, _ in _lookup_versions(tomllib.loads(lock))
    }
