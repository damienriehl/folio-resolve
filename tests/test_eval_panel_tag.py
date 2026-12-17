import json

import pytest
from folio_eval.panel_tag import collect_panel, parse_panel_reply
from folio_eval.span_schema import SpanDocument
from folio_eval.verifier_collect import RunnerReply

TEMPLATE = "Independently tag this document. {document_json}"
HASH = "a" * 64
TAG = {
    "start": 0,
    "end": 5,
    "text": "Claim",
    "layer": "class",
    "concept": "class-1",
    "confidence": 0.83,
    "reason": "This heading describes a claim.",
    "rejected_candidates": [],
}


def document(number=0, text="Claim title"):
    return SpanDocument(document_id=f"doc-{number}", document_type="motion", text=text)


def concept_exists(concept, layer):
    return (concept, layer) == ("class-1", "class")


class FakeRunner:
    def __init__(self, tag=TAG, stop_after=None):
        self.tag = tag
        self.stop_after = stop_after
        self.prompts = []

    def __call__(self, prompt, cwd):
        assert cwd.is_dir()
        if len(self.prompts) == self.stop_after:
            raise InterruptedError
        self.prompts.append(prompt)
        tags = self.tag if isinstance(self.tag, list) else [self.tag]
        return RunnerReply(json.dumps({"tags": tags}))


def collect(documents, first, second, output):
    return list(
        collect_panel(
            documents,
            {"first": first, "second": second},
            template=TEMPLATE,
            cwd=output.parent,
            checkpoint_dir=output,
            ontology_sha256=HASH,
            concept_exists=concept_exists,
        )
    )


def test_quote_mismatch_rejects_reply_logs_and_continues(tmp_path, caplog):
    panel = collect(
        [document(text="Other title"), document(1)], FakeRunner(), FakeRunner(), tmp_path / "out"
    )
    assert panel[0].replies["first"].error == "span_text_mismatch"
    assert panel[0].replies["first"].tags == ()
    assert "span_text_mismatch" in caplog.text
    assert len(panel[1].replies["first"].tags) == 1


def test_unknown_concept_is_dropped_and_counted():
    missing = {**TAG, "concept": "missing"}
    wrong_layer = {**TAG, "layer": "property"}
    reply = RunnerReply(json.dumps({"tags": [TAG, missing, wrong_layer]}))
    result = parse_panel_reply(reply, document(), "first", concept_exists)
    assert result.unknown_concepts == 2
    assert [tag.concept for tag in result.tags] == ["class-1"]


def test_resume_from_fourth_document_matches_uninterrupted_run(tmp_path):
    cohort = [document(i) for i in range(5)]
    first, second = FakeRunner(stop_after=3), FakeRunner()
    with pytest.raises(InterruptedError):
        collect(cohort, first, second, tmp_path / "resumed")
    resumed = FakeRunner()
    actual = collect(cohort, resumed, second, tmp_path / "resumed")
    expected = collect(cohort, FakeRunner(), FakeRunner(), tmp_path / "fresh")
    assert actual == expected
    assert len(resumed.prompts) == 2
    assert "doc-3" in resumed.prompts[0]
    assert sorted(p.read_bytes() for p in (tmp_path / "resumed").iterdir()) == sorted(
        p.read_bytes() for p in (tmp_path / "fresh").iterdir()
    )
    with pytest.raises(ValueError, match="checkpoint input changed"):
        collect([document(text="Claim changed")], FakeRunner(), FakeRunner(), tmp_path / "resumed")


def test_prompts_are_blind_to_other_model_outputs(tmp_path):
    first = FakeRunner({**TAG, "reason": "private reasoning first"})
    second = FakeRunner({**TAG, "reason": "private reasoning second"})
    collect([document()], first, second, tmp_path / "out")
    assert first.prompts == second.prompts
    assert "doc-0" in first.prompts[0]
    assert "private reasoning" not in first.prompts[0]


@pytest.fixture
def ontology_file(tmp_path):
    ontology = tmp_path / "ontology.owl"
    ontology.write_text(
        """<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"
      xmlns:owl="http://www.w3.org/2002/07/owl#" xmlns:rdfs="http://www.w3.org/2000/01/rdf-schema#"
      xmlns:skos="http://www.w3.org/2004/02/skos/core#">
      <owl:Class rdf:about="https://folio.openlegalstandard.org/Rclaim">
        <rdfs:label>Claim</rdfs:label><skos:definition>A legal claim.</skos:definition>
      </owl:Class>
      <owl:Class rdf:about="https://folio.openlegalstandard.org/Rplea">
        <rdfs:label>Plea</rdfs:label>
        <rdfs:subClassOf rdf:resource="https://folio.openlegalstandard.org/Rclaim"/>
      </owl:Class>
      <owl:ObjectProperty rdf:about="https://folio.openlegalstandard.org/Rasserted">
        <rdfs:label>asserted</rdfs:label>
      </owl:ObjectProperty>
    </rdf:RDF>""",
        encoding="utf-8",
    )
    return ontology


