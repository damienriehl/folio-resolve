import hashlib
import json
import random
import re
import subprocess
import sys
from importlib.util import find_spec
from pathlib import Path

import pytest
from folio_eval.harness_version import HARNESS_VERSION
from folio_eval.panel_tag import (
    CollectedReply,
    CollectionEvidence,
    NonErrorResult,
    collect_panel,
    parse_panel_reply,
)
from folio_eval.span_schema import SpanDocument
from folio_eval.verifier_collect import RunnerReply

TEMPLATE = "Independently tag this document. {document_json}"
HASH = "a" * 64
TAG = {
    "quote": "Claim",
    "before": "",
    "after": "",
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


def collected_reply(raw):
    return CollectedReply(
        raw,
        CollectionEvidence(
            harness_version=HARNESS_VERSION,
            completion=NonErrorResult(is_error=False, answer_sha256=hashlib.sha256(raw.encode()).hexdigest()),
        ),
    )


def single_object_runner(run):
    run.collection_kind = "single_object"
    return run


class FakeRunner:
    collection_kind = "single_object"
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
        return collected_reply(json.dumps({"tags": tags}))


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


def test_unlocatable_tag_drops_individually_logs_and_continues(tmp_path, caplog):
    first = FakeRunner([TAG, {**TAG, "quote": "Other"}])
    panel = collect([document(), document(1)], first, FakeRunner(), tmp_path / "out")
    reply = panel[0].replies["first"]
    assert reply.succeeded
    assert reply.tags_returned == 2
    assert reply.dropped_unlocatable == 1
    assert [tag.text for tag in reply.tags] == ["Claim"]
    assert "unlocatable" in caplog.text
    assert len(panel[1].replies["first"].tags) == 1


@pytest.mark.parametrize(
    ("text", "quote", "before", "after", "expected"),
    [
        ("A force\n\tclaim", "force claim", "", "", (2, 14, "force\n\tclaim")),
        (
            "Claim here. Other\nClaim there. Claim here.",
            "Claim",
            "Other ",
            " there.",
            (18, 23, "Claim"),
        ),
        ("🙂 Claim", "Claim", "", "", (2, 7, "Claim")),
        ("Unique Claim!", "Claim", "wrong context", "!", (7, 12, "Claim")),
        ("A\t  Claim!", " Claim", "A ", "!", (4, 9, "Claim")),
        ("!Claim  \tB", "Claim ", "!", " B", (1, 6, "Claim")),
        ("A  Claim!", " Claim", "A ", "!", (3, 8, "Claim")),
        ("counterclaim; claim", "claim", "", "", (14, 19, "claim")),
        ("counterclaim; claim;", "claim", "", ";", (14, 19, "claim")),
        ("A\nB\t  Claim!", "  Claim", "A B\t", "!", (6, 11, "Claim")),
        ("A\nClaim !", " Claim ", "A", "!", (2, 7, "Claim")),
        ("e\u0301claim", "claim", "e\u0301", "", (2, 7, "claim")),
        ("a_claim", "claim", "", "", (2, 7, "claim")),
        ("é§ 12!", "§ 12", "", "", (1, 5, "§ 12")),
        ("(c)é!", "(c)", "", "", (0, 3, "(c)")),
    ],
    ids=[
        "line-wrap", "normalized-context", "astral", "unique-quote",
        "leading-whitespace", "trailing-whitespace", "exact-whitespace",
        "only-whole-word", "only-valid-context", "review-shared-whitespace", "quote-edges-supply-joins",
        "combining-mark", "underscore", "leading-punctuation", "trailing-punctuation",
    ],
)
def test_located_offset_slices_original_source(text, quote, before, after, expected):
    proposed = {**TAG, "quote": quote, "before": before, "after": after}
    reply = RunnerReply(json.dumps({"tags": [proposed]}))
    doc = document(text=text)
    result = parse_panel_reply(reply, doc, "first", concept_exists)
    (tag,) = result.tags
    assert (tag.start, tag.end, tag.text) == expected
    assert tag.quoted_text(doc) == tag.text


def test_one_tag_locates_only_the_contextual_occurrence():
    doc = document(text="First Claim; Second Claim; Third Claim.")
    proposal = {**TAG, "before": "Second ", "after": ";"}
    result = parse_panel_reply(
        RunnerReply(json.dumps({"tags": [proposal]})), doc, "first", concept_exists
    )
    (tag,) = result.tags
    assert (tag.start, tag.end, tag.text) == (20, 25, "Claim")


@pytest.mark.parametrize(
    ("text", "before", "after"),
    [
        ("force\nclaim; force claim", "", ""),
        ("force\nclaim; force claim", "wrong context", ""),
        ("Intro force\nclaim now; Intro force claim now", "Intro ", " now"),
    ],
    ids=["quote-only", "fallback", "review-normalized-context"],
)
def test_locator_counts_all_whitespace_equivalent_occurrences(text, before, after):
    doc = document(text=text)
    proposed = {**TAG, "quote": "force claim", "before": before, "after": after}
    result = parse_panel_reply(
        RunnerReply(json.dumps({"tags": [proposed]})), doc, "first", concept_exists
    )
    assert not result.tags
    assert result.dropped_ambiguous == 1


@pytest.mark.parametrize(
    ("text", "quote", "before", "after", "failure"),
    [
        ("counterclaim", "claim", "", "", "unlocatable"),
        ("counterclaim", "claim", "counter", "", "boundary"),
        ("a\ncounterclaim", "claim", "a counter", "", "boundary"),
        ("claimothèque", "claim", "", "othèque", "boundary"),
        ("éclaim", "claim", "é", "", "boundary"),
        ("counterclaim; claim", "claim", "counter", ";", "boundary"),
        ("counterclaim; claim", "claim", "", ";", "boundary"),
        ("claim²", "claim", "", "", "unlocatable"),
        ("anything", " \t\n", "", "", "unlocatable"),
    ],
    ids=[
        "quote-only", "exact-context", "normalized-context", "right-edge", "unicode",
        "review-both-contexts", "review-right-context", "unicode-digit", "blank-quote",
    ],
)
def test_locator_rejects_invalid_boundaries_without_redirecting(text, quote, before, after, failure):
    proposed = {**TAG, "quote": quote, "before": before, "after": after}
    result = parse_panel_reply(
        RunnerReply(json.dumps({"tags": [proposed]})),
        document(text=text),
        "first",
        concept_exists,
    )
    assert not result.tags
    assert result.tag_counts()[f"dropped_{failure}"] == 1


def _locate(text, quote, before="", after=""):
    proposal = {**TAG, "quote": quote, "before": before, "after": after}
    raw = RunnerReply(json.dumps({"tags": [proposal]}))
    return parse_panel_reply(raw, document(text=text), "first", concept_exists)


def test_seeded_locator_span_and_context_properties():
    rng = random.Random(524)
    alphabet = "aaBé2𐐀🙂.,_ \t\n"
    whitespace = (" ", "\t", "\n", " \n\t")
    accepted = contextual = 0
    for case in range(6_000):
        text = "".join(rng.choices(alphabet, k=rng.randrange(1, 42)))
        start, end = sorted(rng.sample(range(len(text) + 1), 2))

        def rewrite(chunk):
            return re.sub(r"\s+", lambda _: rng.choice(whitespace), chunk)

        quote = rewrite(text[start:end])
        before = rewrite(text[max(0, start - rng.randrange(1, 8)) : start])
        after = rewrite(text[end : end + rng.randrange(1, 8)])
        if case % 3 == 0:
            before = after = ""
        elif case % 3 == 1:
            before += " impossible context"
        result = _locate(text, quote, before, after)
        assert result == _locate(text, quote, before, after)

        if not result.tags:
            continue
        accepted += 1
        (tag,) = result.tags
        actual = text[tag.start : tag.end]
        assert tag.text == actual == actual.strip()
        normalized_quote = " ".join(quote.split())
        assert " ".join(actual.split()) == normalized_quote
        for edge, neighbor in (
            (actual[0], text[tag.start - 1] if tag.start else ""),
            (actual[-1], text[tag.end : tag.end + 1]),
        ):
            assert not (
                (edge.isalpha() or edge.isdigit()) and (neighbor.isalpha() or neighbor.isdigit())
            )

        # Use the source's whitespace before and after the trimmed quote as the
        # independent join oracle for contexts copied from this occurrence.
        if case % 3 == 2 and (before or after):
            contextual += 1
            prefix = re.sub(r"\s+", " ", text[:tag.start])
            suffix = re.sub(r"\s+", " ", text[tag.end:])
            relevant_before = re.sub(r"\s+", " ", before + quote[: len(quote) - len(quote.lstrip())])
            relevant_after = re.sub(r"\s+", " ", quote[len(quote.rstrip()) :] + after)
            assert not before or prefix.endswith(relevant_before)
            assert not after or suffix.startswith(relevant_after)
    assert accepted > 1_000
    assert contextual > 300


def test_locator_counts_overlapping_punctuation_matches():
    assert _locate("...", "..").dropped_ambiguous == 1


def test_seeded_quote_only_repeated_valid_occurrences_are_ambiguous():
    rng = random.Random(918)
    for _ in range(5_000):
        first = "".join(rng.choices("abé𐐀🙂.!29", k=rng.randrange(1, 7)))
        last = "".join(rng.choices("cdé𐐀🙂,.34", k=rng.randrange(1, 7)))
        copies = [first + rng.choice((" ", "\t ", "\n")) + last for _ in range(rng.randrange(2, 5))]
        text = " ; ".join(copies)
        result = _locate(text, f"\t{first} {last}\n")
        assert not result.tags
        assert result.dropped_ambiguous == 1


def test_nested_quotes_both_locate():
    doc = document(text="Excessive Force Claim")
    reply = RunnerReply(json.dumps({"tags": [{**TAG, "quote": doc.text}, TAG]}))
    result = parse_panel_reply(reply, doc, "first", concept_exists)
    assert [(tag.start, tag.end, tag.text) for tag in result.tags] == [
        (0, 21, "Excessive Force Claim"),
        (16, 21, "Claim"),
    ]


def test_unknown_concept_is_dropped_and_counted():
    missing = {**TAG, "concept": "missing"}
    wrong_layer = {**TAG, "layer": "property"}
    with_rejected = {**TAG, "rejected_candidates": [{"concept": "missing", "reason": "Too broad."}]}
    reply = RunnerReply(json.dumps({"tags": [with_rejected, missing, wrong_layer]}))
    result = parse_panel_reply(reply, document(), "first", concept_exists)
    assert result.dropped_unknown_concept == 2
    assert result.unknown_concepts == 3
    assert [tag.concept for tag in result.tags] == ["class-1"]
    assert not result.tags[0].rejected_candidates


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
def owl_file(tmp_path):
    ontology = tmp_path / "ontology.owl"
    ontology.write_text(
        """<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"
      xmlns:owl="http://www.w3.org/2002/07/owl#" xmlns:rdfs="http://www.w3.org/2000/01/rdf-schema#"
      xmlns:skos="http://www.w3.org/2004/02/skos/core#">
      <owl:Class rdf:about="https://folio.openlegalstandard.org/Rclaim">
        <rdfs:label>Claim</rdfs:label><skos:definition>A legal claim.</skos:definition>
      </owl:Class>
      <owl:Class rdf:about="https://folio.openlegalstandard.org/Rsection">
        <rdfs:label>§ 12</rdfs:label>
        <skos:altLabel>Rule (c)</skos:altLabel>
      </owl:Class>
      <owl:Class rdf:about="https://folio.openlegalstandard.org/Rplea">
        <rdfs:label>Plea</rdfs:label>
        <skos:altLabel>Statement made in a legal proceeding</skos:altLabel>
        <rdfs:subClassOf rdf:resource="https://folio.openlegalstandard.org/Rclaim"/>
      </owl:Class>
      <owl:ObjectProperty rdf:about="https://folio.openlegalstandard.org/Rasserted">
        <rdfs:label>asserted</rdfs:label>
        <skos:definition>States that a claim was
        made.</skos:definition>
        <rdfs:subPropertyOf rdf:resource="https://folio.openlegalstandard.org/Rrelation"/>
      </owl:ObjectProperty>
      <owl:ObjectProperty rdf:about="https://folio.openlegalstandard.org/Rrelation">
        <rdfs:label>Relation</rdfs:label>
        <skos:altLabel>A connection between two separate legal concepts</skos:altLabel>
      </owl:ObjectProperty>
    </rdf:RDF>""",
        encoding="utf-8",
    )
    return ontology


@pytest.fixture
def ontology_file(owl_file):
    if find_spec("folio") is None:
        pytest.skip("requires folio-python")
    return owl_file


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
            assert argv[argv.index("--tools") + 1] == ""
            assert "mcp__folio__lookup" in argv
            assert "dontAsk" in argv
            return json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": '{"tags":[]}'})
        assert "read-only" in argv and "--ignore-user-config" in argv
        assert argv[argv.index("--disable") + 1] == "shell_tool"
        assert argv == [
            "codex", "-a", "never", "exec", "-C", str(tmp_path), "--skip-git-repo-check",
            "--ephemeral", "--sandbox", "read-only", "--json", "--ignore-user-config",
            "--ignore-rules", "--strict-config", "--disable", "shell_tool", "--disable", "apps",
            "--disable", "plugins", "--disable", "remote_plugin", "--disable", "multi_agent",
            "--disable", "multi_agent_v2", "-c", 'web_search="disabled"', "-c",
            'shell_environment_policy.inherit="none"', "-c",
            'mcp_servers.folio.command="/usr/bin/env"', "-c",
            "mcp_servers.folio.args=" + json.dumps(["-i", str(tmp_path / "folio-lookup"), "--mcp"]),
            "-c", 'mcp_servers.folio.enabled_tools=["lookup"]',
            "-c", 'mcp_servers.folio.tools.lookup.approval_mode="approve"',
            "-c", 'mcp_servers.folio.default_tools_approval_mode="approve"',
            "-c", "mcp_servers.folio.required=true", "--model", "fake", "-",
        ]
        return "\n".join(
            json.dumps(event)
            for event in (
                {"type": "turn.started"},
                {"type": "item.completed", "item": {"type": "mcp_tool_call"}},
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


def test_inline_candidates_rank_full_label_matches_deduplicate_and_cap(ontology_file):
    from folio_eval.lookup_labels import ExactLabelLookup
    from folio_eval.panel_tag import inline_candidates
    from folio_eval.span_ontology import load_snapshot
    from run_folio_lookup import lookup

    graph, _ = load_snapshot(ontology_file)
    labels = ExactLabelLookup(graph)
    text = "claim appeared. CLAIM asserted Claim. STATEMENT made in a legal\nproceeding."
    root = "https://folio.openlegalstandard.org/"
    candidates = inline_candidates(labels, text)
    assert candidates == inline_candidates(ExactLabelLookup(graph), text)
    assert [(row.card.iri, row.layer) for row in candidates] == [
        (root + "Rplea", "class"),
        (root + "Rasserted", "property"),
        (root + "Rclaim", "class"),
    ]
    assert inline_candidates(labels, text, limit=2) == candidates[:2]
    assert inline_candidates(labels, "claimed unasserted legal proceeding") == ()
    assert inline_candidates(labels, "A connection between two separate legal concepts") == ()
    assert lookup(graph, "search", "STATEMENT made in a legal proceeding", limit=1)[0]["iri"] == (
        root + "Rplea"
    )


@pytest.mark.parametrize("text", ["§ 12", "See (§\n12), then", "See Rule (c)."])
def test_inline_candidate_labels_keep_edge_punctuation(ontology_file, text):
    from folio_eval.lookup_labels import ExactLabelLookup
    from folio_eval.panel_tag import inline_candidates
    from folio_eval.span_ontology import load_snapshot

    graph, _ = load_snapshot(ontology_file)
    labels = ExactLabelLookup(graph)
    iri = "https://folio.openlegalstandard.org/Rsection"
    assert labels.matches("§ 12") == [(iri, True)]
    assert [row.card.iri for row in inline_candidates(labels, text)] == [iri]


@pytest.mark.parametrize(
    ("text", "label"),
    [("§", "§"), ("See [§].", "§"), ("!\t\n  ?", "! ?"), ("a - b", "-"), ("a-b", "-")],
)
def test_inline_candidates_include_punctuation_only_labels(ontology_file, text, label):
    from folio_eval.lookup_labels import ExactLabelLookup
    from folio_eval.panel_tag import inline_candidates
    from folio_eval.span_ontology import load_snapshot

    ontology_file.write_text(ontology_file.read_text().replace("§ 12</rdfs:label>", f"{label}</rdfs:label>"))
    graph, _ = load_snapshot(ontology_file)
    labels = ExactLabelLookup(graph)
    iri = "https://folio.openlegalstandard.org/Rsection"
    assert labels.matches(label) == [(iri, True)]
    assert [row.card.iri for row in inline_candidates(labels, text)] == [iri]


@pytest.mark.parametrize("inline_source", ["codex", "claude"])
def test_cli_inline_is_tool_free_and_restricts_tags_and_rejections(
    ontology_file, tmp_path, monkeypatch, inline_source
):
    import sys

    import run_panel_tag
    from folio_eval import panel_tag

    root = "https://folio.openlegalstandard.org/"
    claim = {**TAG, "concept": root + "Rclaim"}
    absent = {**claim, "concept": root + "Rplea"}
    tags = [
        {**claim, "rejected_candidates": [{"concept": absent["concept"], "reason": "Too narrow."}]},
        {**claim, "layer": "individual"},
        absent,
    ]
    seen = {}

    def fake_cli(argv, prompt, cwd, timeout):
        source = argv[0]
        seen[source] = prompt
        if source == inline_source:
            assert "only concepts from the table" in prompt
            assert "Use the FOLIO lookup tool with an operation" not in prompt
            assert "| IRI | Label | Layer | Definition | Parent path |" in prompt
            assert f'| {claim["concept"]} | Claim | class | A legal claim. |' in prompt
            assert f'| {root}Rasserted | asserted | property |' in prompt
            assert f'| {root}Rrelation | Relation |' not in prompt
            assert f'| {root}Rasserted | asserted | property | States that a claim was made. | Relation |' in prompt
            assert absent["concept"] not in prompt
            assert not any(arg.startswith("mcp_servers.folio.") for arg in argv)
            if source == "claude":
                assert argv[argv.index("--tools") + 1] == ""
                assert "--strict-mcp-config" in argv
                assert json.loads(argv[argv.index("--mcp-config") + 1]) == {"mcpServers": {}}
                assert "--allowedTools" not in argv
        else:
            assert "Use the FOLIO lookup tool with an operation" in prompt
            assert "| IRI |" not in prompt
        reply = json.dumps({"tags": tags})
        if source == "claude":
            return json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": reply})
        return "\n".join(
            json.dumps(event)
            for event in (
                {"type": "turn.started"},
                {"type": "item.completed", "item": {"type": "agent_message", "text": reply}},
                {"type": "turn.completed"},
            )
        )

    monkeypatch.setattr(panel_tag, "_run_cli", fake_cli)
    documents = tmp_path / "documents.json"
    documents.write_text(json.dumps([document(text="Claim asserted").model_dump()]))
    output = tmp_path / "out"
    command = [
        "run_panel_tag", "--documents", str(documents), "--output", str(output),
        "--ontology", str(ontology_file), "--claude-model", "fake", "--codex-model", "fake",
    ]
    monkeypatch.setattr(sys, "argv", [*command, f"--{inline_source}-lookup", "inline"])
    run_panel_tag.main()
    other = "claude" if inline_source == "codex" else "codex"
    assert set(seen) == {inline_source, other}
    report_path = output / "panel-report.json"
    original_report = report_path.read_bytes()
    report = json.loads(original_report)
    assert report["lookup_modes"] == {inline_source: "inline", other: "mcp"}
    assert "recall-limited" in " ".join(report["residual_risks"])
    replies = report["documents"]["doc-0"]["replies"]
    assert replies[inline_source]["located"] == 2
    assert replies[inline_source]["dropped_outside_candidates"] == 1
    assert replies[inline_source]["dropped_outside_rejected_candidates"] == 1
    assert replies[other]["located"] == 3
    assert report["tag_counts_by_source"][inline_source]["dropped_outside_candidates"] == 1

    seen.clear()
    monkeypatch.setattr(sys, "argv", [*command, f"--{inline_source}-lookup", "inline", "--relocate"])
    run_panel_tag.main()
    assert seen == {}
    assert report_path.read_bytes() == original_report
    monkeypatch.setattr(sys, "argv", command)
    with pytest.raises(ValueError, match="checkpoint input changed"):
        run_panel_tag.main()


@pytest.mark.parametrize(
    ("provider", "malformed"),
    [
        ("codex", 'null\n{"type": "turn.completed"}'),
        ("codex", '{"type":"item.completed","item":null}\n{"type":"turn.completed"}'),
        (
            "codex",
            '{"type":"turn.started"}\n'
            '{"type":"item.completed","item":{"type":"agent_message","text":[]}}\n'
            '{"type":"turn.completed"}',
        ),
        ("claude", "[]"),
        ("codex", "[" * 16000 + "null" + "]" * 16000),
        ("claude", "[" * 16000 + "null" + "]" * 16000),
        ("claude", json.dumps({"type": "result", "subtype": "success", "is_error": [], "result": '{"tags":[]}'})),
        ("claude", json.dumps({"type": "result", "subtype": "success", "is_error": None, "result": '{"tags":[]}'})),
        ("claude", json.dumps({"type": "result", "subtype": "success", "is_error": 0, "result": '{"tags":[]}'})),
        ("claude", json.dumps({"type": "result", "subtype": "success", "result": '{"tags":[]}'})),
        ("claude", json.dumps({"is_error": False, "result": '{"tags":[]}'})),
        ("claude", json.dumps({
            "type": "result", "subtype": "error_during_execution", "is_error": False,
            "result": '{"tags":[]}',
        })),
        (
            "codex",
            '\n'.join(map(json.dumps, [
                {"type": "turn.started"},
                {"type": "turn.started"},
                {"type": "item.completed", "item": {"type": "agent_message", "text": '{"tags":[]}'}},
                {"type": "turn.completed"},
            ])),
        ),
        (
            "codex",
            '{"type":"turn.started"}\n'
            '{"type":"item.completed","item":{"type":"agent_message","text":"{\\"tags\\":[]}"}}\n'
            '{"type":"turn.failed"}\n{"type":"turn.started"}\n{"type":"turn.completed"}',
        ),
        (
            "codex",
            '{"type":"turn.started"}\n'
            '{"type":"item.completed","item":{"type":"agent_message","text":"{\\"tags\\":[]}"}}\n'
            '{"type":"turn.completed"}\n{"type":"turn.started"}\n{"type":"turn.completed"}',
        ),
        (
            "codex",
            '{"type":"turn.started"}\n{"type":"turn.failed"}\n'
            '{"type":"item.completed","item":{"type":"agent_message","text":"{\\"tags\\":[]}"}}\n'
            '{"type":"turn.completed"}',
        ),
        (
            "codex",
            '{"type":"turn.started"}\n{"type":"turn.failed"}\n'
            '{"type":"item.completed","item":{"type":"agent_message","text":"{\\"tags\\":[]}"}}\n'
            '{"type":"turn.started"}\n'
            '{"type":"item.completed","item":{"type":"agent_message","text":"{\\"tags\\":[]}"}}\n'
            '{"type":"turn.completed"}',
        ),
    ],
    ids=[
        "null-event", "null-item", "non-string-answer", "non-object-response",
        "codex-decoder-recursion", "claude-decoder-recursion", "list-error-flag",
        "null-error-flag", "numeric-error-flag", "missing-error-flag",
        "missing-success-envelope", "wrong-result-subtype", "overlapping-turn-starts",
        "failed-turn-stale-answer", "completed-turn-stale-answer", "message-after-failed-turn",
        "stray-message-before-valid-turn",
    ],
)
def test_malformed_provider_envelope_is_retryable(tmp_path, monkeypatch, provider, malformed):
    import folio_eval.panel_tag as panel

    runner_class = panel.LookupCodexRunner if provider == "codex" else panel.LookupClaudeRunner
    answer = json.dumps({"tags": []})
    valid = (
        '{"type": "turn.started"}\n'
        + json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": answer}})
        + '\n{"type": "turn.completed"}'
        if provider == "codex" else json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": answer})
    )
    envelopes = iter([malformed, valid])
    monkeypatch.setattr(panel, "_run_cli", lambda *_: next(envelopes))
    good = FakeRunner()
    runner = runner_class("fake", lookup_mode="inline")
    (first,) = collect([document()], good, runner, tmp_path / "out")
    assert first.replies["first"].succeeded
    assert not first.replies["second"].succeeded
    assert first.replies["second"].error == "runner_failed"
    (resumed,) = collect([document()], good, runner, tmp_path / "out")
    assert resumed.replies["second"].succeeded
    assert len(good.prompts) == 1


@pytest.mark.parametrize("evidence", ["missing", "old-version", "previous-version", "wrong-answer"])
@pytest.mark.parametrize("relocate_first", [False, True])
def test_legacy_failed_turn_cannot_produce_review_gold(
    ontology_file, tmp_path, monkeypatch, evidence, relocate_first
):
    from folio_eval import panel_tag
    from folio_eval.verdict_check import review_export_annotations
    from run_panel_tag import run_panel

    doc = document(text="Claim")
    claim = "https://folio.openlegalstandard.org/Rclaim"
    claim_answer = json.dumps({"tags": [{**TAG, "concept": claim}]})
    empty_answer = '{"tags":[]}'
    calls = []

    def stream(final_answer):
        def message(answer):
            return {"type": "item.completed", "item": {"type": "agent_message", "text": answer}}
        events = [
            {"type": "turn.started"}, message(claim_answer), {"type": "turn.failed"},
            {"type": "turn.started"},
        ]
        if final_answer is not None:
            events.append(message(final_answer))
        events.append({"type": "turn.completed"})
        return "\n".join(map(json.dumps, events))

    def provider(argv, *_):
        calls.append(argv[0])
        if argv[0] == "codex":
            return stream(empty_answer)
        return json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": claim_answer})

    monkeypatch.setattr(panel_tag, "_run_cli", provider)
    output = tmp_path / "out"
    runners = {"claude": panel_tag.LookupClaudeRunner("fake"), "codex": panel_tag.LookupCodexRunner("fake")}

    def run(*, relocate=False):
        run_panel(
            [doc], runners, ontology=ontology_file, template=TEMPLATE, output=output,
            model_identities=dict.fromkeys(runners, "fake"), passage_gold={}, relocate=relocate,
        )
        report = json.loads((output / "panel-report.json").read_text())["documents"][doc.document_id]
        job_path = output / "jobs" / f"{report['job_id']}.json"
        return report, json.loads(job_path.read_text())["cache"]["job"]["result"]

    def review_snapshots(report, result):
        (annotation,) = result["annotations"]
        primary, *backups = annotation["concepts"]
        export = {
            "job_id": report["job_id"], "document_id": doc.document_id,
            "tags": [{
                "job_id": report["job_id"], "document_id": doc.document_id,
                "tag_id": annotation["id"], "layer": "class",
                "span": annotation["span"], "final_concept_iri": claim,
                "reviewer_verdict": "confirmed",
                "original_record": {"primary": primary, "backups": backups},
            }],
        }
        return export, {**export, "job_content": result["metadata"]["review_source"]}

    run()
    (checkpoint,) = (output / "checkpoints").glob("*.json")
    saved = json.loads(checkpoint.read_text())
    codex = saved["replies"]["codex"]
    assert codex["raw_reply"] == empty_answer
    assert codex["collection"]["harness_version"] == HARNESS_VERSION
    assert codex["collection"]["completion"]["turn_number"] == 2
    assert saved["replies"]["claude"]["collection"] == {
        "harness_version": HARNESS_VERSION,
        "completion": {
            "kind": "single_object", "is_error": False,
            "answer_sha256": hashlib.sha256(claim_answer.encode()).hexdigest(),
        },
    }
    # The reviewed old adapter saved the last message from this failed/empty-turn stream.
    monkeypatch.setattr(panel_tag, "_run_cli", lambda *_: stream(None))
    with pytest.raises(ValueError, match="no answer"):
        runners["codex"](TEMPLATE, tmp_path)
    monkeypatch.setattr(panel_tag, "_run_cli", provider)
    codex["raw_reply"] = claim_answer
    if evidence == "missing":
        codex.pop("collection", None)
        codex["harness_version"] = 1
    elif evidence in {"old-version", "previous-version"}:
        codex["collection"]["harness_version"] = 1 if evidence == "old-version" else 2
        codex["raw_reply"] = empty_answer
    checkpoint.write_text(json.dumps(saved))

    if relocate_first:
        report, result = run(relocate=True)
        assert calls == ["claude", "codex"]
        assert report["replies"]["codex"]["error"] == "unverified"
        assert not report["replies"]["codex"]["succeeded"]
        assert report["agreement"] is None
        marker = result["metadata"]["review_source"]
        assert marker["reply_completion"] == {"claude": True, "codex": None}
        assert report["replies"]["codex"]["tag_count"] == int(evidence not in {"old-version", "previous-version"})
        for snapshot in review_snapshots(report, result):
            with pytest.raises(ValueError, match=r"incomplete panel job.*codex"):
                review_export_annotations(
                    snapshot, output / "jobs", {doc.document_id: doc},
                    result["metadata"]["ontology_sha256"],
                )

    report, result = run()
    assert calls == ["claude", "codex", "codex"]
    assert result["metadata"]["review_source"]["reply_completion"] == {"claude": True, "codex": True}
    assert report["replies"]["codex"]["tag_count"] == 0
    for snapshot in review_snapshots(report, result):
        (annotation,) = review_export_annotations(
            snapshot, output / "jobs", {doc.document_id: doc},
            result["metadata"]["ontology_sha256"],
        )
        assert annotation.final_concept == claim
    assert run(relocate=True) == (report, result)
    assert calls == ["claude", "codex", "codex"]


def test_reported_error_with_zero_tags_retries_only_failed_source(tmp_path):
    raw = '{"tags":[],"error":"FOLIO lookup was blocked: interactive approval is unavailable in exec mode."}'
    good = FakeRunner()
    failed, = collect([document()], good, single_object_runner(lambda *_: collected_reply(raw)), tmp_path / "out")
    reply = failed.replies["second"]
    assert not reply.succeeded and reply.error == "reported_error"
    assert reply.raw_reply == raw
    assert failed.replies["first"].succeeded

    empty = FakeRunner([])
    resumed, = collect([document()], good, empty, tmp_path / "out")
    assert len(good.prompts) == len(empty.prompts) == 1
    assert resumed.replies["second"].succeeded
    assert not resumed.replies["second"].tags


def test_reported_error_with_a_claim_keeps_checkpoint_but_excludes_vote(ontology_file, tmp_path):
    from run_panel_tag import run_panel

    claim = {**TAG, "concept": "https://folio.openlegalstandard.org/Rclaim"}
    raw = json.dumps({"tags": [claim], "error": "lookup stopped after first tag"})
    empty = FakeRunner([])
    output = tmp_path / "panel"

    def run(peer, *, relocate=False):
        run_panel(
            [document(text="Claim")], {"a": empty, "b": peer},
            ontology=ontology_file, template=TEMPLATE, output=output,
            model_identities={"a": "fake", "b": "fake"}, passage_gold={},
            relocate=relocate,
        )
        report = json.loads((output / "panel-report.json").read_text())["documents"]["doc-0"]
        job = json.loads((output / "jobs" / f"{report['job_id']}.json").read_text())
        return report, job["cache"]["job"]["result"]

    report, result = run(single_object_runner(lambda *_: collected_reply(raw)))
    assert report["agreement"] is None
    assert report["replies"]["b"]["error"] == "reported_error"
    assert result["metadata"]["review_source"]["reply_completion"] == {"a": True, "b": False}
    assert result["annotations"] == result["metadata"]["span_annotations"] == []
    (checkpoint,) = (output / "checkpoints").glob("*.json")
    saved = json.loads(checkpoint.read_bytes())
    assert saved["replies"]["b"]["raw_reply"] == raw
    assert [row["text"] for row in saved["replies"]["b"]["tags"]] == ["Claim"]

    # Exercise parser migration separately from the provider completion check.
    saved["replies"]["b"].pop("reply_version", None)
    saved["replies"]["b"]["error"] = None
    checkpoint.write_text(json.dumps(saved))
    relocated, _ = run(
        single_object_runner(lambda *_: pytest.fail("relocate called a runner")), relocate=True,
    )
    assert relocated == report
    saved = json.loads(checkpoint.read_bytes())
    # Current stage markers alone cannot make a reply from an old harness reusable.
    saved["replies"]["b"].pop("harness_version", None)
    saved["replies"]["b"]["error"] = None
    saved["replies"]["a"].pop("reply_version", None)
    checkpoint.write_text(json.dumps(saved))
    corrected = FakeRunner(claim)
    report, result = run(corrected)
    assert len(empty.prompts) == len(corrected.prompts) == 1
    assert report["agreement"]["fn"] == 1
    assert result["metadata"]["review_source"]["reply_completion"] == {"a": True, "b": True}
    assert [row["text"] for row in result["metadata"]["span_annotations"]] == ["Claim"]


def test_all_unlocatable_vote_retries_only_that_source_and_reports_partial_coverage(
    ontology_file, tmp_path
):
    from run_panel_tag import run_panel

    claim = {**TAG, "concept": "https://folio.openlegalstandard.org/Rclaim"}
    other = {**claim, "quote": "Other"}
    output = tmp_path / "out"
    good = FakeRunner(claim)

    def run(peer):
        run_panel(
            [document(text="Claim")],
            {"a": good, "b": peer},
            ontology=ontology_file,
            template=TEMPLATE,
            output=output,
            model_identities={"a": "fake", "b": "fake"},
            passage_gold={"doc-0": {claim["concept"]}},
        )
        return json.loads((output / "panel-report.json").read_text())

    report = run(FakeRunner(other))
    assert report["coverage"] == {"complete": 0, "total": 1}
    assert report["documents"]["doc-0"]["agreement"] is None
    assert {report["agreement"][key] for key in ("tp", "fp", "fn")} == {0}
    replies = report["documents"]["doc-0"]["replies"]
    assert not replies["b"]["succeeded"] and replies["b"]["error"] == "no_usable_tags"
    assert replies["b"]["location_coverage"] == {"located": 0, "returned": 1}
    assert report["passage_strict"]["models"]["b"]["overall"]["fn"] == 0

    mixed = FakeRunner([other, claim])
    report = run(mixed)
    assert len(good.prompts) == len(mixed.prompts) == 1
    assert report["coverage"] == {"complete": 1, "total": 1}
    assert report["agreement"]["tp"] == 1
    replies = report["documents"]["doc-0"]["replies"]
    assert replies["b"]["succeeded"] and replies["b"]["error"] is None
    assert replies["b"]["location_coverage"] == {"located": 1, "returned": 2}
    assert report["location_coverage_by_source"] == {
        "a": {"located": 1, "returned": 1},
        "b": {"located": 1, "returned": 2},
    }


def test_resume_exports_only_current_job_and_preserves_superseded_ids(ontology_file, tmp_path):
    from run_panel_tag import run_panel

    claim = "https://folio.openlegalstandard.org/Rclaim"
    vote = {**TAG, "concept": claim}
    docs = [document(text="Claim"), document(1, "Claim")]
    out = tmp_path / "out"
    good = FakeRunner(vote)

    def run(peer):
        run_panel(
            docs, {"a": good, "b": peer},
            ontology=ontology_file, template=TEMPLATE, output=out,
            model_identities={"a": "fake", "b": "fake"}, passage_gold={"doc-0": {claim}},
        )
        return json.loads((out / "panel-report.json").read_text())

    @single_object_runner
    def failed_only_gold(prompt, cwd):
        return FakeRunner({**vote, "quote": "Other"} if "doc-0" in prompt else vote)(prompt, cwd)

    partial = run(failed_only_gold)
    old_id = partial["documents"]["doc-0"]["job_id"]
    archive_bytes = (out / "jobs" / f"{old_id}.json").read_bytes()
    resumed = run(FakeRunner(vote))
    current_id = resumed["documents"]["doc-0"]["job_id"]
    other_id = partial["documents"]["doc-1"]["job_id"]
    assert current_id != old_id
    assert resumed["documents"]["doc-1"]["job_id"] == other_id
    assert sorted(path.stem for path in (out / "jobs").glob("*.json")) == sorted([current_id, other_id])
    (archived,) = (out / "superseded").glob("*.json")
    assert archived.stem == old_id
    assert archived.read_bytes() == archive_bytes
    assert partial["coverage"] == {"complete": 1, "total": 2}
    assert partial["passage_strict"]["coverage"] == {"complete": 0, "total": 1}
    assert resumed["passage_strict"]["coverage"] == {"complete": 1, "total": 1}
    assert resumed["passage_strict"]["merged"]["overall"]["tp"] == 1


@pytest.mark.parametrize("failure", ["stage", "publish", "sync"])
def test_job_replacement_failure_preserves_current_job(tmp_path, monkeypatch, failure):
    import run_panel_tag as panel

    def job(job_id):
        return {
            "cache": {
                "jobId": job_id,
                "job": {"result": {"metadata": {"document_id": "doc-0"}}},
            }
        }

    panel._publish_job(tmp_path, "doc-0", job("prior"))
    prior = tmp_path / "jobs" / "prior.json"
    new = tmp_path / "jobs" / "replacement.json"
    prior_bytes = prior.read_bytes()
    observed = []

    original_write = panel._atomic_write

    def fail_write(path, payload):
        if path.parent == prior.parent:
            observed.append(prior.exists())
            raise OSError("injected replacement failure")
        original_write(path, payload)

    original_replace = Path.replace

    def fail_publish(path, dest):
        if dest == new:
            observed.append((tmp_path / "superseded" / prior.name).read_bytes())
            raise OSError("injected replacement failure")
        return original_replace(path, dest)

    original_sync = panel.fsync_directory

    def fail_sync(path):
        if path == prior.parent and new.exists():
            observed.append((tmp_path / "superseded" / prior.name).read_bytes())
            raise OSError("injected replacement failure")
        original_sync(path)

    with monkeypatch.context() as fault:
        if failure == "stage":
            fault.setattr(panel, "_atomic_write", fail_write)
        elif failure == "publish":
            fault.setattr(Path, "replace", fail_publish)
        else:
            fault.setattr(panel, "fsync_directory", fail_sync)
        with pytest.raises(OSError, match="injected replacement failure"):
            panel._publish_job(tmp_path, "doc-0", job("replacement"))
    assert observed == ([True] if failure == "stage" else [prior_bytes])
    assert list(prior.parent.iterdir()) == [prior]
    assert prior.read_bytes() == prior_bytes
    panel._publish_job(tmp_path, "doc-0", job("replacement"))
    assert list(prior.parent.iterdir()) == [new]
    assert (tmp_path / "superseded" / prior.name).read_bytes() == prior_bytes


def test_failed_first_job_sync_leaves_no_visible_job(tmp_path, monkeypatch):
    import run_panel_tag as panel

    jobs = tmp_path / "jobs"
    sync_directory = panel.fsync_directory

    def fail_sync(path):
        if path == jobs and (jobs / "first.json").exists():
            raise OSError("injected first publication sync failure")
        sync_directory(path)

    job = {"cache": {"jobId": "first", "job": {"result": {"metadata": {"document_id": "doc-0"}}}}}
    monkeypatch.setattr(panel, "fsync_directory", fail_sync)
    with pytest.raises(OSError, match="injected first publication sync failure"):
        panel._publish_job(tmp_path, "doc-0", job)
    assert not list(jobs.glob("*.json"))


@pytest.mark.parametrize("sync_failure", ["jobs", "superseded"])
def test_recovery_archives_predecessor_of_already_visible_replacement(tmp_path, monkeypatch, sync_failure):
    import run_panel_tag as panel

    jobs = tmp_path / "jobs"
    jobs.mkdir()
    archive = tmp_path / "superseded"
    archive.mkdir()
    current = jobs / "replacement.json"
    prior = jobs / "prior.json"
    current.write_text("replacement")
    prior.write_text("predecessor")
    record = tmp_path / panel.PUBLICATION_RECORD
    record.write_text(json.dumps({
        "replacement": current.name,
        "document_id": "doc-0",
        "predecessors": [prior.name],
    }))
    original_sync = panel.fsync_directory

    def fail_sync(directory):
        if directory.name == sync_failure:
            raise OSError("injected directory sync failure")
        original_sync(directory)

    with monkeypatch.context() as fault:
        fault.setattr(panel, "fsync_directory", fail_sync)
        with pytest.raises(OSError, match="injected directory sync failure"):
            panel._recover_publication(tmp_path)
    assert record.is_file()
    assert list(jobs.glob("*.json")) == [current]
    assert (archive / prior.name).read_text() == "predecessor"
    panel._recover_publication(tmp_path)
    assert not record.exists()
    assert list(jobs.glob("*.json")) == [current]
    assert current.read_text() == "replacement"
    assert (archive / prior.name).read_text() == "predecessor"


def test_publisher_names_malformed_predecessor(tmp_path):
    import run_panel_tag as panel

    jobs = tmp_path / "jobs"
    jobs.mkdir()
    broken = jobs / "bad.json"
    broken.write_text(json.dumps({"cache": {"job": {"result": []}}}))
    job = {"cache": {"jobId": "replacement"}}
    with pytest.raises(ValueError, match=rf"{broken.name}.*result.*object"):
        panel._publish_job(tmp_path, "doc-0", job)
    assert list(jobs.iterdir()) == [broken]


@pytest.mark.parametrize(
    ("has_prior", "damage", "finish"),
    [
        (True, "", True), (True, "invalid", False), (True, "missing", False), (False, "", True),
        (False, "after-rename", True), (True, "after-rename", True),
        (True, "preexisting", True),
        (False, "legacy-after-rename", True),
        (True, "legacy-after-rename", True),
    ],
    ids=[
        "finish-replacement", "restore-on-invalid-stage", "restore-on-missing-stage", "finish-first",
        "retry-first-on-recovery-sync-failure", "retry-replacement-on-recovery-sync-failure",
        "keep-preexisting-replacement-on-recovery-sync-failure",
        "retry-legacy-first-replacement-on-recovery-sync-failure",
        "retry-legacy-replacement-on-recovery-sync-failure",
    ],
)
def test_panel_startup_recovers_interrupted_publication(
    owl_file, tmp_path, monkeypatch, has_prior, damage, finish,
):
    import run_panel_tag as panel
    from folio_eval.enrich_job_export import enrich_job

    # Restart uses no documents, so recovery never looks up ontology entries.
    if find_spec("folio") is None:
        monkeypatch.setattr(panel, "load_snapshot", lambda _: (None, HASH))

    doc = document()
    jobs = tmp_path / "jobs"
    archive = tmp_path / "superseded"

    def job(review_set):
        return enrich_job(
            doc, [], lambda _: pytest.fail("unexpected concept lookup"),
            ontology_sha256=HASH, is_class=lambda _: True, review_set=review_set,
        )

    prior, replacement = job("prior"), job("replacement")
    prior_name = f"{prior['cache']['jobId']}.json"
    new_name = f"{replacement['cache']['jobId']}.json"
    if damage == "preexisting":
        panel._publish_job(tmp_path, doc.document_id, replacement)
        (jobs / prior_name).write_text(json.dumps(prior))
    elif has_prior:
        panel._publish_job(tmp_path, doc.document_id, prior)
    candidate = tmp_path / "candidate.json"
    candidate.write_text(json.dumps(replacement))
    interrupted = subprocess.run(
        [
            sys.executable, "-c",
            """
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, "eval")
import run_panel_tag as panel

directory, name, damage = sys.argv[1:]
output = Path(directory)
job = json.loads((output / "candidate.json").read_text())
replace = Path.replace

def interrupt(path, destination):
    if destination == output / "jobs" / name:
        if damage in ("after-rename", "legacy-after-rename"):
            replace(path, destination)
        if damage == "legacy-after-rename":
            record = output / panel.PUBLICATION_RECORD
            payload = json.loads(record.read_text())
            del payload["had_current"]
            record.write_text(json.dumps(payload))
        if damage == "invalid":
            payload = json.loads(path.read_text())
            payload["cache"]["job"]["status"] = "truncated"
            path.write_text(json.dumps(payload))
        if damage == "missing":
            path.unlink()
        os._exit(73)
    return replace(path, destination)

sync_directory = panel.fsync_directory

def interrupt_sync(path):
    if damage == "preexisting" and path == output / "jobs":
        os._exit(73)
    sync_directory(path)

Path.replace = interrupt
panel.fsync_directory = interrupt_sync
panel._publish_job(output, "doc-0", job)
""",
            str(tmp_path), new_name, damage,
        ],
        check=False,
    )
    assert interrupted.returncode == 73
    recovery_sync_failure = damage in {"after-rename", "preexisting", "legacy-after-rename"}
    assert sorted(path.name for path in jobs.glob("*.json")) == (
        [new_name] if recovery_sync_failure else []
    )
    assert (archive / prior_name).exists() == has_prior

    def restart():
        panel.run_panel(
            [], dict.fromkeys(("a", "b"), FakeRunner(stop_after=0)),
            ontology=owl_file, template=TEMPLATE, output=tmp_path,
            model_identities={"a": "fake", "b": "fake"}, passage_gold={},
        )

    if recovery_sync_failure:
        original_sync = panel.fsync_directory
        injected = False

        def fail_sync(path):
            nonlocal injected
            if path == jobs and not injected:
                injected = True
                raise OSError("injected recovery sync failure")
            original_sync(path)

        with monkeypatch.context() as fault:
            fault.setattr(panel, "fsync_directory", fail_sync)
            with pytest.raises(OSError, match="injected recovery sync failure"):
                restart()
        assert {path.name for path in jobs.glob("*.json")} == {new_name}
        assert json.loads((jobs / new_name).read_bytes()) == replacement
        if has_prior:
            assert json.loads((archive / prior_name).read_bytes()) == prior
        else:
            assert not (archive / prior_name).exists()
        assert (tmp_path / panel.PUBLICATION_RECORD).is_file()
        assert not (jobs / panel.STAGED_JOB).exists()

    for _ in range(2):
        restart()
        assert not (tmp_path / panel.PUBLICATION_RECORD).exists()
        (current,) = jobs.glob("*.json")
        assert current.name == (new_name if finish else prior_name)
        assert json.loads(current.read_bytes()) == (replacement if finish else prior)
        assert (archive / prior_name).exists() == (has_prior and finish)


@pytest.mark.parametrize("old_version", [None, 0], ids=["unversioned", "older"])
def test_resume_replaces_stale_location_before_merge_scoring_and_export(
    ontology_file, tmp_path, old_version
):
    from run_panel_tag import run_panel

    claim = "https://folio.openlegalstandard.org/Rclaim"
    vote = {**TAG, "concept": claim, "quote": "claim"}
    doc = document(text="counterclaim; claim")
    kwargs = {
        "ontology": ontology_file, "template": TEMPLATE, "output": tmp_path,
        "model_identities": {"a": "fake", "b": "fake"}, "passage_gold": {doc.document_id: {claim}},
    }
    run_panel([doc], {"a": FakeRunner(vote), "b": FakeRunner({**vote, "quote": "Other"})}, **kwargs)
    (path,) = (tmp_path / "checkpoints").glob("*.json")
    old = json.loads(path.read_text())
    saved = old["replies"]["a"]
    assert (saved["tags"][0]["start"], saved["tags"][0]["end"]) == (14, 19)
    saved["raw_reply"] = json.dumps({"tags": [{**vote, "before": "counter", "after": ";"}]})
    # This fixture simulates an old placement of the actual collected answer.
    saved["collection"]["completion"]["answer_sha256"] = hashlib.sha256(saved["raw_reply"].encode()).hexdigest()
    for reply in old["replies"].values():
        reply.pop("placement_version", None)
        if old_version is not None:
            reply["placement_version"] = old_version
    path.write_text(json.dumps(old))

    peer = FakeRunner(vote)
    run_panel([doc], {"a": FakeRunner(stop_after=0), "b": peer}, **kwargs)
    assert len(peer.prompts) == 1
    report_path = tmp_path / "panel-report.json"
    report = json.loads(report_path.read_bytes())
    assert report["coverage"] == {"complete": 0, "total": 1}
    assert report["passage_strict"]["coverage"] == {"complete": 0, "total": 1}
    assert report["agreement"]["tp"] == 0
    assert report["documents"][doc.document_id]["replies"]["a"]["dropped_boundary"] == 1
    (job,) = (tmp_path / "jobs").glob("*.json")
    tags = json.loads(job.read_bytes())["cache"]["job"]["result"]["metadata"]["span_annotations"]
    assert [tag["sources"] for tag in tags] == [["b"]]
    current = json.loads(path.read_text())
    assert current["fingerprint"] == old["fingerprint"]
    assert current["replies"]["a"]["raw_reply"] == saved["raw_reply"]
    assert all(reply["placement_version"] > 0 for reply in current["replies"].values())

    run_panel([doc], dict.fromkeys(("a", "b"), FakeRunner(stop_after=0)), relocate=True, **kwargs)
    assert json.loads(report_path.read_bytes()) == report


@pytest.mark.parametrize("relocate_first", [False, True])
def test_missing_raw_reply_is_failed_on_relocate_and_retried_on_resume(tmp_path, relocate_first):
    first, second = FakeRunner(stop_after=1), FakeRunner(stop_after=1)
    out = tmp_path / "checkpoints"
    doc = document()
    collect([doc], first, second, out)
    (path,) = out.glob("*.json")
    saved = json.loads(path.read_text())
    del saved["replies"]["first"]["raw_reply"]
    path.write_text(json.dumps(saved))

    if relocate_first:
        (relocated,) = collect_panel(
            [doc], {"first": first, "second": second}, template=TEMPLATE, cwd=tmp_path,
            checkpoint_dir=out, ontology_sha256=HASH, concept_exists=concept_exists, relocate=True,
        )
        missing = relocated.replies["first"]
        assert missing.error == "missing_reply" and not missing.succeeded and not missing.tags
    retry = FakeRunner()
    (resumed,) = collect([doc], retry, second, out)
    assert retry.prompts == first.prompts
    assert resumed.replies["first"].succeeded and resumed.replies["first"].raw_reply


def test_relocate_checkpoint_written_by_730cfed_with_inline_candidates(ontology_file, tmp_path):
    import hashlib

    from run_panel_tag import run_panel

    doc = document(text="§ 12 Claim")
    fixture = Path(__file__).parent / "fixtures/spanbench/panel_checkpoint_730cfed.json"
    checkpoint_dir = tmp_path / "checkpoints"
    checkpoint_dir.mkdir()
    path = checkpoint_dir / f"{hashlib.sha256(doc.document_id.encode()).hexdigest()}.json"
    path.write_bytes(fixture.read_bytes())

    first, second = FakeRunner(stop_after=0), FakeRunner(stop_after=0)
    kwargs = {
        "ontology": ontology_file,
        "template": TEMPLATE,
        "output": tmp_path,
        "model_identities": {"a": "fake", "b": "fake"},
        "passage_gold": {},
        "lookup_modes": {"a": "inline"},
        "relocate": True,
    }
    run_panel([doc], {"a": first, "b": second}, **kwargs)
    report_path = tmp_path / "panel-report.json"
    first_report = report_path.read_bytes()
    first_checkpoint = path.read_bytes()
    (job_path,) = (tmp_path / "jobs").glob("*.json")
    first_job = job_path.read_bytes()
    report = json.loads(first_report)
    assert report["coverage"] == {"complete": 0, "total": 1}
    replies = report["documents"]["doc-0"]["replies"]
    assert replies["a"]["located"] == 1 and not replies["a"]["succeeded"]
    assert replies["b"]["located"] == 0 and not replies["b"]["succeeded"]
    assert {reply["error"] for reply in replies.values()} == {"unverified"}
    metadata = json.loads(first_job)["cache"]["job"]["result"]["metadata"]
    assert metadata["review_source"]["reply_completion"] == {"a": None, "b": None}
    before = json.loads(fixture.read_bytes())["replies"]
    after = json.loads(path.read_bytes())["replies"]
    assert {name: reply["raw_reply"] for name, reply in before.items()} == {
        name: reply["raw_reply"] for name, reply in after.items()
    }
    run_panel([doc], {"a": first, "b": second}, **kwargs)
    assert report_path.read_bytes() == first_report
    assert path.read_bytes() == first_checkpoint
    assert job_path.read_bytes() == first_job
    assert list((tmp_path / "jobs").glob("*.json")) == [job_path]
    with pytest.raises(ValueError, match="checkpoint input changed"):
        run_panel([doc], {"a": first, "b": second}, **{**kwargs, "template": TEMPLATE + " changed"})


@pytest.mark.parametrize("inline_failed", [False, True])
def test_resume_older_checkpoint_reuses_verified_original_prompt_and_table(
    ontology_file, tmp_path, inline_failed
):
    import hashlib

    from run_panel_tag import run_panel

    doc = document(text="§ 12 Claim")
    fixture = Path(__file__).parent / "fixtures/spanbench/panel_checkpoint_730cfed.json"
    snapshot = json.loads(fixture.read_text())
    if inline_failed:
        replies = snapshot["replies"]
        replies["a"], replies["b"] = replies["b"], replies["a"]
        # Keep the successful peer as source b, as originally written for this variant.
        replies["b"]["tags"][0]["sources"] = ["b"]
        replies["b"]["tags"][0]["lineage"][0]["source"] = "b"
    checkpoints = tmp_path / "checkpoints"
    checkpoints.mkdir()
    path = checkpoints / f"{hashlib.sha256(doc.document_id.encode()).hexdigest()}.json"
    path.write_text(json.dumps(snapshot))
    claim = {**TAG, "concept": "https://folio.openlegalstandard.org/Rclaim"}
    section = {**TAG, "concept": "https://folio.openlegalstandard.org/Rsection", "quote": "§ 12"}
    inline_retry = FakeRunner([claim, section] if inline_failed else claim)
    mcp_retry = FakeRunner(claim if inline_failed else [claim, section])
    run_panel(
        [doc], {"a": inline_retry, "b": mcp_retry},
        ontology=ontology_file, template=TEMPLATE, output=tmp_path,
        model_identities={"a": "fake", "b": "fake"}, passage_gold={}, lookup_modes={"a": "inline"},
    )
    (inline_prompt,) = inline_retry.prompts
    (mcp_prompt,) = mcp_retry.prompts
    after = json.loads(path.read_text())
    assert after["fingerprint"] == snapshot["fingerprint"]
    assert "| https://folio.openlegalstandard.org/Rclaim | Claim |" in inline_prompt
    assert "| https://folio.openlegalstandard.org/Rsection |" not in inline_prompt
    assert "| IRI |" not in mcp_prompt
    assert all(reply["collection"]["harness_version"] == HARNESS_VERSION for reply in after["replies"].values())
    if inline_failed:
        assert after["replies"]["a"]["dropped_outside_candidates"] == 1
    else:
        assert len(after["replies"]["b"]["tags"]) == 2


@pytest.mark.parametrize(
    ("text", "label", "legacy_option"),
    [("§ Claim", "§", "include_punctuation_only"), ("a-b Claim", "-", "include_in_word_punctuation")],
    ids=["36751e9", "a282b93"],
)
def test_resume_checkpoint_from_before_punctuation_only_candidates(
    ontology_file, tmp_path, monkeypatch, text, label, legacy_option
):
    from functools import partial

    import run_panel_tag as panel

    # Add the punctuation as an alternate so the snapshot can also match the word label.
    ontology_file.write_text(ontology_file.read_text().replace(
        "<skos:altLabel>Rule (c)</skos:altLabel>",
        f"<skos:altLabel>Rule (c)</skos:altLabel><skos:altLabel>{label}</skos:altLabel>",
    ))
    doc = document(text=text)
    claim = {**TAG, "concept": "https://folio.openlegalstandard.org/Rclaim"}
    section = {**TAG, "concept": "https://folio.openlegalstandard.org/Rsection", "quote": label}
    failed, peer = FakeRunner({**claim, "quote": "Other"}), FakeRunner(claim)
    kwargs = {
        "ontology": ontology_file, "template": TEMPLATE, "output": tmp_path,
        "model_identities": {"a": "fake", "b": "fake"}, "passage_gold": {},
        "lookup_modes": {"a": "inline"},
    }
    with monkeypatch.context() as previous:
        previous.setattr(
            panel, "inline_candidates", partial(panel.inline_candidates, **{legacy_option: False})
        )
        panel.run_panel([doc], {"a": failed, "b": peer}, **kwargs)
    assert "| https://folio.openlegalstandard.org/Rsection |" not in failed.prompts[0]
    (checkpoint,) = (tmp_path / "checkpoints").glob("*.json")
    old = json.loads(checkpoint.read_bytes())
    for reply in old["replies"].values():
        del reply["placement_version"]
    checkpoint.write_text(json.dumps(old))

    retry = FakeRunner([claim, section])
    panel.run_panel([doc], {"a": retry, "b": peer}, **kwargs)
    assert retry.prompts == failed.prompts
    assert len(peer.prompts) == 1
    report = json.loads((tmp_path / "panel-report.json").read_text())
    assert report["documents"]["doc-0"]["replies"]["a"]["dropped_outside_candidates"] == 1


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
            "quote": "asserted",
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


def test_panel_job_completion_distinguishes_failed_replies_from_zero_tags(owl_file, tmp_path, monkeypatch):
    import run_panel_tag as panel
    from run_review_plan import build_review_plan

    monkeypatch.setattr(panel, "load_snapshot", lambda _: (None, HASH))
    prompts = []

    @single_object_runner
    def run(prompt, cwd):
        prompts.append(prompt)
        assert "family" not in prompt and "filing" not in prompt
        if "doc-0" in prompt:
            return collected_reply('{"tags": [], "error": "unavailable"}')
        return FakeRunner([])(prompt, cwd)

    failed = SpanDocument(document_id="doc-0", document_type="brief", text="Claim", family="filing")
    output = tmp_path / "panel"
    panel.run_panel(
        [failed, document(1, "Claim")],
        {"a": run, "b": run},
        ontology=owl_file,
        template=TEMPLATE,
        output=output,
        model_identities={"a": "fake", "b": "fake"},
        passage_gold={},
    )
    assert len(prompts) == 4
    plan = build_review_plan(output, budget=10)
    failed_stats = plan["documents"]["doc-0"]
    empty_stats = plan["documents"]["doc-1"]
    assert failed_stats["tag_counts"] == empty_stats["tag_counts"] == {
        "agreed": 0, "single_source": 0, "disagreement": 0,
    }
    assert failed_stats["family"] == "filing"
    assert empty_stats["family"] == "doc-1"
    assert failed_stats["reply_completion"] == {"a": False, "b": False}
    assert empty_stats["reply_completion"] == {"a": True, "b": True}
    assert plan["incomplete"] == ["doc-0"]
    assert plan["review_queue"] == []
    for path in (output / "jobs").glob("*.json"):
        marker = json.loads(path.read_bytes())["cache"]["job"]["result"]["metadata"]["review_source"]
        assert marker["reply_completion"] == plan["documents"][marker["document_id"]]["reply_completion"]


@pytest.mark.parametrize(
    ("raw_reply", "error"),
    [
        ('{"tags": "not an array"}', "invalid_response"),
        ('{"tags": [], "error": "lookup approval unavailable"}', "reported_error"),
    ],
    ids=["invalid-response", "reported-error"],
)
def test_invalid_reply_retries_only_failed_source_and_excludes_incomplete_pair(
    ontology_file, tmp_path, raw_reply, error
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

    @single_object_runner
    def failed_first(prompt, cwd):
        if "doc-0" in prompt:
            return collected_reply(raw_reply)
        return FakeRunner(voted)(prompt, cwd)

    report = run(failed_first)
    assert report["agreement"]["tp"] == 1
    assert report["agreement"]["fp"] == report["agreement"]["fn"] == 0
    assert report["documents"]["doc-0"]["agreement"] is None
    replies = report["documents"]["doc-0"]["replies"]
    assert not replies["b"]["succeeded"] and replies["b"]["error"] == error
    assert replies["a"]["succeeded"] and replies["a"]["located"] == 1
    job_id = report["documents"]["doc-0"]["job_id"]
    job = json.loads((output / "jobs" / f"{job_id}.json").read_text())["cache"]["job"]
    assert job["result"]["metadata"]["reply_completion"] == {"a": True, "b": False}
    assert any(
        json.loads(path.read_text())["replies"]["b"]["raw_reply"] == raw_reply
        for path in (output / "checkpoints").glob("*.json")
    )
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


def test_report_counts_identical_context_as_ambiguous_by_source_and_document(
    ontology_file, tmp_path
):
    from run_panel_tag import run_panel

    voted = {**TAG, "concept": "https://folio.openlegalstandard.org/Rclaim"}
    tags = [
        {**voted, "before": "A ", "after": " here"},
        {**voted, "quote": "Missing"},
        {**voted, "quote": "Other", "concept": "unknown"},
        {**voted, "quote": "Other"},
    ]
    run_panel(
        [document(text="A Claim here. A Claim here. Other.")],
        {"a": FakeRunner(tags), "b": FakeRunner(tags[-1])},
        ontology=ontology_file,
        template=TEMPLATE,
        output=tmp_path,
        model_identities={"a": "fake", "b": "fake"},
        passage_gold={},
    )
    report = json.loads((tmp_path / "panel-report.json").read_text())
    expected = {
        "tags_returned": 4,
        "located": 1,
        "dropped_ambiguous": 1,
        "dropped_unlocatable": 1,
        "dropped_unknown_concept": 1,
    }
    replies = report["documents"]["doc-0"]["replies"]
    assert {key: replies["a"][key] for key in expected} == expected
    assert [replies["b"][key] for key in expected] == [1, 1, 0, 0, 0]
    assert {key: report["tag_counts_by_source"]["a"][key] for key in expected} == expected
    assert report["coverage"] == {"complete": 1, "total": 1}
    (job_file,) = (tmp_path / "jobs").glob("*.json")
    annotations = json.loads(job_file.read_text())["cache"]["job"]["result"]["annotations"]
    assert [annotation["span"]["text"] for annotation in annotations] == ["Other"]


def test_cli_relocates_stored_raw_reply_to_identical_output(ontology_file, tmp_path, monkeypatch):
    import sys

    import run_panel_tag

    cli = run_panel_tag
    assert cli.DEFAULT_TEMPLATE.name == "prompt_template_v2.md"
    template = cli.DEFAULT_TEMPLATE.read_text()
    assert "one tag per occurrence" in template
    assert "The harness computes offsets." in template
    voted = {**TAG, "quote": "force claim", "concept": "https://folio.openlegalstandard.org/Rclaim"}
    text = "A force\nclaim"
    doc = document(text=text)
    docs_path = tmp_path / "documents.json"
    docs_path.write_text(json.dumps([doc.model_dump()]))
    output = tmp_path / "out"
    cli.run_panel(
        [doc],
        {"claude": FakeRunner(voted), "codex": FakeRunner(voted)},
        ontology=ontology_file,
        template=template,
        output=output,
        model_identities={"claude": "fake", "codex": "fake"},
        passage_gold={},
    )
    report = output / "panel-report.json"
    (job,) = (output / "jobs").glob("*.json")
    (checkpoint,) = (output / "checkpoints").glob("*.json")
    before = {path: path.read_bytes() for path in (report, job, checkpoint)}
    saved = json.loads(before[checkpoint])
    for reply in saved["replies"].values():
        assert reply["raw_reply"] == json.dumps({"tags": [voted]})
        assert reply["tags"][0]["text"] == "force\nclaim"
        reply["tags"] = []
    checkpoint.write_text(json.dumps(saved))
    report.unlink()
    job.unlink()

    @single_object_runner
    def unexpected_call(*args):
        pytest.fail("relocation must not call a panel runner")

    monkeypatch.setattr(cli, "LookupClaudeRunner", lambda _: unexpected_call)
    monkeypatch.setattr(cli, "LookupCodexRunner", lambda _: unexpected_call)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "run_panel_tag",
            "--relocate",
            "--documents",
            str(docs_path),
            "--ontology",
            str(ontology_file),
            "--output",
            str(output),
            "--claude-model",
            "fake",
            "--codex-model",
            "fake",
        ],
    )
    cli.main()
    assert {path: path.read_bytes() for path in before} == before


def test_success_is_checkpointed_before_the_other_runner_is_interrupted(tmp_path):
    first = FakeRunner()
    docs = [document()]
    output = tmp_path / "out"
    with pytest.raises(InterruptedError):
        collect(docs, first, FakeRunner(stop_after=0), output)
    (checkpoint,) = output.glob("*.json")
    saved = json.loads(checkpoint.read_text())["replies"]
    assert saved["first"]["collection"]["harness_version"] == HARNESS_VERSION
    assert "second" not in saved
    replacement = FakeRunner()
    (resumed,) = collect(docs, first, replacement, output)
    assert len(first.prompts) == len(replacement.prompts) == 1
    assert all(reply.error is None for reply in resumed.replies.values())


def test_launcher_rejects_second_ontology_option(owl_file, tmp_path):
    import subprocess

    from folio_eval.panel_tag import lookup_workspace

    other = tmp_path / "other.owl"
    other.write_text(owl_file.read_text().replace("Rclaim", "Rreplacement"))
    with lookup_workspace(owl_file, tmp_path / "lookup") as cwd:
        rejected = subprocess.run(
            [
                "./folio-lookup",
                "card",
                "https://folio.openlegalstandard.org/Rreplacement",
                "--ontology",
                str(other),
            ],
            cwd=cwd,
            capture_output=True,
            text=True,
            check=False,
        )
    assert rejected.returncode == 2
    assert not rejected.stdout


@pytest.mark.parametrize("provider", ["claude", "codex"])
def test_runner_subprocess_can_only_look_up_the_pinned_snapshot(
    provider, ontology_file, tmp_path, monkeypatch
):
    import sys

    from folio_eval.panel_tag import LookupClaudeRunner, LookupCodexRunner, lookup_workspace

    output = tmp_path / "out"
    checkpoints = output / "checkpoints"
    checkpoints.mkdir(parents=True)
    prior = checkpoints / "prior.json"
    prior.write_text("earlier panel reply")
    exe = tmp_path / provider
    exe.write_text(
        f"#!{sys.executable}\n"
        + """
import json, os, subprocess, sys
from pathlib import Path

assert "PANEL_TEST_UNRELATED" not in os.environ
expected_auth = "ANTHROPIC_API_KEY" if Path(sys.argv[0]).name == "claude" else "OPENAI_API_KEY"
assert os.environ[expected_auth] == "synthetic test value"
assert not ({"OPENAI_API_KEY", "ANTHROPIC_API_KEY"} - {expected_auth}) & os.environ.keys()
argv = sys.argv[1:]
assert sorted(p.name for p in Path.cwd().iterdir()) == ["FOLIO.owl", "folio-lookup"]
if Path(sys.argv[0]).name == "claude":
    assert argv[argv.index("--tools") + 1] == ""
    assert "--strict-mcp-config" in argv
    config = json.loads(argv[argv.index("--mcp-config") + 1])["mcpServers"]["folio"]
    command, args = config["command"], config["args"]
else:
    assert "shell_tool" in [argv[i+1] for i, value in enumerate(argv[:-1]) if value == "--disable"]
    command = json.loads(next(value.split("=", 1)[1] for value in argv
                              if value.startswith("mcp_servers.folio.command=")))
    args = json.loads(next(value.split("=", 1)[1] for value in argv
                           if value.startswith("mcp_servers.folio.args=")))
assert command == "/usr/bin/env" and args[0] == "-i"
requests = [
    {"jsonrpc":"2.0","id":0,"method":"initialize","params":{"protocolVersion":"2024-11-05"}},
    {"jsonrpc":"2.0","method":"notifications/initialized"},
    {"jsonrpc":"2.0","id":1,"method":"tools/list"},
    {"jsonrpc":"2.0","id":2,"method":"tools/call","params":{
        "name":"shell","arguments":{"command":"cat ../checkpoints/prior.json"}}},
    {"jsonrpc":"2.0","id":4,"method":"tools/call","params":{
        "name":"lookup","arguments":{"operation":"search","query":"Claim","ontology":"other.owl"}}},
    {"jsonrpc":"2.0","id":3,"method":"tools/call","params":{
        "name":"lookup","arguments":{"operation":"search","query":"Claim","limit":1}}},
]
response = subprocess.check_output(
    [command, *args], text=True, input="".join(json.dumps(row) + "\\n" for row in requests)
)
assert "earlier panel reply" not in response
by_id = {row["id"]: row for row in map(json.loads, response.splitlines())}
tools = by_id[1]["result"]["tools"]
assert [tool["name"] for tool in tools] == ["lookup"]
assert set(tools[0]["inputSchema"]["properties"]) == {"operation", "query", "limit"}
assert by_id[2]["result"]["isError"]
assert by_id[4]["result"]["isError"]
payload = json.loads(by_id[3]["result"]["content"][0]["text"])
assert len(payload["concepts"]) == 1 and payload["concepts"][0]["iri"].endswith("Rclaim")
assert "doc-1" in sys.stdin.read()
if Path(sys.argv[0]).name == "claude":
    print(json.dumps({"type":"result","subtype":"success","is_error":False,"result":'{"tags":[]}'}))
else:
    print(json.dumps({"type":"turn.started"}))
    print(json.dumps({"type":"item.completed","item":{"type":"agent_message","text":'{"tags":[]}'}}))
    print(json.dumps({"type":"turn.completed"}))
"""
    )
    exe.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path), prepend=":")
    monkeypatch.setenv("PANEL_TEST_UNRELATED", "unrelated synthetic value")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "synthetic test value")
    monkeypatch.setenv("OPENAI_API_KEY", "synthetic test value")
    runners = {"claude": LookupClaudeRunner("fake"), "codex": LookupCodexRunner("fake")}
    with lookup_workspace(ontology_file, output) as cwd:
        assert json.loads(runners[provider]("tag doc-1", cwd).events) == {"tags": []}
        assert output.resolve() not in cwd.parents
    assert prior.read_text() == "earlier panel reply"


