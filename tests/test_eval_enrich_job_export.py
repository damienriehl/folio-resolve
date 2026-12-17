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


def test_three_layer_candidates_match_pinned_review_models(tmp_path):
    import subprocess
    import sys

    from folio_eval.enrich_job_export import ENRICH_REVISION
    from folio_eval.span_schema import LineageStep

    base = "https://example.org/"
    doc = SpanDocument(document_id="synthetic", document_type="brief", text="Clerk filed it")

    def choice(layer, concept, start, end, source, reason, confidence):
        return SpanAnnotation(
            document_id=doc.document_id, layer=layer, concept=concept,
            start=start, end=end, confidence=confidence,
            lineage=(LineageStep(stage="panel_tag", source=source, reason=reason),),
        )

    cls = choice("class", base + "clerk", 0, 5, "left", "A role.", 0.8)
    left = [
        cls,
        choice("property", base + "filed", 6, 11, "left", "The filing act.", 0.9),
        choice("individual", None, 0, 5, "left", "No verified class.", 0.7),
    ]
    right = [
        cls.model_copy(update={"lineage": (LineageStep(
            stage="panel_tag", source="right", reason="The title names the clerk's role.",
        ),)}),
        choice("property", base + "submitted", 6, 11, "right", "The submission act.", 0.6),
        choice("individual", base + "clerk", 0, 5, "right", "The identified clerk.", 0.95),
        choice("individual", None, 12, 14, "right", "An unclassified mention.", 0.5),
    ]

    def lookup(iri):
        return replace(
            card(iri), domain_iris=(base + "agent",), range_iris=(base + "document",),
            inverse_of_iri=base + "received", inverse_of_label="Received",
        )

    job = enrich_job(
        doc, merge_panel({"left": left, "right": right}).tags, lookup,
        ontology_sha256="a" * 64, is_class=lambda iri: iri == base + "clerk",
    )["cache"]["job"]
    result = job["result"]
    (annotation,) = result["annotations"]
    assert annotation["review_priority"] == 2
    assert annotation["concepts"][0]["sources"] == ["left", "right"]
    assert "A role." in annotation["concepts"][0]["reason"]
    assert "The title names the clerk's role." in annotation["concepts"][0]["reason"]
    filed, submitted = result["properties"]
    assert [prop["review_priority"] for prop in (filed, submitted)] == [0, 0]
    assert filed["sources"] == ["left"] and filed["reason"] == "The filing act."
    (alternate,) = filed["alternates"]
    assert alternate == {
        "folio_iri": base + "submitted", "folio_label": (base + "submitted").title(),
        "folio_definition": "A definition.", "folio_examples": [], "folio_alt_labels": [],
        "domain_iris": [base + "agent"], "range_iris": [base + "document"],
        "inverse_of_iri": base + "received", "inverse_of_label": "Received",
        "confidence": 0.6, "source": "right", "match_type": None,
        "reason": "The submission act.", "sources": ["right"],
    }
    no_class, clerk, single = result["individuals"]
    assert [row["review_priority"] for row in (no_class, clerk, single)] == [0, 0, 1]
    assert no_class["class_links"] == [] and no_class["review_no_primary_class"] is True
    assert no_class["sources"] == ["left"] and no_class["reason"] == "No verified class."
    expected_link = {
        "annotation_id": annotation["id"], "folio_iri": base + "clerk",
        "folio_label": (base + "clerk").title(), "branch": "Branch",
        "relationship": "instance_of", "confidence": 0.95,
        "reason": "The identified clerk.", "sources": ["right"],
    }
    assert no_class["alternates"] == [expected_link]
    (clerk_link,) = clerk["class_links"]
    assert clerk_link == {
        **expected_link,
        "reason": "The identified clerk. left proposed no class: No verified class.",
    }
    assert clerk["sources"] == ["right"]
    assert clerk["alternates"] == [None]
    assert single["class_links"] == [] and single["alternates"] == []
    assert {(step["stage"], step["action"]) for step in annotation["lineage"]} == {
        ("llm_concept", "identified"), ("reconciliation", "merged"),
    }
    assert {step["stage"] for step in result["metadata"]["span_annotations"][0]["lineage"]} == {
        "panel_tag", "panel_merge",
    }
    assert result["metadata"]["enrich_revision"] == "73c9e106bc7b81bd88f73336633a3d45f6e9540d"

    # A standalone folio-resolve checkout still exercises the field contract above.
    git_dir = Path(subprocess.check_output(
        ["git", "rev-parse", "--path-format=absolute", "--git-common-dir"], text=True,
    ).strip())
    enrich = git_dir.parent.with_name("folio-enrich")
    if enrich.is_dir():
        for module in ("models/annotation", "services/review_set_validation", "services/web_formats"):
            source = subprocess.check_output([
                "git", "-C", str(enrich), "show", f"{ENRICH_REVISION}:backend/app/{module}.py",
            ])
            path = tmp_path / "app" / f"{module}.py"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(source)
        subprocess.run(
            [sys.executable, "-c", """
import json
import sys
from app.models.annotation import Annotation, Individual, PropertyAnnotation
from app.services.review_set_validation import validate_seed_fields

job = json.load(sys.stdin)
validate_seed_fields(job)
result = job["result"]
annotation = Annotation.model_validate(result["annotations"][0])
filed = PropertyAnnotation.model_validate(result["properties"][0])
assert filed.alternates[0].domain_iris == ["https://example.org/agent"]
assert filed.alternates[0].sources == ["right"]
no_class, clerk, single = map(Individual.model_validate, result["individuals"])
assert no_class.primary_class_link is single.primary_class_link is None
assert no_class.alternates[0].folio_iri == clerk.primary_class_link.folio_iri
assert clerk.primary_class_link.reason == "The identified clerk. left proposed no class: No verified class."
assert clerk.primary_class_link.sources == ["right"]
assert {(event.stage, event.action) for event in annotation.lineage} == {
    ("llm_concept", "identified"), ("reconciliation", "merged"),
}
assert clerk.primary_class_link.annotation_id == annotation.id
assert clerk.alternates == [None]
"""],
            cwd=tmp_path, input=json.dumps(job), text=True, check=True,
        )
