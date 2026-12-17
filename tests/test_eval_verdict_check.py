import json

import pytest
from folio_eval.concept_card import ConceptCard
from folio_eval.span_schema import LineageStep, RejectedCandidate, SpanAnnotation, SpanDocument
from folio_eval.verdict_check import VerdictQuestion, check_verdicts, publish_verdict_check
from folio_eval.verifier_collect import RunnerReply

DOC = SpanDocument(
    document_id="motion", document_type="motion", text="Claim remains. Claim remains."
)
HASH = "a" * 64


def card(iri):
    return ConceptCard(iri, iri.title(), "A legal claim.", (), None, (), (), (), ())


def tag(*, concept="claim", start=0, end=5, action="confirmed", final=None, agreed=False):
    sources = ("first", "second") if agreed else ("first",)
    return SpanAnnotation(
        document_id=DOC.document_id,
        start=start,
        end=end,
        layer="class",
        concept=concept,
        confidence=0.9,
        sources=sources,
        reviewer_verdict=action,
        final_concept=final,
        lineage=tuple(
            LineageStep(stage="panel_tag", source=source, reason=f"{source} original reason")
            for source in sources
        ),
    )


class FakeRunner:
    def __init__(self, questions=()):
        self.questions = questions
        self.prompts = []

    def __call__(self, prompt, cwd):
        self.prompts.append(prompt)
        return RunnerReply(json.dumps({"questions": self.questions}))


def check(tags, runner, path):
    return check_verdicts([DOC], tags, runner, cwd=path, lookup=card)


def publish(tags, runner, path):
    return publish_verdict_check(
        [DOC],
        check(tags, runner, path),
        path,
        card,
        ontology_sha256=HASH,
        is_class=lambda _: True,
    )


def test_override_of_unanimous_tag_keeps_both_original_reasons(tmp_path):
    swap = tag(action="swapped", final="petition", agreed=True)
    report = publish([swap], FakeRunner(), tmp_path)
    assert len(report["questions"]) == 1
    question = report["questions"][0]
    assert question["kind"] == "agreed_override"
    assert question["panel_reasons"] == {
        "first": "first original reason",
        "second": "second original reason",
    }
    (job_file,) = (tmp_path / "jobs").glob("*.json")
    result = json.loads(job_file.read_text())["cache"]["job"]["result"]
    current, backup = result["annotations"][0]["concepts"]
    assert current["folio_iri"] == "petition"
    assert backup["folio_iri"] == "claim"
    assert question["reason"] in backup["reason"]
    assert result["metadata"]["questioned_verdicts"][0]["reviewer_verdict"] == "swapped"


def test_two_verdicts_for_same_phrase_are_reported_together(tmp_path):
    first = tag()
    other = tag(concept="petition", start=15, end=20)
    runner = FakeRunner(
        [
            {
                "kind": "inconsistent_phrase",
                "ids": ["v1", "v2"],
                "reason": "Both sentences use Claim identically.",
            }
        ]
    )
    (result,) = check([other, first], runner, tmp_path)
    assert result.kind == "inconsistent_phrase"
    assert result.tags == (first, other)
    assert "Claim remains." in runner.prompts[0]


def test_confirmed_unanimous_verdict_is_never_listed(tmp_path):
    runner = FakeRunner(
        [{"kind": "definition_conflict", "ids": ["v1"], "reason": "Invented conflict."}]
    )
    assert check([tag(agreed=True)], runner, tmp_path) == ()
    assert runner.prompts == []


def test_empty_list_writes_report_without_a_job(tmp_path):
    result = publish([tag()], FakeRunner(), tmp_path)
    assert result["questions"] == []
    assert "No verdicts questioned" in (tmp_path / "verdict-check.json").read_text()
    assert not list(tmp_path.rglob("jobs/*.json"))


def test_definition_conflict_preserves_reason_in_the_review_job(tmp_path):
    runner = FakeRunner(
        [
            {
                "kind": "definition_conflict",
                "ids": ["v1"],
                "reason": "The sentence describes a pending request.",
            }
        ]
    )
    result = publish([tag()], runner, tmp_path)
    assert result["questions"][0]["kind"] == "definition_conflict"
    assert "Definition: A legal claim." in runner.prompts[0]
    (path,) = (tmp_path / "jobs").glob("*.json")
    (row,) = json.loads(path.read_text())["cache"]["job"]["result"]["annotations"]
    assert [concept["folio_iri"] for concept in row["concepts"]] == ["claim"]
    assert row["review_reason"] == "The sentence describes a pending request."
    assert any(
        step["action"] == "questioned" and "pending request" in step["reasoning"]
        for step in row["lineage"]
    )


