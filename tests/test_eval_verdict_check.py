import hashlib
import json
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from pathlib import Path
from select import select
from threading import Event
from types import SimpleNamespace
from uuid import NAMESPACE_URL, uuid5

import pytest
from folio_eval.concept_card import ConceptCard
from folio_eval.enrich_job_export import enrich_job, job_content_id, job_content_marker
from folio_eval.harness_version import HARNESS_VERSION, MIN_REVIEW_JOB_VERSION
from folio_eval.panel_tag import PLACEMENT_VERSION, parse_panel_reply
from folio_eval.span_schema import LineageStep, RejectedCandidate, SpanAnnotation, SpanDocument
from folio_eval.span_score import score_spans
from folio_eval.verdict_check import (
    VerdictQuestion,
    check_verdicts,
    publish_verdict_check,
    review_export_annotations,
)
from folio_eval.verifier_collect import RunnerReply

DOC = SpanDocument(
    document_id="motion", document_type="motion", text="Claim remains. Claim remains."
)
HASH = "a" * 64


def card(iri):
    return ConceptCard(iri, iri.rsplit("/", 1)[-1].title(), "A legal claim.", (), None, (), (), (), ())


def completed_panel_job(*args, **kwargs):
    metadata = {"reply_completion": {"first": True, "second": True}}
    if not kwargs.pop("legacy_template", False):
        metadata.update(prompt_template="v2", prompt_template_sha256="c" * 64)
    metadata.update(kwargs.pop("additional_metadata", {}))
    return enrich_job(*args, **kwargs, additional_metadata=metadata)


def job_file(output, job_id):
    jobs = output / "jobs"
    jobs.mkdir(exist_ok=True)
    return jobs / f"{job_id}.json"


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
    assert "review_reason" not in row
    assert "The sentence describes a pending request." in row["concepts"][0]["reason"]
    assert any(
        step["stage"] == "branch_judge" and step["action"] == "identified"
        and "pending request" in step["reasoning"]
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
    assert "review_reason" not in row
    assert "Revisit the swap. Revisit the confirmation." in row["concepts"][0]["reason"]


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


def test_native_review_export_recovers_original_votes_and_clears_rejected_final_iri(tmp_path):
    originals = [
        tag(agreed=True).model_copy(
            update={"rejected_candidates": (RejectedCandidate(concept="petition", reason="Backup"),)}
        ),
        tag(concept="petitioner", start=15, end=20, agreed=True),
    ]
    panel_job = completed_panel_job(DOC, originals, card, ontology_sha256=HASH, is_class=lambda _: True)
    job_file(tmp_path, panel_job["cache"]["jobId"]).write_text(json.dumps(panel_job))
    job = panel_job["cache"]["job"]
    export = {
        "job_id": job["id"],
        "document_id": DOC.document_id,
        "job_content": job["result"]["metadata"]["review_source"],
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
                "original_record": {"primary": row["concepts"][0], "backups": row["concepts"][1:]},
            }
            for row, iri, verdict in zip(
                job["result"]["annotations"],
                ("petition", "petitioner"),
                ("swapped", "rejected"),
                strict=True,
            )
        ],
    }
    verdicts = review_export_annotations(export, tmp_path / "jobs", {DOC.document_id: DOC}, HASH)
    assert verdicts[0].final_concept == "petition"
    assert verdicts[1].reviewer_verdict == "rejected" and verdicts[1].final_concept is None
    assert verdicts[0].lineage == originals[0].lineage
    assert len(check(verdicts, FakeRunner(), tmp_path)) == 2

    export["tags"][0]["span"]["text"] = "Changed"
    with pytest.raises(ValueError, match="does not match original panel tag"):
        review_export_annotations(export, tmp_path / "jobs", {DOC.document_id: DOC}, HASH)


def test_native_review_exports_refuse_superseded_jobs_and_name_the_current_job(tmp_path):
    from run_panel_tag import _publish_job

    def publish_panel_export(original):
        panel_job = completed_panel_job(DOC, [original], card, ontology_sha256=HASH, is_class=lambda _: True)
        _publish_job(tmp_path, DOC.document_id, panel_job)
        return native_export(DOC, panel_job)

    documents = {DOC.document_id: DOC}
    partial_export = publish_panel_export(tag())
    jobs = tmp_path / "jobs"
    partial = review_export_annotations(partial_export, jobs, documents, HASH)
    assert partial == [tag(final="claim")]
    complete_export = publish_panel_export(tag(agreed=True))
    assert complete_export["job_id"] != partial_export["job_id"]
    for directory in (jobs, tmp_path / "superseded"):
        with pytest.raises(ValueError, match=rf"{partial_export['job_id']}.*superseded.*{complete_export['job_id']}.*re-review"):
            review_export_annotations(partial_export, directory, documents, HASH)
        (complete,) = review_export_annotations(complete_export, directory, documents, HASH)
        assert complete.sources == ("first", "second")
    complete_export["tags"][0]["span"]["text"] = "Changed"
    with pytest.raises(ValueError, match="does not match original panel tag"):
        review_export_annotations(complete_export, jobs, documents, HASH)


def native_export(document, job):
    cache = job["cache"]
    job_id = cache["jobId"]
    return {
        "job_id": job_id,
        "document_id": document.document_id,
        "job_content": deepcopy(cache["job"]["result"]["metadata"]["review_source"]),
        "tags": [
            {
                "job_id": job_id,
                "document_id": document.document_id,
                "tag_id": row["id"],
                "span": row["span"],
                "layer": "class",
                "final_concept_iri": row["concepts"][0]["folio_iri"],
                "final_concept_label": row["concepts"][0]["folio_label"],
                "reviewer_verdict": "confirmed",
                "original_record": {
                    "primary": row["concepts"][0].copy(),
                    "backups": [candidate.copy() for candidate in row["concepts"][1:]],
                },
            }
            for row in job["cache"]["job"]["result"]["annotations"]
        ],
    }


@pytest.mark.parametrize("include_echo", [False, True])
@pytest.mark.parametrize("version", [None, 0, 999, True], ids=["missing", "older", "newer", "bool"])
def test_review_refuses_prior_parser_job_that_counted_error_with_claim_as_success(
    tmp_path, include_echo, version,
):
    from run_panel_tag import _publish_job

    doc = DOC.model_copy(update={"text": "Claim"})
    raw = RunnerReply(json.dumps({
        "tags": [{"quote": "Claim", "before": "", "after": "", "layer": "class",
                  "concept": "claim", "confidence": 0.9, "rejected_candidates": []}],
        "error": "lookup stopped after first tag",
    }))
    reply = parse_panel_reply(raw, doc, "first", lambda *_: True)
    assert reply.error == "reported_error"
    assert [row.concept for row in reply.tags] == ["claim"]
    # The previous parser counted this vote and the empty peer as successful.
    job = completed_panel_job(doc, reply.tags, card, ontology_sha256=HASH, is_class=lambda _: True)
    cache = job["cache"]
    body = cache["job"]
    marker = body["result"]["metadata"]["review_source"]
    if version is None:
        marker.pop("harness_version", None)
    else:
        marker["harness_version"] = version
    del body["id"]
    marker["sha256"] = job_content_marker(body)["sha256"]
    cache["jobId"] = body["id"] = job_content_id(body)
    export = native_export(doc, job)
    if not include_echo:
        del export["job_content"]
    jobs = tmp_path / "jobs"
    _publish_job(tmp_path, doc.document_id, job)
    documents = {doc.document_id: doc}

    with pytest.raises(ValueError, match=rf"{body['id']}.*harness_version.*saved replies.*--relocate"):
        review_export_annotations(export, jobs, documents, HASH)

    replacement = completed_panel_job(
        doc, [], card, ontology_sha256=HASH, is_class=lambda _: True,
        additional_metadata={"reply_completion": {"first": reply.succeeded, "second": True}},
    )
    _publish_job(tmp_path, doc.document_id, replacement)
    current = native_export(doc, replacement)
    with pytest.raises(ValueError, match=rf"{body['id']}.*superseded.*{current['job_id']}"):
        review_export_annotations(export, jobs, documents, HASH)
    with pytest.raises(ValueError, match="first: failed"):
        review_export_annotations(current, jobs, documents, HASH)


@pytest.mark.parametrize("empty", [False, True], ids=["with-tags", "empty"])
@pytest.mark.parametrize("marker", ["missing", "digest", "version", "document", "completion", "null", "saved-digest"])
def test_review_snapshot_requires_matching_job_content(tmp_path, empty, marker):
    from folio_eval.verdict_check import load_review_snapshots

    job = completed_panel_job(DOC, [] if empty else [tag()], card, ontology_sha256=HASH, is_class=lambda _: True)
    export = native_export(DOC, job)
    cache = job["cache"]
    saved = cache["job"]
    saved_marker = saved["result"]["metadata"]["review_source"]
    if marker == "missing":
        del export["job_content"]
        # Remove the saved marker as well to exercise a job with no proof.
        del saved["result"]["metadata"]["review_source"]
        del saved["id"]
        export["job_id"] = cache["jobId"] = saved["id"] = job_content_id(saved)
    elif marker == "digest":
        export["job_content"]["sha256"] = "0" * 64
    elif marker == "version":
        export["job_content"]["placement_version"] -= 1
    elif marker == "document":
        export["job_content"]["document_id"] = "another-document"
    elif marker == "completion":
        export["job_content"]["reply_completion"] = {"first": True}
    elif marker == "null":
        export["job_content"] = None
    else:
        del export["job_content"]
        saved_marker["sha256"] = "0" * 64
    job_id = export["job_id"]
    job_file(tmp_path, job_id).write_text(json.dumps(job))
    snapshot = tmp_path / "review.json"
    snapshot.write_text(json.dumps(export))
    with pytest.raises(ValueError, match=rf"{job_id}.*job.content marker"):
        load_review_snapshots([snapshot], tmp_path / "jobs", {DOC.document_id: DOC}, HASH)