def test_read_only_lookup_command_supports_all_operations(ontology_file, tmp_path):
    import subprocess

    from folio_eval.panel_tag import lookup_workspace

    root = "https://folio.openlegalstandard.org/"
    with lookup_workspace(ontology_file, tmp_path / "lookups") as cwd:
        assert cwd.stat().st_mode & 0o222 == 0
        assert (cwd / "FOLIO.owl").stat().st_mode & 0o222 == 0
        assert sorted(p.name for p in cwd.iterdir()) == ["FOLIO.owl", "folio-lookup"]
        for operation, value, expected in (
            ("search", "asserted", "Rasserted"),
            ("card", root + "Rclaim", "Rclaim"),
            ("parents", root + "Rplea", "Rclaim"),
            ("children", root + "Rclaim", "Rplea"),
        ):
            data = json.loads(
                subprocess.check_output(["./folio-lookup", operation, value], cwd=cwd)
            )
            assert root + expected in {entry["iri"] for entry in data["concepts"]}
            assert all("Preferred label:" in entry["card"] for entry in data["concepts"])


def test_runner_adapters_expose_lookup_and_extract_final_reply(monkeypatch, tmp_path):
    from folio_eval import panel_tag

    def fake_cli(argv, prompt, cwd, timeout):
        assert cwd == tmp_path and prompt == "panel prompt" and timeout > 0
        if argv[0] == "claude":
            assert "Bash(./folio-lookup *)" in argv
            assert "dontAsk" in argv
            return json.dumps({"is_error": False, "result": '{"tags":[]}'})
        assert "read-only" in argv and "--ignore-user-config" in argv
        return "\n".join(
            json.dumps(event)
            for event in (
                {"type": "item.completed", "item": {"type": "command_execution"}},
                {
                    "type": "item.completed",
                    "item": {"type": "agent_message", "text": '{"tags":[]}'},
                },
                {"type": "turn.completed"},
            )
        )

    monkeypatch.setattr(panel_tag, "_run_cli", fake_cli)
    for runner in (panel_tag.LookupClaudeRunner("fake"), panel_tag.LookupCodexRunner("fake")):
        assert json.loads(runner("panel prompt", tmp_path).events) == {"tags": []}


def test_fake_panel_end_to_end_writes_jobs_and_definition_split(ontology_file, tmp_path):
    from run_panel_tag import run_panel

    root = "https://folio.openlegalstandard.org/"
    voted = [
        {**TAG, "concept": root + "Rclaim"},
        {**TAG, "concept": root + "Rclaim", "layer": "individual"},
        {
            **TAG,
            "concept": root + "Rasserted",
            "layer": "property",
            "start": 6,
            "end": 14,
            "text": "asserted",
        },
    ]
    out = tmp_path / "output"
    run_panel(
        [document(text="Claim asserted")],
        {"a": FakeRunner(voted), "b": FakeRunner(voted)},
        ontology=ontology_file,
        template=TEMPLATE,
        output=out,
        model_identities={"a": "fake", "b": "fake"},
        passage_gold={"doc-0": {root + "Rclaim", root + "Rplea"}},
    )
    (job_file,) = (out / "jobs").glob("*.json")
    job = json.loads(job_file.read_text())["cache"]["job"]
    assert job["status"] == "completed"
    assert job["result"]["annotations"][0]["concepts"][0]["sources"] == ["a", "b"]
    report = json.loads((out / "panel-report.json").read_text())
    assert report["agreement"]["f1"] == 1.0
    assert report["agreement"]["tp"] == 3
    assert report["passage_strict"]["merged"]["overall"]["fn"] == 1
    assert report["passage_strict"]["merged"]["by_definition"]["no_definition"]["fn"] == 1


def test_failed_quote_retries_only_failed_source_and_excludes_incomplete_pair(
    ontology_file, tmp_path
):
    from run_panel_tag import run_panel

    claim = "https://folio.openlegalstandard.org/Rclaim"
    voted = {**TAG, "concept": claim}
    output = tmp_path / "out"
    documents = [document(text="Claim"), document(1, "Claim")]
    good = FakeRunner(voted)

    def run(peer):
        run_panel(
            documents,
            {"a": good, "b": peer},
            ontology=ontology_file,
            template=TEMPLATE,
            output=output,
            model_identities={"a": "fake", "b": "fake"},
            passage_gold={"doc-0": {claim}, "doc-1": {claim}},
        )
        return json.loads((output / "panel-report.json").read_text())

    def failed_first(prompt, cwd):
        return FakeRunner({**voted, "text": "Other"} if "doc-0" in prompt else voted)(prompt, cwd)

    report = run(failed_first)
    assert report["agreement"]["tp"] == 1
    assert report["agreement"]["fp"] == report["agreement"]["fn"] == 0
    assert report["documents"]["doc-0"]["agreement"] is None
    assert report["documents"]["doc-0"]["replies"]["b"]["error"] == "span_text_mismatch"
    assert report["coverage"] == {"complete": 1, "total": 2}
    for metrics in [
        *report["passage_strict"]["models"].values(),
        report["passage_strict"]["merged"],
    ]:
        assert (metrics["overall"]["tp"], metrics["overall"]["fn"]) == (1, 0)

    corrected = FakeRunner(voted)
    resumed = run(corrected)
    assert len(good.prompts) == 2
    assert len(corrected.prompts) == 1 and "doc-0" in corrected.prompts[0]
    assert resumed["coverage"] == {"complete": 2, "total": 2}
    assert resumed["agreement"]["tp"] == 2


def test_success_is_checkpointed_before_the_other_runner_is_interrupted(tmp_path):
    first = FakeRunner()
    docs = [document()]
    output = tmp_path / "out"
    with pytest.raises(InterruptedError):
        collect(docs, first, FakeRunner(stop_after=0), output)
    replacement = FakeRunner()
    (resumed,) = collect(docs, first, replacement, output)
    assert len(first.prompts) == len(replacement.prompts) == 1
    assert all(reply.error is None for reply in resumed.replies.values())