def test_billing_sources_scope_classes_and_properties_to_narrative(
    ontology_file, tmp_path, monkeypatch
):
    import sys

    import run_panel_tag

    root = "https://folio.openlegalstandard.org/"
    votes = (
        [
            {**TAG, "quote": "Plea", "concept": root + "Rplea", "layer": layer}
            for layer in ("class", "individual")
        ]
        + [
            {
                **TAG,
                "quote": "asserted",
                "before": before,
                "after": after,
                "concept": root + "Rasserted",
                "layer": "property",
            }
            for before, after in (("Plea ", "\n"), ("\n", " Claim"))
        ]
        + [{**TAG, "concept": root + "Rclaim"}]
    )
    runners = {"a": FakeRunner(votes), "b": FakeRunner(votes)}
    monkeypatch.setattr(run_panel_tag, "LookupClaudeRunner", lambda _: runners["a"])
    monkeypatch.setattr(run_panel_tag, "LookupCodexRunner", lambda _: runners["b"])
    documents = tmp_path / "documents.json"
    documents.write_text(json.dumps([document(text="Plea asserted\nasserted Claim").model_dump()]))
    sources = tmp_path / "sources.json"
    sources.write_text(json.dumps({"doc-0": [[14, 28]]}))
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "run_panel_tag",
            "--documents",
            str(documents),
            "--ontology",
            str(ontology_file),
            "--output",
            str(tmp_path / "out"),
            "--claude-model",
            "fake",
            "--codex-model",
            "fake",
            "--sources",
            str(sources),
        ],
    )
    run_panel_tag.main()
    for runner in runners.values():
        assert "narrative" in runner.prompts[0] and "14" in runner.prompts[0]
        assert "individual" in runner.prompts[0]
    (path,) = (tmp_path / "out" / "jobs").glob("*.json")
    result = json.loads(path.read_text())["cache"]["job"]["result"]
    assert [row["span"]["start"] for row in result["annotations"]] == [23]
    assert [row["span"]["start"] for row in result["properties"]] == [14]
    assert [row["span"]["start"] for row in result["individuals"]] == [0]


