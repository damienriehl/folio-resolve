import json

import pytest
from folio_eval.concept_card import ConceptCard
from folio_eval.enrich_job_export import enrich_job
from folio_eval.span_schema import SpanAnnotation, SpanDocument


def save_job(directory, document_id, words, rows, *, name=None, document_type="brief", **metadata):
    doc = SpanDocument(document_id=document_id, document_type=document_type, text=" ".join(["word"] * words))
    tags = [
        SpanAnnotation(
            document_id=document_id, start=0, end=4, layer=layer, concept=f"concept{index}",
            confidence=0.9, review_priority=priority,
        )
        for index, (layer, priority) in enumerate(rows)
    ]
    job = enrich_job(
        doc, tags, lambda iri: ConceptCard(iri, iri.title(), None, (), None, (), (), (), ()),
        ontology_sha256="a" * 64, is_class=lambda _: True, additional_metadata=metadata,
    )
    (directory / f"{name or job['cache']['jobId']}.json").write_text(json.dumps(job))


@pytest.fixture
def panel_output(tmp_path):
    jobs = tmp_path / "jobs"
    jobs.mkdir()
    archive = tmp_path / "superseded"
    archive.mkdir()

    def save(directory, document_id, words, rows, *, name=None):
        save_job(directory, document_id, words, rows, name=name, reply_completion={"a": True, "b": True})

    mixed = [("class", "agreement"), ("class", "disagreement"), ("property", "single_source"),
             ("individual", "disagreement")]
    save(jobs, "z-tied", 10, mixed, name="01")
    save(jobs, "a-tied", 20, mixed * 2, name="02")
    save(jobs, "longer", 50, mixed * 3)
    save(jobs, "agreed-only", 20, [("class", "agreement")])
    save(jobs, "empty", 0, [])
    save(archive, "a-tied", 4, mixed)
    save(archive, "archived-only", 4, mixed)
    return tmp_path


def test_review_plan_ranks_by_density_and_caps_final_document(panel_output, monkeypatch, capsys):
    import sys

    import run_review_plan as cli

    monkeypatch.setattr(sys, "argv", ["run_review_plan", "--panel-output", str(panel_output), "--budget", "7",
                                    "--max-share", "1"])
    cli.main()
    captured = capsys.readouterr()
    report = json.loads(captured.out)
    documents = report["documents"]
    assert list(documents) == ["a-tied", "agreed-only", "empty", "longer", "z-tied"]
    row = documents["a-tied"]
    assert row["word_count"] == 20
    assert row["tags_per_100_words"] == {"class": 20, "property": 10, "individual": 10}
    assert row["tag_counts"] == {"agreed": 2, "single_source": 2, "disagreement": 4}
    assert row["tag_counts_by_layer"] == {
        "class": {"agreed": 2, "single_source": 0, "disagreement": 2},
        "property": {"agreed": 0, "single_source": 2, "disagreement": 0},
        "individual": {"agreed": 0, "single_source": 0, "disagreement": 2},
    }
    assert "| a-tied | property | 0 | 2 | 0 |" in captured.err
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


def test_review_plan_excludes_incomplete_jobs_with_matching_tag_counts(tmp_path, monkeypatch, capsys):
    import sys

    import run_review_plan as cli

    jobs = tmp_path / "jobs"
    jobs.mkdir()
    one_tag = [("class", "single_source")]
    save_job(jobs, "failed-one", 1, one_tag, reply_completion={"a": True, "b": False})
    save_job(jobs, "success-one", 2, one_tag, reply_completion={"a": True, "b": True})
    save_job(jobs, "failed-two", 1, [], reply_completion={"a": False, "b": False})
    save_job(jobs, "success-zero", 1, [], reply_completion={"a": True, "b": True})
    save_job(jobs, "missing-one", 1, one_tag, reply_completion={"a": True, "b": None})
    save_job(jobs, "unknown", 1, one_tag)

    monkeypatch.setattr(sys, "argv", ["run_review_plan", "--panel-output", str(tmp_path), "--budget", "1",
                                    "--max-share", "1"])
    cli.main()
    captured = capsys.readouterr()
    report = json.loads(captured.out)
    docs = report["documents"]
    assert docs["failed-one"]["tag_counts"] == docs["success-one"]["tag_counts"]
    assert docs["failed-two"]["tag_counts"] == docs["success-zero"]["tag_counts"]
    assert docs["failed-one"]["reply_completion"] == {"a": True, "b": False}
    assert docs["failed-two"]["reply_completion"] == {"a": False, "b": False}
    assert docs["success-zero"]["reply_completion"] == {"a": True, "b": True}
    assert docs["missing-one"]["reply_completion"] == {"a": True, "b": None}
    assert docs["unknown"]["reply_completion"] == {}
    assert report["incomplete"] == ["failed-one", "failed-two", "missing-one", "unknown"]
    assert [row["document_id"] for row in report["review_queue"]] == ["success-one"]
    assert "Incomplete" in captured.err and "b: missing" in captured.err