@pytest.mark.parametrize("empty", [False, True], ids=["with-tags", "empty"])
def test_native_export_without_echo_binds_to_the_saved_job(tmp_path, empty):
    job = completed_panel_job(DOC, [] if empty else [tag()], card, ontology_sha256=HASH, is_class=lambda _: True)
    export = native_export(DOC, job)
    job_file(tmp_path, export["job_id"]).write_text(json.dumps(job))
    del export["job_content"]
    documents = {DOC.document_id: DOC}
    assert review_export_annotations(export, tmp_path / "jobs", documents, HASH) == (
        [] if empty else [tag(final="claim")]
    )

    if not empty:
        export["tags"].clear()
        with pytest.raises(ValueError, match="missing panel tags"):
            review_export_annotations(export, tmp_path / "jobs", documents, HASH)


def test_native_export_without_echo_refuses_a_partial_job_with_reviewed_tags(tmp_path):
    job = completed_panel_job(
        DOC, [tag()], card, ontology_sha256=HASH, is_class=lambda _: True,
        additional_metadata={"reply_completion": {"first": True, "second": None}},
    )
    export = native_export(DOC, job)
    del export["job_content"]
    job_file(tmp_path, export["job_id"]).write_text(json.dumps(job))
    with pytest.raises(ValueError, match=rf"{DOC.document_id}: second: missing"):
        review_export_annotations(export, tmp_path / "jobs", {DOC.document_id: DOC}, HASH)


@pytest.mark.parametrize(
    ("completion", "message"),
    [
        ({"first": False, "second": False}, "first: failed, second: failed"),
        ({"first": True, "second": None}, "second: missing"),
        ({"first": True, "second": True}, None),
        ({"first": True}, "reply_completion.*--relocate"),
        ("legacy-cache", "reply_completion.*--relocate"),
        ("legacy-echo", "reply_completion.*--relocate"),
        ("marker-without-proof", "reply_completion.*--relocate"),
    ],
    ids=["failed", "missing", "success", "one-source", "legacy-cache", "legacy-echo", "no-proof"],
)
@pytest.mark.parametrize("entry_point", ["importer", "run_span_score", "run_verdict_check"])
def test_empty_review_coverage_requires_no_failed_or_missing_sources(
    tmp_path, monkeypatch, capsys, entry_point, completion, message,
):
    from importlib import import_module

    def save(filename, payload):
        path = tmp_path / filename
        path.write_text(json.dumps(payload))
        return str(path)

    job = enrich_job(
        DOC, [], card, ontology_sha256=HASH, is_class=lambda _: True,
        additional_metadata={"reply_completion": completion} if isinstance(completion, dict) else {},
    )
    cache = job["cache"]
    body = cache["job"]
    metadata = body["result"]["metadata"]
    if completion in ("legacy-cache", "legacy-echo"):
        del metadata["review_source"]
        del body["id"]
        marker = job_content_marker(body)
        legacy = {field: marker[field] for field in ("sha256", "placement_version")}
        cache["jobId"] = body["id"] = job_content_id(body)
        export = {"job_id": body["id"], "document_id": DOC.document_id, "tags": []}
        if completion == "legacy-cache":
            cache["job_content"] = legacy
        else:
            export["job_content"] = legacy
    else:
        if completion == "marker-without-proof":
            del metadata["review_source"]["reply_completion"]
            del body["id"]
            metadata["review_source"]["sha256"] = job_content_marker(body)["sha256"]
            cache["jobId"] = body["id"] = job_content_id(body)
        export = native_export(DOC, job)
    job_file(tmp_path, export["job_id"]).write_text(json.dumps(job))
    if entry_point == "importer":
        if message:
            with pytest.raises(ValueError, match=rf"{DOC.document_id}.*{message}"):
                review_export_annotations(export, tmp_path / "jobs", {DOC.document_id: DOC}, HASH)
        else:
            assert review_export_annotations(export, tmp_path / "jobs", {DOC.document_id: DOC}, HASH) == []
        return

    cli = import_module(entry_point)
    document = DOC.model_dump(mode="json")
    if message is None:
        document["family"] = "filing"
    argv = [
        entry_point, "--documents", save("documents.json", [document]),
        "--panel-jobs", str(tmp_path / "jobs"),
    ]
    review = save("review.json", export)
    output = tmp_path / "verdicts"
    if entry_point == "run_span_score":
        argv += [
            "--gold-mode", "review", "--gold", review, "--allow-unreviewed",
            "--predictions", save("predictions.json", [tag().model_dump(mode="json")]),
        ]
        monkeypatch.setattr(cli, "has_definition", lambda *_: True)
        monkeypatch.setattr(cli, "immediate_neighbors", lambda *_: set())
    else:
        ontology = tmp_path / "ontology.owl"
        ontology.touch()
        argv += [
            "--verdicts", review, "--output", str(output),
            "--runner", "codex", "--model", "fake", "--ontology", str(ontology),
        ]
        monkeypatch.setattr(
            cli, "LookupCodexRunner",
            lambda _: lambda *_: pytest.fail("empty reviews cannot trigger model calls"),
        )
    monkeypatch.setattr(cli, "load_snapshot", lambda _: (None, HASH))
    monkeypatch.setattr(sys, "argv", argv)

    if message:
        with pytest.raises(SystemExit) as error:
            cli.main()
        assert error.value.code == 2
        captured = capsys.readouterr()
        if isinstance(completion, dict) and len(completion) == 2:
            assert f"{DOC.document_id}: {message}" in captured.err
        else:
            assert re.search(rf"{DOC.document_id}.*{message}", captured.err)
        assert not captured.out
        assert not output.exists()
    else:
        cli.main()
        if entry_point == "run_span_score":
            report = json.loads(capsys.readouterr().out)
            assert report["unreviewed_documents"] == []
            assert report["strict"]["overall"]["fp"] == 1
        else:
            assert (output / "verdict-check.json").is_file()


@pytest.mark.parametrize(
    ("case", "message"),
    [
        ("missing-original", "original_record"),
        ("rebound-legacy", "original_record does not match"),
        ("changed-label", "original_record does not match"),
        ("missing-backup", "original_record does not match"),
        ("invented-swap", "final concept"),
        ("rejected-unknown", "final concept"),
        ("unreviewed-unknown", "final concept"),
        ("wrong-final-label", "final concept"),
        ("missing-final", "final concept"),
    ],
)
def test_native_review_refuses_changed_candidates(tmp_path, case, message):
    original = tag().model_copy(
        update={"rejected_candidates": (RejectedCandidate(concept="petition", reason="Backup"),)}
    )
    panel_job = completed_panel_job(DOC, [original], card, ontology_sha256=HASH, is_class=lambda _: True)
    export = native_export(DOC, panel_job)
    job_file(tmp_path, export["job_id"]).write_text(json.dumps(panel_job))
    (row,) = export["tags"]
    if case == "missing-original":
        del row["original_record"]
    elif case == "rebound-legacy":
        legacy = completed_panel_job(
            DOC, [original], lambda iri: card("former-backup") if iri == "petition" else card(iri),
            ontology_sha256=HASH, is_class=lambda _: True,
        )
        cache = legacy["cache"]
        job = cache["job"]
        job["result"]["metadata"]["placement_version"] = PLACEMENT_VERSION - 1
        job.pop("id")
        job["id"] = cache["jobId"] = job_content_id(job)
        stale = native_export(DOC, legacy)
        assert stale["job_id"] != export["job_id"]
        # Isolate candidate binding even if an export also rewrites tag IDs.
        stale["tags"][0]["tag_id"] = row["tag_id"]
        stale["job_id"] = stale["tags"][0]["job_id"] = export["job_id"]
        stale["job_content"] = export["job_content"]
        export = stale
    elif case == "changed-label":
        row["original_record"]["primary"]["folio_label"] = "A different claim"
    elif case == "missing-backup":
        row["original_record"]["backups"].clear()
    else:
        action, iri, label = {
            "invented-swap": ("swapped", "unlisted", "Unlisted"),
            "rejected-unknown": ("rejected", "unlisted", "Unlisted"),
            "unreviewed-unknown": ("unreviewed", "unlisted", "Unlisted"),
            "wrong-final-label": ("confirmed", "claim", "Not the claim label"),
            "missing-final": ("confirmed", None, None),
        }[case]
        row.update(reviewer_verdict=action, final_concept_iri=iri, final_concept_label=label)

    with pytest.raises(ValueError, match=message):
        review_export_annotations(export, tmp_path / "jobs", {DOC.document_id: DOC}, HASH)