def test_panel_report_counts_agreement_and_review_priority_by_layer(ontology_file, tmp_path):
    from run_panel_tag import run_panel

    claim = "https://folio.openlegalstandard.org/Rclaim"
    prop = "https://folio.openlegalstandard.org/Rasserted"
    doc = document(text="Claim filed")
    individual = {**TAG, "layer": "individual", "concept": claim}
    first = FakeRunner([
        {**TAG, "concept": claim},
        {**TAG, "layer": "property", "quote": "filed", "concept": prop},
        individual,
    ])
    second = FakeRunner([{**TAG, "concept": claim}, {**individual, "concept": None}])
    run_panel(
        [doc], {"a": first, "b": second}, ontology=ontology_file, template=TEMPLATE, output=tmp_path,
        model_identities={"a": "fake", "b": "fake"}, passage_gold={},
    )
    report = json.loads((tmp_path / "panel-report.json").read_text())
    expected = {
        "class": {"agreed": 1, "single_source": 0, "disagreement": 0},
        "property": {"agreed": 0, "single_source": 1, "disagreement": 0},
        "individual": {"agreed": 0, "single_source": 0, "disagreement": 2},
    }
    assert report["tag_counts_by_layer"] == report["documents"][doc.document_id]["tag_counts_by_layer"] == expected


