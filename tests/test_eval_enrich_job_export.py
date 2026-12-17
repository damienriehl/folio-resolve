import hashlib
import json
from dataclasses import replace
from pathlib import Path

import pytest
from folio_eval.concept_card import ConceptCard
from folio_eval.enrich_job_export import enrich_job
from folio_eval.harness_version import HARNESS_VERSION
from folio_eval.panel_merge import merge_panel
from folio_eval.span_schema import RejectedCandidate, SpanAnnotation, SpanDocument

DOC = SpanDocument(document_id="example", document_type="motion", text="Excessive Force Claim")


def card(iri):
    return ConceptCard(iri, iri.title(), "A definition.", (), None, (), (), (), ("Branch",))


def tag(layer, concept, start, end, **kwargs):
    return SpanAnnotation(
        document_id=DOC.document_id,
        layer=layer,
        concept=concept,
        start=start,
        end=end,
        confidence=0.89,
        **kwargs,
    )


def export(annotations):
    return enrich_job(
        DOC,
        annotations,
        card,
        ontology_sha256="a" * 64,
        is_class=lambda iri: iri in {"force", "court", "backup"},
    )


def test_nested_overlapping_spans_survive_merge_and_export():
    rows = [
        tag(
            "class",
            "force",
            0,
            21,
            rejected_candidates=(
                RejectedCandidate(concept="backup", reason="Broader.", sources=("left",)),
            ),
        ),
        tag("property", "asserted", 16, 21),
        tag("individual", "force", 10, 21),
    ]
    merged = merge_panel({"left": rows, "right": rows})
    job = export(merged.tags)["cache"]["job"]
    result = job["result"]
    (cls,) = result["annotations"]
    (prop,) = result["properties"]
    (ind,) = result["individuals"]
    assert [
        (r["span"]["start"], r["span"]["end"], r["span"]["text"]) for r in (cls, prop, ind)
    ] == [
        (0, 21, "Excessive Force Claim"),
        (16, 21, "Claim"),
        (10, 21, "Force Claim"),
    ]
    assert ind["class_links"][0]["annotation_id"] == cls["id"]
    assert ind["class_links"][0]["folio_iri"] == cls["concepts"][0]["folio_iri"]
    assert cls["concepts"][0]["sources"] == ["left", "right"]
    assert cls["concepts"][0]["confidence"] == pytest.approx(0.89)
    assert cls["concepts"][1]["state"] == "backup"
    assert cls["concepts"][1]["reason"] == "Broader."


def test_export_contains_pinned_demo_structure_for_all_three_layers():
    fixture = Path(__file__).parent / "fixtures/spanbench/rich_motion_structure.json"
    expected = json.loads(fixture.read_text())
    actual = export(
        [
            tag("class", "force", 0, 21),
            tag("property", "asserted", 16, 21),
            tag("individual", "court", 0, 9),
        ]
    )

    def assert_shape(reference, value):
        if isinstance(reference, dict):
            assert reference.keys() <= value.keys()
            for name, item in reference.items():
                assert_shape(item, value[name])
        elif isinstance(reference, list):
            assert len(value) == len(reference)
            for item, target in zip(reference, value, strict=True):
                assert_shape(item, target)
        elif reference is not None:
            assert type(reference) is type(value)

    assert_shape(expected, actual)
    job = actual["cache"]["job"]
    assert job["status"] == "completed"
    assert job["result"]["canonical_text"]["full_text"] == DOC.text
    assert job["result"]["individuals"][0]["class_links"][0]["folio_iri"] == "court"
    assert job["result"]["individuals"][0]["class_links"][0]["annotation_id"] is None


def test_individual_requires_resolvable_class_link():
    with pytest.raises(ValueError, match="unresolved individual class"):
        export([tag("individual", "asserted", 16, 21)])


def test_export_job_id_changes_with_tag_set_text_and_review_input():
    claim = tag("class", "force", 16, 21)
    extra = tag("class", "court", 0, 9)

    def job_id(tags, document=DOC, **kwargs):
        cache = enrich_job(
            document,
            tags,
            card,
            ontology_sha256="a" * 64,
            is_class=lambda _: True,
            **kwargs,
        )["cache"]
        assert cache["jobId"] == cache["job"]["id"]
        return cache["jobId"]

    original = job_id([claim, extra])
    assert job_id(iter([extra, claim])) == original
    assert job_id([claim]) != original
    assert job_id([claim, extra], DOC.model_copy(update={"text": DOC.text + "."})) != original
    assert job_id([claim, extra], review_reasons={claim.key: "Read this again."}) != original
    assert job_id([claim, extra], review_set="Another review") != original

def test_export_job_id_includes_rendered_review_data_and_metadata(monkeypatch):
    claim = tag("class", "force", 16, 21)

    def build(lookup):
        return enrich_job(DOC, [claim], lookup, ontology_sha256="a" * 64, is_class=lambda _: True)["cache"]

    original = build(card)
    changed = build(lambda iri: replace(card(iri), synonyms=("One more synonym",)))
    assert changed["job"]["result"]["annotations"][0]["concepts"][0]["folio_alt_labels"] == [
        "One more synonym",
    ]
    assert changed["jobId"] != original["jobId"]

    monkeypatch.setattr("folio_eval.enrich_job_export.ENRICH_REVISION", "updated")
    updated = build(card)
    assert updated["job"]["result"]["metadata"]["enrich_revision"] == "updated"
    assert updated["jobId"] != original["jobId"]


def test_review_source_binds_the_original_job_and_source_completion():
    completion = {"first": True, "second": False, "third": None}
    cache = enrich_job(
        DOC, [], card, ontology_sha256="a" * 64, is_class=lambda _: True,
        additional_metadata={"reply_completion": completion},
    )["cache"]
    job = cache["job"]
    metadata = job["result"]["metadata"]
    marker = metadata["review_source"].copy()
    del metadata["review_source"]["sha256"]
    del job["id"]
    assert "job_content" not in cache
    assert marker == {
        "sha256": hashlib.sha256(json.dumps(job, sort_keys=True).encode()).hexdigest(),
        "harness_version": HARNESS_VERSION,
        "placement_version": metadata["placement_version"],
        "document_id": DOC.document_id,
        "reply_completion": completion,
    }