def test_legacy_review_cannot_rebind_when_spans_and_candidates_are_identical(tmp_path, monkeypatch):
    import folio_eval.enrich_job_export as exporter

    original = tag().model_copy(
        update={"rejected_candidates": (RejectedCandidate(concept="petition", reason="Backup"),)}
    )

    def build():
        return completed_panel_job(DOC, [original], card, ontology_sha256=HASH, is_class=lambda _: True)

    with monkeypatch.context() as legacy_version:
        legacy_version.setattr(exporter, "HARNESS_VERSION", HARNESS_VERSION - 1)
        legacy = build()
    current = build()
    export = native_export(DOC, legacy)
    current_export = native_export(DOC, current)
    (old_row,) = export["tags"]
    (current_row,) = current_export["tags"]
    assert old_row["original_record"] == current_row["original_record"]
    assert old_row["span"] == current_row["span"]
    assert export["job_id"] != current_export["job_id"]
    job_file(tmp_path, current_export["job_id"]).write_text(json.dumps(current))
    export["job_id"] = old_row["job_id"] = current_export["job_id"]

    with pytest.raises(ValueError, match=rf"{export['job_id']}.*mismatched job content marker"):
        review_export_annotations(export, tmp_path / "jobs", {DOC.document_id: DOC}, HASH)
    export["job_content"] = current_export["job_content"]
    with pytest.raises(ValueError, match="does not match original panel tag"):
        review_export_annotations(export, tmp_path / "jobs", {DOC.document_id: DOC}, HASH)
    assert old_row["tag_id"] != current_row["tag_id"]


def test_native_review_imports_promote_then_reject_with_unrelated_confirmation(tmp_path):
    original = tag().model_copy(
        update={"rejected_candidates": (RejectedCandidate(concept="petition", reason="Backup"),)}
    )
    confirmed = tag(concept="motion", start=15, end=20)
    panel_job = completed_panel_job(
        DOC, [original, confirmed], card, ontology_sha256=HASH, is_class=lambda _: True,
    )
    export = native_export(DOC, panel_job)
    export["tags"][0].update(
        reviewer_verdict="rejected", final_concept_iri="petition", final_concept_label="Petition",
    )
    job_file(tmp_path, export["job_id"]).write_text(json.dumps(panel_job))
    rejected, unrelated = review_export_annotations(export, tmp_path / "jobs", {DOC.document_id: DOC}, HASH)
    assert (rejected.reviewer_verdict, rejected.concept, rejected.final_concept) == (
        "rejected", "claim", None,
    )
    assert unrelated.reviewer_verdict == "confirmed"
    report = score_spans(
        [tag(concept="petition"), confirmed], [rejected, unrelated], [DOC],
        neighbors=lambda _: set(), has_definition=lambda _: True, gold_mode="review",
    )
    for counts in (report.strict.overall, report.lenient.overall):
        assert (counts.tp, counts.fp, counts.fn) == (1, 1, 0)


@pytest.mark.parametrize(
    ("word", "chosen", "action", "final"),
    [("swapped", "claim", "confirmed", "claim"), ("unreviewed", "petition", "unreviewed", None)],
)
def test_review_derives_action_from_candidate_without_promoting_unreviewed(
    tmp_path, word, chosen, action, final,
):
    original = tag().model_copy(
        update={"rejected_candidates": (
            RejectedCandidate(concept="petition", reason="First backup"),
            RejectedCandidate(concept="motion", reason="Second backup"),
        )}
    )
    panel_job = completed_panel_job(DOC, [original], card, ontology_sha256=HASH, is_class=lambda _: True)
    export = native_export(DOC, panel_job)
    job_file(tmp_path, export["job_id"]).write_text(json.dumps(panel_job))
    (row,) = export["tags"]
    row.update(reviewer_verdict=word, final_concept_iri=chosen, final_concept_label=chosen.title())
    row["original_record"]["backups"].reverse()
    row["original_record"]["primary"]["reason"] = "UI-only metadata"

    (reviewed,) = review_export_annotations(export, tmp_path / "jobs", {DOC.document_id: DOC}, HASH)
    assert reviewed.reviewer_verdict == action
    assert reviewed.final_concept == final


@pytest.mark.parametrize("cli_name", ["run_span_score", "run_verdict_check"])
@pytest.mark.parametrize("archived", [False, True], ids=["same-job", "archived-and-current"])
def test_review_clis_refuse_multiple_snapshots_for_one_document(
    tmp_path, monkeypatch, capsys, cli_name, archived,
):
    from importlib import import_module

    from run_panel_tag import _publish_job

    cli = import_module(cli_name)
    panel_job = completed_panel_job(DOC, [tag()], card, ontology_sha256=HASH, is_class=lambda _: True)
    _publish_job(tmp_path, DOC.document_id, panel_job)
    confirmed = native_export(DOC, panel_job)
    if archived:
        panel_job = completed_panel_job(
            DOC, [tag(agreed=True)], card, ontology_sha256=HASH, is_class=lambda _: True,
        )
        _publish_job(tmp_path, DOC.document_id, panel_job)
        assert (tmp_path / "superseded" / f"{confirmed['job_id']}.json").is_file()
    rejected = native_export(DOC, panel_job)
    rejected["tags"][0]["reviewer_verdict"] = "rejected"

    def save(filename, payload):
        path = tmp_path / filename
        path.write_text(json.dumps(payload))
        return str(path)

    files = [save("confirmed.json", confirmed), save("rejected.json", rejected)]
    argv = [
        cli_name, "--documents", save("documents.json", [DOC.model_dump(mode="json")]),
        "--panel-jobs", str(tmp_path / "jobs"),
    ]
    if cli_name == "run_span_score":
        argv += [
            "--gold-mode", "review", "--gold", *files,
            "--predictions", save("predictions.json", [tag().model_dump(mode="json")]),
        ]
        monkeypatch.setattr(cli, "has_definition", lambda *_: True)
        monkeypatch.setattr(cli, "immediate_neighbors", lambda *_: set())
    else:
        ontology = tmp_path / "ontology.owl"
        ontology.touch()
        argv += [
            "--verdicts", *files, "--output", str(tmp_path / "verdicts"),
            "--runner", "codex", "--model", "fake", "--ontology", str(ontology),
        ]
        monkeypatch.setattr(
            cli, "check_verdicts", lambda *_, **__: pytest.fail("duplicate snapshots reached checking"),
        )
    monkeypatch.setattr(cli, "load_snapshot", lambda _: (None, HASH))
    monkeypatch.setattr(sys, "argv", argv)

    with pytest.raises(SystemExit) as error:
        cli.main()
    assert error.value.code == 2
    captured = capsys.readouterr()
    assert not captured.out
    assert all(
        part in captured.err
        for part in ("multiple review snapshots", DOC.document_id, *files)
    )


def panel_job_for_native_review():
    base = "https://example.org/spanbench/"
    tags = [
        tag(concept=base + "claim", action="unreviewed").model_copy(
            update={"rejected_candidates": (
                RejectedCandidate(concept=base + "petition", reason="Backup"),
            )}
        ),
        tag(concept=base + "claims", action="unreviewed").model_copy(update={"layer": "property"}),
        tag(concept=base + "person", action="unreviewed", start=15, end=20).model_copy(
            update={"layer": "individual"}
        ),
    ]
    return completed_panel_job(
        DOC, tags, card, ontology_sha256=HASH, is_class=lambda _: True,
        review_set=f"Span benchmark · {DOC.document_id}",
    )


def _promoted_snapshot_with_completion():
    fixtures = Path(__file__).parent / "fixtures/spanbench"
    job = json.loads((fixtures / "promote_then_confirm_job.json").read_bytes())
    export = json.loads((fixtures / "promote_then_confirm_review.json").read_bytes())
    cache = job["cache"]
    body = cache["job"]
    metadata = body["result"]["metadata"]
    metadata["reply_completion"] = {"first": True, "second": True}
    del body["id"]
    marker = job_content_marker(body)
    metadata["review_source"] = marker
    marker["harness_version"] = HARNESS_VERSION
    marker["sha256"] = job_content_marker(body)["sha256"]
    export["job_content"] = deepcopy(marker)
    export["job_id"] = cache["jobId"] = body["id"] = job_content_id(body)
    for row in export["tags"]:
        row["job_id"] = export["job_id"]
    return job, export