def test_v3_policy_blocks_proposed_rules_and_binds_the_digest(owl_file, tmp_path, monkeypatch, capsys):
    import hashlib

    import run_panel_tag as cli

    policy_path = Path("eval/spanbench/policy_v1.json")
    prompt_path = Path("eval/spanbench/h0/prompt_template_v3.md")
    docs = tmp_path / "docs.json"
    docs.write_text(json.dumps([document().model_dump(mode="json")]))
    output = tmp_path / "panel"
    runners = {source: FakeRunner([]) for source in ("claude", "codex")}
    monkeypatch.setattr(cli, "load_snapshot", lambda _: (None, HASH))
    monkeypatch.setattr(cli, "LookupClaudeRunner", lambda _: runners["claude"])
    monkeypatch.setattr(cli, "LookupCodexRunner", lambda _: runners["codex"])
    argv = [
        "run_panel_tag", "--documents", str(docs), "--ontology", str(owl_file),
        "--output", str(output), "--claude-model", "fake", "--codex-model", "fake",
        "--prompt", str(prompt_path),
    ]
    monkeypatch.setattr(sys, "argv", argv)
    with pytest.raises(SystemExit) as refused:
        cli.main()
    assert refused.value.code == 2
    assert "--allow-proposed-policy" in capsys.readouterr().err
    assert not output.exists()
    assert all(not runner.prompts for runner in runners.values())

    monkeypatch.setattr(sys, "argv", [*argv, "--allow-proposed-policy"])
    cli.main()
    raw_policy = policy_path.read_bytes()
    digest = hashlib.sha256(raw_policy).hexdigest()
    for runner in runners.values():
        (prompt,) = runner.prompts
        block = prompt.split("<tagging-policy>\n", 1)[1].split("\n</tagging-policy>", 1)[0]
        for key, rule in json.loads(raw_policy).items():
            assert rule["status"] == "proposed"
            assert f"{key}: {rule['rule']}" in block
    report = json.loads((output / "panel-report.json").read_text())
    assert report["policy_sha256"] == digest
    assert (report["prompt_template"], report["policy_status"]) == ("v3", "proposed")
    (job,) = (output / "jobs").glob("*.json")
    marker = json.loads(job.read_text())["cache"]["job"]["result"]["metadata"]["review_source"]
    assert marker["policy_sha256"] == digest
    assert (marker["prompt_template"], marker["policy_status"]) == ("v3", "proposed")
    _, _, template_body = prompt_path.read_text().partition("\n")
    assert marker["prompt_template_sha256"] == hashlib.sha256(template_body.encode()).hexdigest()
    assert report["prompt_template_sha256"] == marker["prompt_template_sha256"]

    # An approval changes the policy pin even when the exact prompt rules stay the same.
    policy = json.loads(raw_policy)
    for rule in policy.values():
        rule["status"] = "approved"
    approved = tmp_path / "approved.json"
    approved.write_text(json.dumps(policy))
    monkeypatch.setattr(cli, "DEFAULT_POLICY", approved)
    monkeypatch.setattr(sys, "argv", [*argv, "--relocate"])
    with pytest.raises(ValueError, match="checkpoint input changed"):
        cli.main()

    monkeypatch.setattr(sys, "argv", [str(tmp_path / "approved-panel") if arg == str(output) else arg for arg in argv])
    cli.main()
    approved_report = json.loads((tmp_path / "approved-panel" / "panel-report.json").read_text())
    assert approved_report["policy_sha256"] == hashlib.sha256(approved.read_bytes()).hexdigest()
    assert approved_report["policy_status"] == "approved"
    assert approved_report["prompt_template_sha256"] == marker["prompt_template_sha256"]
    assert all(runner.prompts[0] == runner.prompts[1] for runner in runners.values())


