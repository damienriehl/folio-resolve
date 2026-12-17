import json

import pytest
from folio_eval.concept_card import ConceptCard
from folio_eval.enrich_job_export import enrich_job
from folio_eval.span_schema import SpanAnnotation, SpanDocument


@pytest.fixture
def panel_output(tmp_path):
    jobs = tmp_path / "jobs"
    jobs.mkdir()
    archive = tmp_path / "superseded"
    archive.mkdir()

    def card(iri):
        return ConceptCard(iri, iri.title(), None, (), None, (), (), (), ())

    def save(directory, document_id, words, rows):
        doc = SpanDocument(document_id=document_id, document_type="brief", text=" ".join(["word"] * words))
        tags = [
            SpanAnnotation(
                document_id=document_id, start=0, end=4, layer=layer, concept=f"concept{index}",
                confidence=0.9, review_priority=priority,
            )
            for index, (layer, priority) in enumerate(rows)
        ]
        job = enrich_job(doc, tags, card, ontology_sha256="a" * 64, is_class=lambda _: True)
        (directory / f"{job['cache']['jobId']}.json").write_text(json.dumps(job))

    mixed = [("class", "agreement"), ("class", "disagreement"), ("property", "single_source"),
             ("individual", "disagreement")]
    save(jobs, "z-tied", 10, mixed)
    save(jobs, "a-tied", 20, mixed * 2)
    save(jobs, "longer", 50, mixed * 3)
    save(jobs, "agreed-only", 20, [("class", "agreement")])
    save(jobs, "empty", 0, [])
    save(archive, "a-tied", 4, mixed)
    save(archive, "archived-only", 4, mixed)
    return tmp_path


def test_review_plan_ranks_by_density_and_caps_final_document(panel_output, monkeypatch, capsys):
    import sys

    import run_review_plan as cli

    monkeypatch.setattr(sys, "argv", ["run_review_plan", "--panel-output", str(panel_output), "--budget", "7"])
    cli.main()
    captured = capsys.readouterr()
    report = json.loads(captured.out)
    documents = report["documents"]
    assert list(documents) == ["a-tied", "agreed-only", "empty", "longer", "z-tied"]
    row = documents["a-tied"]
    assert row["word_count"] == 20
    assert row["tags_per_100_words"] == {"class": 20, "property": 10, "individual": 10}
    assert row["tag_counts"] == {"agreed": 2, "single_source": 2, "disagreement": 4}
    assert row["disagreement_share"] == 0.5
    assert documents["empty"]["disagreement_share"] == 0
    assert documents["empty"]["tags_per_100_words"] == {"class": 0, "property": 0, "individual": 0}
    assert report["budget"] == 7
    assert report["review_queue"] == [
        {"document_id": "a-tied", "priority_tags_per_100_words": 30, "decisions": 6, "running_total": 6},
        {"document_id": "z-tied", "priority_tags_per_100_words": 30, "decisions": 1, "running_total": 7},
    ]
    assert "| a-tied | 20 | 20.00 | 10.00 | 10.00 | 2 | 2 | 4 | 50.0% |" in captured.err
    assert "| z-tied | 30.00 | 1 | 7 |" in captured.err
    cli.main()
    assert capsys.readouterr() == captured


def test_review_plan_default_and_zero_budget(panel_output, monkeypatch, capsys):
    import sys

    import run_review_plan as cli

    argv = ["run_review_plan", "--panel-output", str(panel_output)]
    monkeypatch.setattr(sys, "argv", argv)
    cli.main()
    report = json.loads(capsys.readouterr().out)
    assert report["budget"] == 180
    assert [row["document_id"] for row in report["review_queue"]] == ["a-tied", "z-tied", "longer"]
    assert [row["running_total"] for row in report["review_queue"]] == [6, 9, 18]

    argv.extend(["--budget", "0"])
    cli.main()
    zero_budget = json.loads(capsys.readouterr().out)
    assert zero_budget["budget"] == 0
    assert zero_budget["documents"] == report["documents"]
    assert zero_budget["review_queue"] == []