@pytest.mark.parametrize("entry_point", ["importer", "run_span_score", "run_verdict_check"])
@pytest.mark.parametrize("include_echo", [False, True])
@pytest.mark.parametrize("mode", [
    "missing", "class-only", "all-originals", "class-rows-only", "invalid-extra", "missing-class",
])
def test_review_entry_points_require_original_candidates_by_layer(
    tmp_path, monkeypatch, capsys, entry_point, include_echo, mode,
):
    from importlib import import_module

    def save(filename, payload):
        path = tmp_path / filename
        path.write_text(json.dumps(payload))
        return str(path)

    job, export = _promoted_snapshot_with_completion()
    if not include_echo:
        del export["job_content"]
    if mode in {"missing", "class-only"}:
        for row in export["tags"]:
            if row["layer"] == "property":
                del row["original_record"]
            elif row["layer"] == "individual":
                row["original_record"].clear()
    if mode == "class-rows-only":
        export["tags"] = [row for row in export["tags"] if row["layer"] == "class"]
    elif mode == "invalid-extra":
        property_row = next(row for row in export["tags"] if row["layer"] == "property")
        property_row["original_record"]["primary"]["folio_label"] = "Tampered label"
    elif mode == "missing-class":
        export["tags"] = [row for row in export["tags"] if row["layer"] != "class"]
    for row in export["tags"]:
        row["reviewer_verdict"] = "confirmed"
    job_file(tmp_path, export["job_id"]).write_text(json.dumps(job))
    class_only = mode not in {"missing", "all-originals"}
    selected = ["class"] if class_only else ["class", "property", "individual"]
    errors = {
        "missing": ("property", "individual", "original_record.primary", "original_record.backups"),
        "invalid-extra": ("original_record does not match",),
        "missing-class": ("missing panel tags",),
    }
    expected_error = errors.get(mode)
    if entry_point == "importer":
        kwargs = {"layers": ("class",)} if class_only else {}
        if expected_error:
            with pytest.raises(ValueError) as error:
                review_export_annotations(export, tmp_path / "jobs", {DOC.document_id: DOC}, HASH, **kwargs)
            assert all(field in str(error.value) for field in expected_error)
        else:
            tags = review_export_annotations(export, tmp_path / "jobs", {DOC.document_id: DOC}, HASH, **kwargs)
            assert [row.layer for row in tags] == selected
        return

    cli = import_module(entry_point)
    argv = [
        entry_point, "--documents", save("documents.json", [DOC.model_dump(mode="json")]),
        "--panel-jobs", str(tmp_path / "jobs"),
    ]
    review = save("review.json", export)
    output = tmp_path / "verdicts"
    if entry_point == "run_span_score":
        predictions = [
            tag(concept=row["final_concept_iri"], start=row["span"]["start"], end=row["span"]["end"])
            .model_copy(update={"layer": row["layer"]}).model_dump(mode="json")
            for row in export["tags"]
        ]
        argv += [
            "--gold-mode", "review", "--gold", review,
            "--predictions", save("predictions.json", predictions),
        ]
        monkeypatch.setattr(cli, "has_definition", lambda *_: True)
        monkeypatch.setattr(cli, "immediate_neighbors", lambda *_: set())
    else:
        ontology = tmp_path / "ontology.owl"
        ontology.touch()
        argv += [
            "--verdicts", review, "--output", str(output),
            "--runner", "codex", "--model", "fake", "--ontology", str(ontology),
        ]

        def check(_documents, verdicts, *_args, **_kwargs):
            assert not expected_error
            assert [row.layer for row in verdicts] == selected
            return ()

        monkeypatch.setattr(cli, "check_verdicts", check)
    if class_only:
        argv += ["--layers", "class"]
    monkeypatch.setattr(cli, "load_snapshot", lambda _: (None, HASH))
    monkeypatch.setattr(sys, "argv", argv)
    if expected_error:
        with pytest.raises(SystemExit) as error:
            cli.main()
        assert error.value.code == 2
        captured = capsys.readouterr()
        assert not captured.out
        assert all(field in captured.err for field in expected_error)
        assert not output.exists()
    else:
        cli.main()
        if entry_point == "run_span_score":
            report = json.loads(capsys.readouterr().out)
            assert report["strict"]["overall"]["tp"] == len(selected)
            assert report["strict"]["overall"]["fp"] == 0
        else:
            assert (output / "verdict-check.json").is_file()


def test_panel_job_promote_then_confirm_native_export_scores_promoted_concept(tmp_path):
    from run_panel_tag import _publish_job

    # Captured from folio-enrich f6de313's review-set seed, promote, confirm, and review-export routes.
    fixtures = Path(__file__).parent / "fixtures/spanbench"
    job = json.loads((fixtures / "promote_then_confirm_job.json").read_bytes())
    _publish_job(tmp_path, DOC.document_id, job)
    export = json.loads((fixtures / "promote_then_confirm_review.json").read_bytes())
    with pytest.raises(ValueError, match=r"reply_completion.*--relocate"):
        review_export_annotations(export, tmp_path / "jobs", {DOC.document_id: DOC}, HASH)

    job, export = _promoted_snapshot_with_completion()
    _publish_job(tmp_path, DOC.document_id, job)
    claim = "https://example.org/spanbench/claim"
    petition = "https://example.org/spanbench/petition"
    assert export["tags"][0]["reviewer_verdict"] == "confirmed"
    assert export["tags"][0]["final_concept_iri"] == petition
    swapped, prop, individual = review_export_annotations(
        export, tmp_path / "jobs", {DOC.document_id: DOC}, HASH,
    )
    assert (swapped.reviewer_verdict, swapped.concept, swapped.final_concept) == (
        "swapped", claim, petition,
    )
    assert prop.reviewer_verdict == individual.reviewer_verdict == "unreviewed"
    predictions = [tag(concept=petition), prop, individual]
    report = score_spans(
        predictions, [swapped, prop, individual], [DOC],
        neighbors=lambda _: set(), has_definition=lambda _: True, gold_mode="review",
    )
    assert report.strict.to_json()["overall"]["tp"] == 1
    assert report.strict.to_json()["overall"]["fn"] == 0
    assert report.strict.to_json()["overall"]["fp"] == 2


@pytest.mark.parametrize("human_only", [False, True])
def test_promote_reject_restore_excludes_agreed_document_from_review_gold(
    tmp_path, monkeypatch, capsys, human_only,
):
    import run_span_score as cli
    from run_panel_tag import _publish_job

    original = tag(agreed=True, action="unreviewed").model_copy(update={
        "rejected_candidates": (RejectedCandidate(concept="plea", reason="Backup"),),
    })
    job = completed_panel_job(DOC, [original], card, ontology_sha256=HASH, is_class=lambda _: True)
    _publish_job(tmp_path, DOC.document_id, job)
    export = native_export(DOC, job)
    # The native review export retains the promoted primary after rejection is restored.
    export["tags"][0].update(
        reviewer_verdict="unreviewed", final_concept_iri="plea", final_concept_label="Plea",
    )

    def save(filename, value):
        path = tmp_path / filename
        path.write_text(json.dumps(value))
        return str(path)

    argv = [
        "run_span_score", "--gold-mode", "review", "--gold", save("review.json", export),
        "--panel-jobs", str(tmp_path / "jobs"),
        "--documents", save("documents.json", [DOC.model_dump()]),
        "--predictions", save("predictions.json", [tag(concept="plea").model_dump()]),
    ]
    if human_only:
        argv.append("--require-human-reviewed")
    monkeypatch.setattr(sys, "argv", argv)
    monkeypatch.setattr(cli, "load_snapshot", lambda _: (None, HASH))
    monkeypatch.setattr(cli, "has_definition", lambda *_: True)
    monkeypatch.setattr(cli, "immediate_neighbors", lambda *_: set())
    cli.main()

    report = json.loads(capsys.readouterr().out)
    assert report["unresolved_documents"] == {"motion": 1}
    assert report["review_coverage"] == {
        "scored": 0, "excluded_incomplete": 0, "excluded_unresolved": 1,
    }
    assert report["policy"]["prompt_template_sha256"] == "c" * 64
    (group,) = report["policy_groups"]
    assert group["review_coverage"] == report["review_coverage"]
    assert {"strict", "lenient", "passage_strict"}.isdisjoint(report)
    assert {"strict", "lenient", "passage_strict"}.isdisjoint(group)


@pytest.mark.parametrize("review_state", ["unresolved", "resolved", "human-only"])
def test_review_scoring_excludes_unresolved_documents_and_reports_gold_sources(
    tmp_path, monkeypatch, capsys, review_state,
):
    import run_span_score as cli

    def save(filename, payload):
        path = tmp_path / filename
        path.write_text(json.dumps(payload))
        return str(path)

    disputed = DOC.model_copy(update={"document_id": "disputed", "document_type": "order"})
    missing = DOC.model_copy(update={"document_id": "missing"})
    agreed = tag(agreed=True, action="unreviewed")
    reviewed = tag(concept="motion", start=15, end=20)
    disagreement = [
        tag(concept="claim").model_copy(update={"review_priority": "disagreement"}),
        tag(concept="petition").model_copy(
            update={"sources": ("second",), "review_priority": "disagreement"}
        ),
        tag(concept="motion", start=15, end=20),
    ]
    disagreement = [
        row.model_copy(update={"document_id": disputed.document_id}) for row in disagreement
    ]
    paths = []
    for doc, originals in [(DOC, [agreed, reviewed]), (disputed, disagreement)]:
        job = completed_panel_job(doc, originals, card, ontology_sha256=HASH, is_class=lambda _: True)
        snapshot = native_export(doc, job)
        for row in snapshot["tags"]:
            iri = row["final_concept_iri"]
            if (doc == DOC and iri == "claim") or (doc == disputed and review_state == "unresolved"):
                row["reviewer_verdict"] = "unreviewed"
            elif iri == "petition":
                row["reviewer_verdict"] = "rejected"
        job_file(tmp_path, snapshot["job_id"]).write_text(json.dumps(job))
        paths.append(save(f"{doc.document_id}-review.json", snapshot))

    argv = [
        "run_span_score", "--gold-mode", "review", "--gold", *paths,
        "--panel-jobs", str(tmp_path / "jobs"), "--allow-unreviewed",
        "--documents", save("documents.json", [doc.model_dump() for doc in (DOC, disputed, missing)]),
        "--predictions", save("predictions.json", [
            row.model_dump() for row in (agreed, reviewed, disagreement[0], disagreement[2])
        ]),
        "--passage-gold", save("passage.json", {
            DOC.document_id: ["claim", "motion"], disputed.document_id: ["claim", "motion"],
        }),
    ]
    if review_state == "human-only":
        argv.append("--require-human-reviewed")
    monkeypatch.setattr(sys, "argv", argv)
    monkeypatch.setattr(cli, "load_snapshot", lambda _: (None, HASH))
    monkeypatch.setattr(cli, "has_definition", lambda *_: True)
    monkeypatch.setattr(cli, "immediate_neighbors", lambda *_: set())
    cli.main()
    report = json.loads(capsys.readouterr().out)
    unresolved = review_state == "unresolved"
    assert report["review_coverage"] == {
        "scored": 1 if unresolved else 2,
        "excluded_incomplete": 1,
        "excluded_unresolved": int(unresolved),
    }
    assert report["unreviewed_documents"] == ["missing"]
    assert report["unresolved_documents"] == ({"disputed": 3} if unresolved else {})
    assert report["passage_strict"]["overall"]["tp"] == (2 if unresolved else 4)
    human_only = review_state == "human-only"
    for mode in ("strict", "lenient"):
        table = report[mode]
        counts = table["overall"]
        assert (counts["tp"], counts["fp"], counts["fn"]) == (
            2 if unresolved else 3 if human_only else 4, int(human_only), 0,
        )
        assert table["by_gold_source"]["human_reviewed"]["overall"]["tp"] == (1 if unresolved else 3)
        assert table["by_gold_source"]["panel_agreed"]["overall"]["tp"] == int(not human_only)
        assert ("order" in table["by_document_type"]) == (not unresolved)