@pytest.mark.parametrize("tamper", ["answer", "provider"])
def test_checkpoint_evidence_is_bound_to_answer_and_expected_provider(tmp_path, monkeypatch, tamper):
    import hashlib

    from folio_eval import panel_tag

    answer = '{"tags":[]}'
    envelope = {"type": "result", "subtype": "success", "is_error": False, "result": answer}
    monkeypatch.setattr(panel_tag, "_run_cli", lambda *_: json.dumps(envelope))
    runner = panel_tag.LookupClaudeRunner("fake", lookup_mode="inline")
    out = tmp_path / "checkpoint"
    collect([document()], FakeRunner([]), runner, out)
    (checkpoint,) = out.glob("*.json")
    saved = json.loads(checkpoint.read_text())
    row = saved["replies"]["second"]
    if tamper == "answer":
        row["raw_reply"] = json.dumps({"tags": [TAG]})
    else:
        row["collection"]["completion"] = {
            "kind": "event_stream", "turn_number": 1,
            "answer_sha256": hashlib.sha256(answer.encode()).hexdigest(),
        }
    checkpoint.write_text(json.dumps(saved))

    (rebuilt,) = tuple(collect_panel(
        [document()], {"first": FakeRunner(stop_after=0), "second": runner},
        template=TEMPLATE, cwd=tmp_path, checkpoint_dir=out, ontology_sha256=HASH,
        concept_exists=concept_exists, relocate=True,
    ))
    assert rebuilt.replies["first"].completion("single_object") is True
    assert rebuilt.replies["second"].completion("single_object") is None
    assert rebuilt.replies["second"].error == "unverified"

    (resumed,) = collect([document()], FakeRunner(stop_after=0), runner, out)
    assert resumed.replies["second"].raw_reply == answer
    assert resumed.replies["second"].completion("single_object") is True