def test_coalesced_swap_and_confirmation_keep_both_tags_backups_and_reasons(tmp_path):
    swapped = tag(concept="a", action="swapped", final="b", agreed=True).model_copy(
        update={"rejected_candidates": (RejectedCandidate(concept="d", reason="First reason."),)}
    )
    confirmed = tag(concept="b").model_copy(
        update={
            "rejected_candidates": (
                RejectedCandidate(concept="d", reason="Second reason.", sources=("second",)),
                RejectedCandidate(concept="d", reason="First reason.", sources=("first",)),
                RejectedCandidate(concept="e", reason="Distinct backup."),
            )
        }
    )
    publish_verdict_check(
        [DOC],
        [
            VerdictQuestion("agreed_override", (swapped,), "Revisit the swap."),
            VerdictQuestion("definition_conflict", (confirmed,), "Revisit the confirmation."),
        ],
        tmp_path,
        card,
        ontology_sha256=HASH,
        is_class=lambda _: True,
    )
    (path,) = (tmp_path / "jobs").glob("*.json")
    (row,) = json.loads(path.read_text())["cache"]["job"]["result"]["annotations"]
    assert row["concepts"][0]["folio_iri"] == "b"
    backups = {concept["folio_iri"]: concept for concept in row["concepts"][1:]}
    assert set(backups) == {"a", "d", "e"}
    assert backups["d"]["reason"] == "First reason. / Second reason."
    assert backups["d"]["sources"] == ["first", "second"]
    assert backups["e"]["reason"] == "Distinct backup."
    assert row["review_reason"] == "Revisit the swap. Revisit the confirmation."


def test_distinct_phrases_cannot_be_reported_as_one_inconsistency(tmp_path):
    runner = FakeRunner(
        [
            {
                "kind": "inconsistent_phrase",
                "ids": ["v1", "v2"],
                "reason": "These are different phrases.",
            }
        ]
    )
    assert check([tag(), tag(concept="petition", start=6, end=13)], runner, tmp_path) == ()


def test_native_review_export_recovers_original_votes_and_ignores_rejected_final_iri(tmp_path):
    from folio_eval.enrich_job_export import enrich_job
    from folio_eval.verdict_check import review_export_annotations

    originals = [tag(agreed=True), tag(concept="petitioner", start=15, end=20, agreed=True)]
    panel_job = enrich_job(DOC, originals, card, ontology_sha256=HASH, is_class=lambda _: True)
    job_file = tmp_path / f"{panel_job['cache']['jobId']}.json"
    job_file.write_text(json.dumps(panel_job))
    job = panel_job["cache"]["job"]
    export = {
        "job_id": job["id"],
        "document_id": DOC.document_id,
        "tags": [
            {
                "job_id": job["id"],
                "document_id": DOC.document_id,
                "tag_id": row["id"],
                "span": {**row["span"]},
                "layer": "class",
                "final_concept_iri": iri,
                "final_concept_label": iri.title(),
                "reviewer_verdict": verdict,
                "original_record": {"primary": row["concepts"][0], "backups": []},
            }
            for row, iri, verdict in zip(
                job["result"]["annotations"],
                ("petition", "petitioner"),
                ("swapped", "rejected"),
                strict=True,
            )
        ],
    }
    verdicts = review_export_annotations(export, tmp_path, {DOC.document_id: DOC}, HASH)
    assert verdicts[0].final_concept == "petition"
    assert verdicts[1].reviewer_verdict == "rejected" and verdicts[1].final_concept is None
    assert verdicts[0].lineage == originals[0].lineage
    assert len(check(verdicts, FakeRunner(), tmp_path)) == 2

    export["tags"][0]["span"]["text"] = "Changed"
    with pytest.raises(ValueError, match="does not match original panel tag"):
        review_export_annotations(export, tmp_path, {DOC.document_id: DOC}, HASH)