@pytest.mark.parametrize("second_review", ["missing", "allowed", "empty", "none", "allow-none"])
def test_span_score_cli_requires_a_snapshot_for_every_document(
    tmp_path, monkeypatch, capsys, second_review,
):
    import run_span_score as cli

    def save(filename, payload):
        path = tmp_path / filename
        path.write_text(json.dumps(payload))
        return str(path)

    second = DOC.model_copy(update={"document_id": "unreviewed", "document_type": "brief"})
    predictions = [tag(), tag(), tag(concept="motion", start=15, end=20)]
    predictions[1:] = [
        prediction.model_copy(update={"document_id": second.document_id})
        for prediction in predictions[1:]
    ]
    job = completed_panel_job(DOC, [predictions[0]], card, ontology_sha256=HASH, is_class=lambda _: True)
    export = native_export(DOC, job)
    job_file(tmp_path, export["job_id"]).write_text(json.dumps(job))
    gold = [save("review.json", export)]
    if second_review == "empty":
        empty_job = completed_panel_job(second, [], card, ontology_sha256=HASH, is_class=lambda _: True)
        empty_export = native_export(second, empty_job)
        job_file(tmp_path, empty_export["job_id"]).write_text(json.dumps(empty_job))
        gold.append(save("empty-review.json", empty_export))
    argv = [
        "run_span_score", "--gold-mode", "review",
        "--documents", save("documents.json", [doc.model_dump() for doc in (DOC, second)]),
        "--predictions", save("predictions.json", [row.model_dump() for row in predictions]),
        "--panel-jobs", str(tmp_path / "jobs"),
        "--passage-gold", save("passage.json", {DOC.document_id: ["claim"], second.document_id: []}),
    ]
    if second_review not in {"none", "allow-none"}:
        argv.extend(["--gold", *gold])
    if second_review in {"allowed", "allow-none"}:
        argv.append("--allow-unreviewed")
    monkeypatch.setattr(sys, "argv", argv)
    monkeypatch.setattr(cli, "load_snapshot", lambda _: (None, HASH))
    monkeypatch.setattr(cli, "has_definition", lambda *_: True)
    monkeypatch.setattr(cli, "immediate_neighbors", lambda *_: set())

    if second_review in {"missing", "none"}:
        with pytest.raises(SystemExit) as exc:
            cli.main()
        assert exc.value.code == 2
        captured = capsys.readouterr()
        assert "missing review snapshot" in captured.err and second.document_id in captured.err
        assert (DOC.document_id in captured.err) == (second_review == "none")
        assert not captured.out
        return
    cli.main()
    report = json.loads(capsys.readouterr().out)
    excluded = {"allowed": [second.document_id], "allow-none": [DOC.document_id, second.document_id]}
    assert report["unreviewed_documents"] == excluded.get(second_review, [])
    if second_review == "allow-none":
        assert {"policy", "strict", "lenient", "passage_strict"}.isdisjoint(report)
        assert report["policy_groups"] == []
        assert report["review_coverage"] == {
            "scored": 0, "excluded_incomplete": 2, "excluded_unresolved": 0,
        }
        return
    for mode in ("strict", "lenient", "passage_strict"):
        assert report[mode]["overall"]["tp"] == 1
        assert report[mode]["overall"]["fp"] == (2 if second_review == "empty" else 0)
        assert report[mode]["overall"]["fn"] == 0
    assert ("brief" in report["strict"]["by_document_type"]) == (second_review == "empty")


def test_review_import_reports_filename_when_panel_result_is_not_an_object(tmp_path):
    job = panel_job_for_native_review()
    export = native_export(DOC, job)
    job["cache"]["job"]["result"] = []
    path = job_file(tmp_path, export["job_id"])
    path.write_text(json.dumps(job))

    with pytest.raises(ValueError, match=rf"{path.name}.*result.*object"):
        review_export_annotations(export, tmp_path / "jobs", {DOC.document_id: DOC}, HASH)


@pytest.mark.parametrize(
    "case",
    ["bare", "no-jobs", "missing-job", "unversioned", "older", "relabeled", "job-id",
     "text", "ontology", "span", "layer", "tag-id", "manual", "native", "multiple", "older-placement"],
)
def test_span_score_cli_checks_review_gold_provenance(tmp_path, monkeypatch, capsys, case):
    import run_span_score as cli

    doc = DOC.model_copy(update={"text": "counterclaim; claim"})
    stale = tag(start=7, end=12)
    correct = tag(start=14, end=19)
    panel_job = completed_panel_job(
        doc, [stale if case in {"unversioned", "older", "relabeled"} else correct],
        card, ontology_sha256=HASH, is_class=lambda _: True,
    )
    cache = panel_job["cache"]
    job = cache["job"]
    metadata = job["result"]["metadata"]
    marker = metadata["review_source"]
    if case == "unversioned":
        del marker["harness_version"]
    elif case in {"older", "relabeled"}:
        marker["harness_version"] = MIN_REVIEW_JOB_VERSION - 1
    elif case == "older-placement":
        marker["placement_version"] = metadata["placement_version"] = PLACEMENT_VERSION - 1
    elif case == "ontology":
        metadata["ontology_sha256"] = "b" * 64
    job.pop("id")
    marker["sha256"] = job_content_marker(job)["sha256"]
    cache["jobId"] = job["id"] = job_content_id(job)
    export = native_export(doc, panel_job)
    (row,) = export["tags"]
    if case == "job-id":
        job["id"] = str(uuid5(NAMESPACE_URL, "different job"))
    elif case == "relabeled":
        marker["harness_version"] = HARNESS_VERSION
    elif case == "span":
        row["span"] = {**row["span"], "start": 7, "end": 12}
    elif case == "layer":
        row["layer"] = "property"
    elif case == "tag-id":
        row["tag_id"] = str(uuid5(NAMESPACE_URL, "different tag"))
    elif case == "text":
        doc = doc.model_copy(update={"text": "counterclaim, claim"})

    def save(path, payload):
        path.write_text(json.dumps(payload))
        return str(path)

    jobs = tmp_path / "jobs"
    jobs.mkdir()
    if case != "missing-job":
        save(jobs / f"{export['job_id']}.json", panel_job)
    docs = [doc]
    predictions = [correct]
    gold_files = [
        save(
            tmp_path / "gold.json",
            [stale.model_dump(mode="json")] if case in {"bare", "manual"} else export,
        )
    ]
    if case == "multiple":
        second = doc.model_copy(update={"document_id": "other"})
        prediction = correct.model_copy(update={"document_id": second.document_id})
        second_job = completed_panel_job(
            second, [prediction], card, ontology_sha256=HASH, is_class=lambda _: True,
        )
        second_export = native_export(second, second_job)
        save(jobs / f"{second_export['job_id']}.json", second_job)
        docs.append(second)
        predictions.append(prediction)
        gold_files.append(save(tmp_path / "other-gold.json", second_export))
    argv = [
        "run_span_score",
        "--documents", save(tmp_path / "documents.json", [item.model_dump(mode="json") for item in docs]),
        "--predictions", save(tmp_path / "predictions.json", [item.model_dump(mode="json") for item in predictions]),
        "--gold", *gold_files,
        "--gold-mode", "manual" if case == "manual" else "review",
    ]
    if case not in {"bare", "no-jobs", "manual"}:
        argv.extend(["--panel-jobs", str(jobs)])
    monkeypatch.setattr(sys, "argv", argv)
    monkeypatch.setattr(cli, "load_snapshot", lambda _: (None, HASH))
    monkeypatch.setattr(cli, "has_definition", lambda *_: True)
    monkeypatch.setattr(cli, "immediate_neighbors", lambda *_: set())

    if case in {"manual", "native", "multiple", "older-placement"}:
        cli.main()
        report = json.loads(capsys.readouterr().out)
        assert report["gold_mode"] == ("manual" if case == "manual" else "review")
        assert report["strict"]["overall"]["tp"] == {
            "manual": 0, "native": 1, "multiple": 2, "older-placement": 1,
        }[case]
        assert report["strict"]["overall"]["fn"] == (case == "manual")
    else:
        with pytest.raises(SystemExit) as exc:
            cli.main()
        assert exc.value.code == 2
        captured = capsys.readouterr()
        expected = {
            "bare": "no original job ID",
            "no-jobs": "supply --panel-jobs",
            "missing-job": export["job_id"],
            "unversioned": "harness_version",
            "older": "harness_version",
            "relabeled": "panel job input changed",
            "job-id": "panel job input changed",
            "text": "panel job input changed",
            "ontology": "panel job input changed",
            "span": "does not match original panel tag",
            "layer": "does not match original panel tag",
            "tag-id": "does not match original panel tag",
        }
        assert expected[case] in captured.err
        assert not captured.out