def test_review_plan_refuses_verdict_check_jobs_before_reading_tags(tmp_path):
    from run_review_plan import build_review_plan

    jobs = tmp_path / "jobs"
    jobs.mkdir()
    save_job(jobs, "checked", 1, [("class", None)], name="checked", questioned_verdicts=[])
    with pytest.raises(ValueError, match=r"checked\.json.*verdict-check job.*original panel job"):
        build_review_plan(tmp_path, budget=7)


def test_review_plan_default_family_share_counts_sections_together(tmp_path):
    from run_review_plan import build_review_plan

    jobs = tmp_path / "jobs"
    jobs.mkdir()
    successful = {"a": True, "b": True}
    row = [("class", "single_source")]
    save_job(jobs, "contract-preamble-A", 1, row * 4, family="signed_agreement", reply_completion=successful)
    save_job(jobs, "schedule-B", 2, row * 6, family="signed_agreement", reply_completion=successful)
    save_job(jobs, "contract-preamble-C", 3, row * 8, reply_completion=successful)
    save_job(jobs, "contract-schedule-D", 4, row * 8, reply_completion=successful)

    report = build_review_plan(tmp_path, budget=20)
    assert report["max_share"] == 0.35
    assert [(row["document_id"], row["decisions"]) for row in report["review_queue"]] == [
        ("contract-preamble-A", 4), ("schedule-B", 3), ("contract-preamble-C", 7), ("contract-schedule-D", 6),
    ]


def test_review_plan_reserves_required_types_without_changing_family_caps(tmp_path, monkeypatch, capsys):
    import sys

    import run_review_plan as cli

    jobs = tmp_path / "jobs"
    jobs.mkdir()
    successful = {"a": True, "b": True}
    row = [("class", "single_source")]
    save_job(jobs, "dense", 1, row * 3, family="shared", reply_completion=successful)
    save_job(jobs, "alternate-brief", 4, row, reply_completion=successful)
    save_job(jobs, "only-motion", 6, row, document_type="motion", family="shared", reply_completion=successful)
    save_job(jobs, "other", 2, row * 2, document_type="order", reply_completion=successful)
    monkeypatch.setattr(sys, "argv", ["run_review_plan", "--panel-output", str(tmp_path), "--budget", "3",
                                    "--max-share", "0.34", "--require-types", "brief", "motion", "missing"])
    cli.main()
    captured = capsys.readouterr()
    report = json.loads(captured.out)
    assert report["unmet_required_types"] == ["missing"]
    assert [(row["document_id"], row["decisions"], row["running_total"]) for row in report["review_queue"]] == [
        ("other", 1, 1), ("alternate-brief", 1, 2), ("only-motion", 1, 3),
    ]
    cli.main()
    assert capsys.readouterr() == captured


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        (["--budget", "2", "--max-share", "1", "--require-types", "motion", "--require-types", "order"],
         {"motion": 1, "order": 1}),
        (["--budget", "10", "--max-share", "0.29999999999999999"],
         {"dense": 2, "motion": 1, "order": 1}),
    ],
    ids=["repeat-required-types", "exact-decimal-share"],
)
def test_review_plan_cli_preserves_budget_inputs(tmp_path, monkeypatch, capsys, args, expected):
    import sys

    import run_review_plan as cli

    jobs = tmp_path / "jobs"
    jobs.mkdir()
    row = [("class", "single_source")]
    for kind, words, count in (("dense", 1, 4), ("motion", 2, 1), ("order", 3, 1)):
        save_job(jobs, kind, words, row * count, document_type=kind, reply_completion={"a": True})
    monkeypatch.setattr(sys, "argv", ["run_review_plan", "--panel-output", str(tmp_path), *args])
    cli.main()
    report = json.loads(capsys.readouterr().out)
    assert {row["document_id"]: row["decisions"] for row in report["review_queue"]} == expected
    assert report["unmet_required_types"] == []