def test_native_review_exports_load_both_current_and_superseded_jobs(tmp_path):
    from folio_eval.enrich_job_export import enrich_job
    from folio_eval.verdict_check import review_export_annotations
    from run_panel_tag import _publish_job

    def publish_panel_export(original):
        panel_job = enrich_job(DOC, [original], card, ontology_sha256=HASH, is_class=lambda _: True)
        _publish_job(tmp_path, DOC.document_id, panel_job)
        job = panel_job["cache"]["job"]
        (row,) = job["result"]["annotations"]
        return {
            "job_id": job["id"],
            "document_id": DOC.document_id,
            "tags": [{
                "job_id": job["id"],
                "document_id": DOC.document_id,
                "tag_id": row["id"],
                "span": row["span"],
                "layer": "class",
                "final_concept_iri": "claim",
                "reviewer_verdict": "confirmed",
            }],
        }

    documents = {DOC.document_id: DOC}
    partial_export = publish_panel_export(tag())
    jobs = tmp_path / "jobs"
    partial = review_export_annotations(partial_export, jobs, documents, HASH)
    complete_export = publish_panel_export(tag(agreed=True))
    assert complete_export["job_id"] != partial_export["job_id"]
    for directory in (jobs, tmp_path / "superseded"):
        assert review_export_annotations(partial_export, directory, documents, HASH) == partial
        (complete,) = review_export_annotations(complete_export, directory, documents, HASH)
        assert complete.sources == ("first", "second")
    partial_export["tags"][0]["span"]["text"] = "Changed"
    with pytest.raises(ValueError, match="does not match original panel tag"):
        review_export_annotations(partial_export, jobs, documents, HASH)


def test_questioned_verdict_metadata_is_included_in_job_id(tmp_path):
    def publish_question(final, output):
        original = tag(final=final)
        report = publish_verdict_check(
            [DOC], [VerdictQuestion("definition_conflict", (original,), "Check the meaning.")],
            output, card, ontology_sha256=HASH, is_class=lambda _: True,
        )
        job_id = report["job_ids"][DOC.document_id]
        cache = json.loads((output / "jobs" / f"{job_id}.json").read_bytes())["cache"]
        assert cache["jobId"] == cache["job"]["id"] == job_id
        result = cache["job"]["result"]
        assert result["metadata"]["questioned_verdicts"][0]["final_concept"] == final
        return job_id, result["annotations"]

    omitted_id, omitted_annotations = publish_question(None, tmp_path / "omitted")
    explicit_id, explicit_annotations = publish_question("claim", tmp_path / "explicit")
    assert omitted_annotations == explicit_annotations
    assert omitted_id != explicit_id
    assert publish_question(None, tmp_path / "repeat")[0] == omitted_id


def test_casefold_collision_cannot_be_reported_as_one_phrase(tmp_path):
    doc = DOC.model_copy(update={"text": "Maße. Masse."})
    first = tag(start=0, end=4)
    second = tag(concept="petition", start=6, end=11)
    runner = FakeRunner(
        [{"kind": "inconsistent_phrase", "ids": ["v1", "v2"], "reason": "Same folded phrase."}]
    )
    assert check_verdicts([doc], [first, second], runner, cwd=tmp_path, lookup=card) == ()


def test_astral_before_span_round_trips_through_review_offsets(tmp_path):
    from folio_eval.enrich_job_export import enrich_job
    from folio_eval.verdict_check import review_export_annotations

    doc = DOC.model_copy(update={"text": "🙂 Claim"})
    original = tag(start=2, end=7)
    job = enrich_job(doc, [original], card, ontology_sha256=HASH, is_class=lambda _: True)
    native = job["cache"]["job"]
    job_id = native["id"]
    (tmp_path / f"{job_id}.json").write_text(json.dumps(job))
    (row,) = native["result"]["annotations"]
    span = {"start": 3, "end": 8, "text": "Claim"}
    assert row["span"] == span
    # JavaScript String.slice indexes UTF-16 code units.
    assert (
        doc.text.encode("utf-16-le")[2 * row["span"]["start"] : 2 * row["span"]["end"]].decode(
            "utf-16-le"
        )
        == "Claim"
    )
    export = {
        "job_id": job_id,
        "document_id": doc.document_id,
        "tags": [
            {
                "job_id": job_id,
                "document_id": doc.document_id,
                "tag_id": row["id"],
                "span": span,
                "layer": "class",
                "final_concept_iri": "claim",
                "reviewer_verdict": "confirmed",
            }
        ],
    }
    (returned,) = review_export_annotations(export, tmp_path, {doc.document_id: doc}, HASH)
    assert returned.key == original.key
    assert returned.final_concept == "claim"
    assert returned.quoted_text(doc) == "Claim"
    span["start"] = 1  # Inside the astral character.
    with pytest.raises(ValueError):
        review_export_annotations(export, tmp_path, {doc.document_id: doc}, HASH)