@pytest.mark.parametrize(("version", "start"), [(None, 7), (0, 14)])
@pytest.mark.parametrize("import_dir", ["jobs", "superseded"])
def test_stale_archived_job_cannot_reenter_verdict_check(tmp_path, version, start, import_dir):
    doc = DOC.model_copy(update={"text": "counterclaim; claim"})
    stale = completed_panel_job(
        doc, [tag(start=start, end=start + 5)], card, ontology_sha256=HASH, is_class=lambda _: True,
    )
    marker = stale["cache"]["job"]["result"]["metadata"]["review_source"]
    if version is None:
        del marker["harness_version"]
    else:
        marker["harness_version"] = version
    cache = stale["cache"]
    saved = cache["job"]
    saved.pop("id")
    marker["sha256"] = job_content_marker(saved)["sha256"]
    cache["jobId"] = saved["id"] = job_content_id(saved)
    export = native_export(doc, stale)
    archived = tmp_path / "superseded"
    archived.mkdir()
    stale_path = archived / f"{export['job_id']}.json"
    stale_path.write_text(json.dumps(stale))
    jobs = tmp_path / "jobs"
    jobs.mkdir()
    fresh = completed_panel_job(
        doc,
        [tag(start=14, end=19).model_copy(update={"sources": ("second",)})],
        card,
        ontology_sha256=HASH,
        is_class=lambda _: True,
    )
    fresh_export = native_export(doc, fresh)
    (jobs / f"{fresh_export['job_id']}.json").write_text(json.dumps(fresh))
    documents = {doc.document_id: doc}

    with pytest.raises(ValueError, match=rf"{export['job_id']}.*superseded.*{fresh_export['job_id']}"):
        review_export_annotations(export, tmp_path / import_dir, documents, HASH)
    (loaded,) = review_export_annotations(fresh_export, tmp_path / import_dir, documents, HASH)
    assert loaded.sources == ("second",)
    assert json.loads(stale_path.read_text()) == stale


def test_review_export_started_in_archive_identifies_job_moved_during_lookup(tmp_path, monkeypatch):
    job = completed_panel_job(DOC, [tag()], card, ontology_sha256=HASH, is_class=lambda _: True)
    export = native_export(DOC, job)
    jobs, archived = tmp_path / "jobs", tmp_path / "superseded"
    jobs.mkdir()
    archived.mkdir()
    current = jobs / f"{export['job_id']}.json"
    destination = archived / current.name
    current.write_text(json.dumps(job))

    read_bytes = Path.read_bytes

    def read_while_archiving(path):
        if path == current:
            current.replace(destination)
        return read_bytes(path)

    monkeypatch.setattr(Path, "read_bytes", read_while_archiving)
    with pytest.raises(ValueError, match=rf"{export['job_id']}.*superseded.*no current job"):
        review_export_annotations(export, archived, {DOC.document_id: DOC}, HASH)
    assert destination.is_file()


@pytest.mark.parametrize("import_dir", ["jobs", "superseded", "panel-jobs"])
def test_review_export_waits_for_panel_writer_after_archive(tmp_path, import_dir):
    from run_panel_tag import _publish_job

    prior = completed_panel_job(DOC, [tag()], card, ontology_sha256=HASH, is_class=lambda _: True)
    replacement = completed_panel_job(
        DOC, [tag(agreed=True)], card, ontology_sha256=HASH, is_class=lambda _: True,
    )
    export = native_export(DOC, prior)
    _publish_job(tmp_path, DOC.document_id, prior)
    if import_dir == "panel-jobs":
        (tmp_path / import_dir).symlink_to("jobs", target_is_directory=True)
    candidate = tmp_path / "candidate.json"
    candidate.write_text(json.dumps(replacement))
    script = r"""
import json
import sys
from pathlib import Path

sys.path.insert(0, "eval")
from run_panel_tag import _publish_job

output, candidate = map(Path, sys.argv[1:])
replace = Path.replace

def pause_after_archive(path, destination):
    result = replace(path, destination)
    if destination.parent == output / "superseded":
        print("archived", flush=True)
        assert sys.stdin.readline() == "continue\n"
    return result

Path.replace = pause_after_archive
job = json.loads(candidate.read_bytes())
_publish_job(output, "motion", job)
"""
    entered = Event()

    def read():
        entered.set()
        return review_export_annotations(
            export, tmp_path / import_dir, {DOC.document_id: DOC}, HASH,
        )

    with (
        ThreadPoolExecutor(max_workers=1) as readers,
        subprocess.Popen(
            [sys.executable, "-c", script, str(tmp_path), str(candidate)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
        ) as writer,
    ):
        assert writer.stdin is not None and writer.stdout is not None
        try:
            assert select([writer.stdout], [], [], 5)[0], "writer never reached the archive rename"
            assert writer.stdout.readline() == "archived\n"
            assert not list((tmp_path / "jobs").glob("*.json"))
            assert (tmp_path / "superseded" / f"{export['job_id']}.json").exists()
            reading = readers.submit(read)
            assert entered.wait(timeout=5)
            with pytest.raises(TimeoutError):
                reading.result(timeout=0.25)
        finally:
            writer.communicate(input="continue\n", timeout=5)
        assert writer.returncode == 0
        with pytest.raises(ValueError, match=rf"{export['job_id']}.*superseded.*{replacement['cache']['jobId']}"):
            reading.result(timeout=5)


def test_verdict_check_cli_refuses_unbound_annotation_export(tmp_path, monkeypatch, capsys):
    import run_verdict_check as cli

    documents = tmp_path / "documents.json"
    documents.write_text(json.dumps([DOC.model_dump(mode="json")]))
    verdicts = tmp_path / "unbound-verdicts.json"
    verdicts.write_text(json.dumps([tag().model_dump(mode="json")]))
    ontology_file = tmp_path / "ontology.owl"
    ontology_file.touch()
    output = tmp_path / "output"
    monkeypatch.setattr(cli, "load_snapshot", lambda _: (None, HASH))
    monkeypatch.setattr(sys, "argv", [
        "run_verdict_check", "--documents", str(documents), "--verdicts", str(verdicts),
        "--panel-jobs", str(tmp_path / "jobs"), "--ontology", str(ontology_file),
        "--output", str(output), "--runner", "codex", "--model", "fake",
    ])
    monkeypatch.setattr(
        cli, "check_verdicts", lambda *args, **kwargs: pytest.fail("unbound verdicts reached checking"),
    )
    with pytest.raises(SystemExit) as error:
        cli.main()
    assert error.value.code == 2
    message = capsys.readouterr().err
    assert all(part in message for part in (verdicts.name, "--relocate", "re-export"))
    assert not output.exists()


def test_independent_questions_keep_job_id_when_provider_reverses_order(tmp_path):
    questions = [
        {"kind": "definition_conflict", "ids": ["v1"], "reason": "Check the first claim."},
        {"kind": "definition_conflict", "ids": ["v2"], "reason": "Check the second claim."},
    ]
    tags = [tag(), tag(start=15, end=20)]
    first = publish(tags, FakeRunner(questions), tmp_path / "first")
    reversed_report = publish(tags, FakeRunner(questions[::-1]), tmp_path / "reversed")
    assert first["job_ids"] == reversed_report["job_ids"]


def test_duplicate_questions_choose_a_reason_independent_of_provider_order(tmp_path):
    questions = [
        {"kind": "definition_conflict", "ids": ["v1"], "reason": "Check the claim."},
        {"kind": "definition_conflict", "ids": ["v1"], "reason": "Assess the definition."},
    ]
    first = publish([tag()], FakeRunner(questions), tmp_path / "first")
    reversed_report = publish([tag()], FakeRunner(questions[::-1]), tmp_path / "reversed")
    assert first == reversed_report
    assert [question["reason"] for question in first["questions"]] == ["Assess the definition."]


def test_overlapping_questions_keep_report_and_jobs_when_provider_reverses_order(tmp_path):
    questions = [
        {"kind": "definition_conflict", "ids": ["v1"], "reason": "Check the first claim."},
        {"kind": "inconsistent_phrase", "ids": ["v1", "v2"], "reason": "Compare the claims."},
    ]
    tags = [tag(), tag(concept="petition", start=15, end=20)]
    first = publish(tags, FakeRunner(questions), tmp_path / "first")
    reversed_report = publish(tags, FakeRunner(questions[::-1]), tmp_path / "reversed")
    assert first["job_ids"] == reversed_report["job_ids"]
    assert first == reversed_report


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
        assert result["metadata"]["verdict_review_keys"]
        body = deepcopy(cache["job"])
        del body["id"]
        del body["result"]["metadata"]["review_source"]["sha256"]
        digest = hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()
        assert job_id == str(uuid5(NAMESPACE_URL, f"folio/spanbench/{json.dumps(digest)}"))
        assert result["metadata"]["placement_version"] == PLACEMENT_VERSION
        return job_id, result["annotations"]

    omitted_id, omitted_annotations = publish_question(None, tmp_path / "omitted")
    explicit_id, explicit_annotations = publish_question("claim", tmp_path / "explicit")
    (omitted_row,) = omitted_annotations
    (explicit_row,) = explicit_annotations
    assert omitted_row["id"] != explicit_row["id"]
    assert {key: value for key, value in omitted_row.items() if key != "id"} == {
        key: value for key, value in explicit_row.items() if key != "id"
    }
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
    from folio_eval.verdict_check import review_export_annotations

    doc = DOC.model_copy(update={"text": "🙂 Claim"})
    original = tag(start=2, end=7)
    job = completed_panel_job(doc, [original], card, ontology_sha256=HASH, is_class=lambda _: True)
    native = job["cache"]["job"]
    job_id = native["id"]
    job_file(tmp_path, job_id).write_text(json.dumps(job))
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
        "job_content": native["result"]["metadata"]["review_source"],
        "tags": [
            {
                "job_id": job_id,
                "document_id": doc.document_id,
                "tag_id": row["id"],
                "span": span,
                "layer": "class",
                "final_concept_iri": "claim",
                "final_concept_label": "Claim",
                "reviewer_verdict": "confirmed",
                "original_record": {"primary": row["concepts"][0], "backups": []},
            }
        ],
    }
    (returned,) = review_export_annotations(export, tmp_path / "jobs", {doc.document_id: doc}, HASH)
    assert returned.key == original.key
    assert returned.final_concept == "claim"
    assert returned.quoted_text(doc) == "Claim"
    span["start"] = 1  # Inside the astral character.
    with pytest.raises(ValueError):
        review_export_annotations(export, tmp_path / "jobs", {doc.document_id: doc}, HASH)