def test_wrapped_provider_without_kind_is_refused_before_checkpoint_access(tmp_path, monkeypatch):
    from functools import partial

    from folio_eval import panel_tag

    out = tmp_path / "checkpoints"
    wrapped = partial(panel_tag.LookupClaudeRunner("fake", lookup_mode="inline"))
    with pytest.raises(ValueError, match=r"second.*collection_kind"):
        collect([], FakeRunner(stop_after=0), wrapped, out)
    assert not out.exists()

    events = [
        {"type": "turn.started"},
        {"type": "item.completed", "item": {"type": "agent_message", "text": '{"tags":[]}'}},
        {"type": "turn.completed"},
    ]
    doc = document()
    monkeypatch.setattr(panel_tag, "_run_cli", lambda *_: "\n".join(map(json.dumps, events)))
    collect([doc], FakeRunner([]), panel_tag.LookupCodexRunner("fake", lookup_mode="inline"), out)
    (path,) = out.glob("*.json")
    before = path.read_bytes()
    with pytest.raises(ValueError, match=r"second.*collection_kind"):
        collect([doc], FakeRunner(stop_after=0), wrapped, out)
    assert path.read_bytes() == before


@pytest.mark.parametrize("cached_tags", ["edited", "invalid"])
def test_resume_reparses_verified_answer_instead_of_trusting_cached_tags(tmp_path, cached_tags):
    out = tmp_path / "checkpoints"
    doc = document()
    collect([doc], FakeRunner(), FakeRunner(), out)
    (path,) = out.glob("*.json")
    saved = json.loads(path.read_text())
    reply = saved["replies"]["second"]
    reply["tags"][0]["confidence"] = 0.01
    if cached_tags == "invalid":
        reply["tags"] = ["stale schema"]
        # Version 3 collection evidence remains valid on a version 4 resume.
        reply["harness_version"] = reply["collection"]["harness_version"] = 3
    path.write_text(json.dumps(saved))

    (resumed,) = collect([doc], FakeRunner(stop_after=0), FakeRunner(stop_after=0), out)
    assert resumed.replies["second"].tags[0].confidence == TAG["confidence"]
    assert json.loads(path.read_text())["replies"]["second"]["tags"][0]["confidence"] == TAG["confidence"]