@pytest.mark.parametrize("promote_class", [True, False])
def test_native_all_layer_review_imports_property_and_nullable_class_swaps(tmp_path, promote_class):
    from folio_eval.span_score import score_spans

    base = "https://example.org/"
    primary = None if promote_class else base + "person"
    backup = base + "person" if promote_class else None
    cls = tag(concept=base + "claim", action="unreviewed", agreed=True)
    prop = tag(concept=base + "filed", action="unreviewed").model_copy(update={
        "layer": "property",
        "rejected_candidates": (RejectedCandidate(concept=base + "submitted", reason="Preferred."),),
    })
    individual = tag(concept=base + "person", action="unreviewed").model_copy(update={
        "layer": "individual", "concept": primary,
        "rejected_candidates": (RejectedCandidate(concept=backup, reason="Alternative."),),
    })
    job = completed_panel_job(DOC, [cls, prop, individual], card, ontology_sha256=HASH, is_class=lambda _: True)
    export = native_export(DOC, job)
    result = job["cache"]["job"]["result"]
    for layer, collection in (("property", "properties"), ("individual", "individuals")):
        (row,) = result[collection]
        (chosen,) = row["alternates"]
        original = row if layer == "property" else next(iter(row["class_links"]), None)
        export["tags"].append({
            "job_id": export["job_id"], "document_id": DOC.document_id,
            "tag_id": row["id"], "span": row["span"], "layer": layer,
            "reviewer_verdict": "swapped",
            "final_concept_iri": chosen["folio_iri"] if chosen else None,
            "final_concept_label": chosen["folio_label"] if chosen else "No class",
            "original_record": {"primary": original, "backups": row["alternates"]},
        })
    job_file(tmp_path, export["job_id"]).write_text(json.dumps(job))
    args = (export, tmp_path / "jobs", {DOC.document_id: DOC}, HASH)
    reviewed = review_export_annotations(*args)
    assert [(row.layer, row.reviewer_verdict, row.final_concept) for row in reviewed] == [
        ("class", "confirmed", base + "claim"),
        ("property", "swapped", base + "submitted"),
        ("individual", "swapped", backup),
    ]
    assert [row.layer for row in review_export_annotations(*args, layers=["class"])] == ["class"]
    predictions = [row.model_copy(update={
        "concept": row.final_concept, "reviewer_verdict": "unreviewed", "final_concept": None,
    }) for row in reviewed]
    scores = score_spans(
        predictions, reviewed, [DOC], neighbors=lambda _: set(), has_definition=lambda _: False,
        gold_mode="review",
    )
    assert scores.strict.by_layer["individual"].tp == scores.lenient.by_layer["individual"].tp == 1
    assert scores.strict.by_layer["property"].tp == 1

    individual_row = export["tags"][-1]
    original = individual_row["original_record"]
    del original["primary"]
    with pytest.raises(ValueError, match=r"original_record\.primary"):
        review_export_annotations(*args)
    original["primary"] = None if primary is not None else original["backups"][0]
    with pytest.raises(ValueError, match="original_record does not match"):
        review_export_annotations(*args)


@pytest.mark.parametrize("entry_point", ["run_span_score", "run_verdict_check"])
def test_review_policy_groups_are_reported_and_never_combined(tmp_path, monkeypatch, capsys, entry_point):
    from importlib import import_module

    cli = import_module(entry_point)
    policy_digest = "b" * 64
    old = DOC.model_copy(update={"document_id": "legacy"})
    preview = DOC.model_copy(update={"document_id": "proposed"})
    docs = [old, preview]

    def save(name, payload):
        path = tmp_path / name
        path.write_text(json.dumps(payload))
        return str(path)

    reviews = []
    predictions = []
    for document in docs:
        original = tag().model_copy(update={"document_id": document.document_id})
        policy = {} if document == old else {
            "prompt_template": "v3", "prompt_template_sha256": "d" * 64,
            "policy_sha256": policy_digest, "policy_status": "proposed",
        }
        job = completed_panel_job(
            document, [original], card, ontology_sha256=HASH,
            is_class=lambda _: True, additional_metadata=policy, legacy_template=document == old,
        )
        reviewed = native_export(document, job)
        job_file(tmp_path, reviewed["job_id"]).write_text(json.dumps(job))
        reviews.append(save(f"{document.document_id}.json", reviewed))
        predictions.append(original.model_dump(mode="json"))

    argv = [
        entry_point, "--documents", save("documents.json", [doc.model_dump(mode="json") for doc in docs]),
        "--panel-jobs", str(tmp_path / "jobs"),
    ]
    jobs_checked = []
    if entry_point == "run_span_score":
        argv += ["--gold-mode", "review", "--predictions", save("predictions.json", predictions), "--gold"]
        monkeypatch.setattr(cli, "has_definition", lambda *_: True)
        monkeypatch.setattr(cli, "immediate_neighbors", lambda *_: set())

        def score(predictions, gold, *, documents, **kwargs):
            jobs_checked.append([doc.document_id for doc in documents])
            return score_spans(predictions, gold, documents=documents, **kwargs)

        monkeypatch.setattr(cli, "score_spans", score)
    else:
        ontology = tmp_path / "ontology.owl"
        ontology.touch()
        argv += [
            "--output", str(tmp_path / "verdicts"), "--runner", "codex", "--model", "fake",
            "--ontology", str(ontology), "--verdicts",
        ]

        def check(documents, verdicts, *_args, **_kwargs):
            jobs_checked.append([doc.document_id for doc in documents])
            assert {tag.document_id for tag in verdicts} == set(jobs_checked[-1])
            return ()

        monkeypatch.setattr(cli, "check_verdicts", check)
    monkeypatch.setattr(cli, "load_snapshot", lambda _: (None, HASH))

    monkeypatch.setattr(sys, "argv", [*argv, *reviews])
    with pytest.raises(SystemExit) as error:
        cli.main()
    assert error.value.code == 2
    message = capsys.readouterr().err
    assert all(part in message for part in ("--by-policy", "no policy", "legacy", "proposed", policy_digest))
    assert not jobs_checked

    monkeypatch.setattr(sys, "argv", [*argv, *reviews, "--by-policy", "--require-settled-policy"])
    with pytest.raises(SystemExit) as error:
        cli.main()
    assert error.value.code == 2
    assert "preview — not gold" in capsys.readouterr().err
    assert not jobs_checked

    monkeypatch.setattr(sys, "argv", [*argv, *reviews, "--by-policy"])
    cli.main()
    if entry_point == "run_span_score":
        report = json.loads(capsys.readouterr().out)
        assert "strict" not in report
        assert jobs_checked == [["legacy"]] * 3 + [["proposed"]] * 3
    else:
        report = json.loads((tmp_path / "verdicts" / "verdict-check.json").read_text())
        assert "questions" not in report
        assert jobs_checked == [["legacy"], ["proposed"]]
    legacy_group, preview_group = report["policy_groups"]
    assert legacy_group["policy"]["label"] == "no policy"
    assert legacy_group["policy"]["unknown_template_job_id"]
    assert legacy_group["documents"] == ["legacy"]
    assert preview_group["policy"]["label"] == "preview — not gold"
    assert preview_group["policy"]["policy_sha256"] == policy_digest
    assert preview_group["documents"] == ["proposed"]
    if entry_point == "run_span_score":
        for group in (legacy_group, preview_group):
            assert group["strict"]["overall"]["tp"] == 1
        for table in ("strict", "lenient"):
            assert preview_group[table]["label"] == "preview — not gold"
            assert preview_group[table]["by_gold_source"]["human_reviewed"]["label"] == "preview — not gold"
        monkeypatch.setattr(sys, "argv", [*argv, reviews[1], "--allow-unreviewed"])
        cli.main()
        preview_only = json.loads(capsys.readouterr().out)
        assert preview_only["policy"] == preview_group["policy"]
        assert "strict" not in preview_only and "lenient" not in preview_only
        assert preview_only["review_coverage"]["scored"] == 0
        assert preview_only["policy_groups"] == [preview_group]


def test_scorer_uses_collected_templates_before_excluding_documents(tmp_path, monkeypatch, capsys):
    import run_panel_tag as panel
    import run_span_score as scorer
    from test_eval_panel_tag import FakeRunner as PanelRunner

    def save(filename, payload):
        path = tmp_path / filename
        path.write_text(json.dumps(payload))
        return str(path)

    original = tag().model_copy(update={"reviewer_verdict": "unreviewed"})
    second = original.model_copy(update={"start": 6, "end": 12})
    main, proposed, edited, missing = (
        SpanDocument(document_id=name, document_type="motion", text="Claim Motion")
        for name in ("main", "proposed", "edited", "missing")
    )
    docs = [main, proposed, edited, missing]
    raw_tags = [
        {"layer": "class", "quote": quote, "before": before, "after": after,
         "concept": "claim", "confidence": 0.9, "reason": "A claim.", "rejected_candidates": []}
        for quote, before, after in [("Claim", "", " Motion"), ("Motion", "Claim ", "")]
    ]
    ontology = tmp_path / "ontology.owl"
    ontology.touch()
    output = tmp_path / "panel"
    monkeypatch.setattr(panel, "load_snapshot", lambda _: ({"claim": SimpleNamespace(iri="claim")}, HASH))
    monkeypatch.setattr(panel, "concept_card", lambda _, iri: card(iri))
    monkeypatch.setattr(panel, "has_definition", lambda *_: True)
    runners = [PanelRunner([]), PanelRunner([])]
    monkeypatch.setattr(panel, "LookupClaudeRunner", lambda _: runners[0])
    monkeypatch.setattr(panel, "LookupCodexRunner", lambda _: runners[1])
    panel_args = [
        "run_panel_tag", "--ontology", str(ontology), "--output", str(output),
        "--claude-model", "fake", "--codex-model", "fake",
    ]

    def collect(document, *args):
        monkeypatch.setattr(sys, "argv", [
            *panel_args, "--documents", save("collect.json", [document.model_dump(mode="json")]), *args,
        ])
        panel.main()
        report = json.loads((output / "panel-report.json").read_text())
        job_id = report["documents"][document.document_id]["job_id"]
        return native_export(document, json.loads((output / "jobs" / f"{job_id}.json").read_text()))

    with pytest.raises(SystemExit) as v1_error:
        collect(edited, "--prompt", str(panel.DEFAULT_TEMPLATE.with_name("prompt_template_v1.md")))
    assert v1_error.value.code == 2
    assert "offsets-based" in capsys.readouterr().err
    assert not output.exists()
    assert all(not runner.prompts for runner in runners)

    runners[:] = [PanelRunner(raw_tags), PanelRunner(raw_tags)]
    resolved = collect(main)
    for row in resolved["tags"]:
        if row["span"]["text"] == "Motion":
            row["reviewer_verdict"] = "unreviewed"
    collect(missing)

    runners[:] = [PanelRunner(raw_tags[:1]), PanelRunner([])]
    pending = collect(
        proposed, "--prompt", str(panel.DEFAULT_TEMPLATE.with_name("prompt_template_v3.md")),
        "--allow-proposed-policy",
    )
    pending["tags"][0]["reviewer_verdict"] = "unreviewed"
    alternate = tmp_path / "alternate.md"
    alternate.write_text(panel.DEFAULT_TEMPLATE.read_text().replace("independently", "separately", 1))
    runners[:] = [PanelRunner([]), PanelRunner([])]
    empty = collect(edited, "--prompt", str(alternate))
    assert resolved["job_content"]["prompt_template"] == empty["job_content"]["prompt_template"] == "v2"
    assert resolved["job_content"]["prompt_template_sha256"] != empty["job_content"]["prompt_template_sha256"]
    assert empty["tags"] == []

    predictions = [
        row.model_copy(update={"document_id": document.document_id}).model_dump(mode="json")
        for document in docs for row in (original, second)
    ]
    resolved_path, pending_path, edited_path = (
        save(f"{export['document_id']}.json", export) for export in (resolved, pending, empty)
    )
    score_args = [
        "run_span_score", "--gold-mode", "review", "--panel-jobs", str(output / "jobs"),
        "--documents", save("documents.json", [doc.model_dump(mode="json") for doc in docs]),
        "--predictions", save("predictions.json", predictions), "--allow-unreviewed",
        "--require-human-reviewed", "--gold",
    ]
    monkeypatch.setattr(scorer, "load_snapshot", lambda _: (None, HASH))
    monkeypatch.setattr(scorer, "has_definition", lambda *_: True)
    monkeypatch.setattr(scorer, "immediate_neighbors", lambda *_: set())
    score_calls = []

    def score(predictions, gold, *, documents, **kwargs):
        score_calls.append(([doc.document_id for doc in documents], [tag.text for tag in gold]))
        return score_spans(predictions, gold, documents=documents, **kwargs)

    monkeypatch.setattr(scorer, "score_spans", score)

    def run(*args):
        monkeypatch.setattr(sys, "argv", [*score_args, *args])
        scorer.main()
        return json.loads(capsys.readouterr().out)

    for paths, message in [
        ([resolved_path, edited_path], "--by-policy"),
        ([resolved_path, pending_path], "--by-policy"),
        ([resolved_path, pending_path, "--by-policy", "--require-settled-policy"], "--require-settled-policy"),
        ([pending_path, "--require-settled-policy"], "--require-settled-policy"),
    ]:
        with pytest.raises(SystemExit) as error:
            run(*paths)
        assert error.value.code == 2
        assert message in capsys.readouterr().err
        assert score_calls == []

    only_pending = run(pending_path)
    (group,) = only_pending["policy_groups"]
    assert group["policy"]["policy_status"] == "proposed"
    assert group["review_coverage"] == {"scored": 0, "excluded_incomplete": 0, "excluded_unresolved": 1}
    for part in (only_pending, group):
        assert {"strict", "lenient", "passage_strict"}.isdisjoint(part)
        assert part["policy"]
    assert score_calls == []

    report = run(resolved_path, pending_path, edited_path, "--by-policy")
    assert report["unreviewed_documents"] == ["missing"]
    assert report["unresolved_documents"] == {"proposed": 1}
    assert report["review_coverage"] == {"scored": 2, "excluded_incomplete": 1, "excluded_unresolved": 1}
    assert sorted(score_calls) == sorted(
        [(["main"], ["Claim"]), (["main"], ["Claim"]), (["main"], [])] + [(["edited"], [])] * 3
    )
    groups = {group["documents"][0]: group for group in report["policy_groups"]}
    assert groups["main"]["strict"]["overall"]["tp"] == 1
    assert groups["main"]["strict"]["overall"]["fp"] == 1
    assert groups["main"]["review_coverage"]["excluded_incomplete"] == 1
    assert groups["edited"]["strict"]["overall"]["fp"] == 2
    assert {"strict", "lenient", "passage_strict"}.isdisjoint(groups["proposed"])
    assert groups["proposed"]["review_coverage"] == group["review_coverage"]


def test_jobs_without_a_template_digest_each_get_their_own_policy_group(tmp_path):
    from folio_eval.verdict_check import group_review_snapshots, load_review_snapshots

    docs = [DOC, DOC.model_copy(update={"document_id": "other"})]
    paths = []
    for doc in docs:
        job = completed_panel_job(doc, [], card, ontology_sha256=HASH, is_class=lambda _: True,
                                  legacy_template=True, additional_metadata={"prompt_template": "v2"})
        export = native_export(doc, job)
        job_file(tmp_path, export["job_id"]).write_text(json.dumps(job))
        path = tmp_path / f"{doc.document_id}.json"
        path.write_text(json.dumps(export))
        paths.append(path)
    snapshots = load_review_snapshots(paths, tmp_path / "jobs", {doc.document_id: doc for doc in docs}, HASH)
    with pytest.raises(ValueError, match="unknown template"):
        group_review_snapshots(snapshots, by_policy=False, require_settled_policy=False)
    groups = group_review_snapshots(snapshots, by_policy=True, require_settled_policy=False)
    assert len(groups) == 2
    for policy, group in groups.items():
        (doc_id,) = group
        saved = json.loads((tmp_path / f"{doc_id}.json").read_text())
        assert policy.header()["unknown_template_job_id"] == saved["job_id"]


def test_review_policy_identity_uses_digests_and_status():
    from folio_eval.verdict_check import ReviewPolicy

    marker = {
        "prompt_template": "v3", "prompt_template_sha256": "a" * 64,
        "policy_sha256": "b" * 64, "policy_status": "approved",
    }
    policy = ReviewPolicy.from_marker(marker, "first")
    assert policy == ReviewPolicy.from_marker({**marker, "prompt_template": "v4"}, "second")
    for change in (
        {"prompt_template_sha256": "c" * 64}, {"policy_sha256": "d" * 64}, {"policy_status": "proposed"},
    ):
        assert policy != ReviewPolicy.from_marker({**marker, **change}, "second")


@pytest.mark.parametrize("policy_sha256", [None, "b" * 64], ids=["v2", "v3"])
def test_harness_v3_jobs_remain_readable_without_inferred_approval(tmp_path, monkeypatch, policy_sha256):
    from folio_eval import enrich_job_export
    from folio_eval.verdict_check import ReviewPolicy, load_review_snapshots

    monkeypatch.setattr(enrich_job_export, "HARNESS_VERSION", 3)
    metadata = {"policy_sha256": policy_sha256} if policy_sha256 else {}
    job = completed_panel_job(
        DOC, [tag()], card, ontology_sha256=HASH, is_class=lambda _: True,
        additional_metadata=metadata, legacy_template=True,
    )
    export = native_export(DOC, job)
    job_file(tmp_path, export["job_id"]).write_text(json.dumps(job))
    review = tmp_path / "review.json"
    review.write_text(json.dumps(export))

    snapshot = load_review_snapshots([review], tmp_path / "jobs", {DOC.document_id: DOC}, HASH)[DOC.document_id]
    assert snapshot.annotations[0].reviewer_verdict == "confirmed"
    assert not snapshot.gold_eligible(ReviewPolicy("v3", policy_sha256, "approved"))
    assert snapshot.policy.unknown_template_job_id == export["job_id"]
    assert snapshot.policy.prompt_template is None
    assert snapshot.policy.prompt_template_sha256 is None
    if policy_sha256:
        assert snapshot.policy.policy_sha256 == policy_sha256
        assert snapshot.policy.policy_status == "proposed"
        assert not snapshot.gold_eligible(snapshot.policy)
    else:
        assert snapshot.policy.policy_sha256 is snapshot.policy.policy_status is None
        assert snapshot.gold_eligible(snapshot.policy)
