import logging
from importlib.util import find_spec

import pytest
from folio_eval.concept_card import (
    ConceptCard,
    concept_card,
    coverage_counts,
    coverage_markdown,
    sibling_iris,
)
from folio_eval.span_ontology import immediate_neighbors, load_snapshot

PREFIX = "https://folio.openlegalstandard.org/"


def assert_render_cap(card):
    at_cap = card.render(max_chars=len(card.render()) - 10)
    assert "Translations:" not in at_cap
    assert "Examples: A short example." in at_cap
    assert "Parent path: First branch" in at_cap
    assert "Definition: A full definition." in card.render(max_chars=1)


@pytest.fixture
def snapshot(tmp_path):
    if find_spec("folio") is None:
        pytest.skip("requires folio-python")
    path = tmp_path / "ontology.owl"
    path.write_text(
        """<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"
        xmlns:owl="http://www.w3.org/2002/07/owl#" xmlns:rdfs="http://www.w3.org/2000/01/rdf-schema#"
        xmlns:skos="http://www.w3.org/2004/02/skos/core#">
      <owl:Class rdf:about="https://folio.openlegalstandard.org/Rroot">
        <rdfs:label>First branch</rdfs:label>
      </owl:Class>
      <owl:Class rdf:about="https://folio.openlegalstandard.org/Rsecond">
        <rdfs:label>Second branch</rdfs:label>
      </owl:Class>
      <owl:Class rdf:about="https://folio.openlegalstandard.org/Rfull">
        <rdfs:label>Display label</rdfs:label>
        <skos:prefLabel>Preferred label</skos:prefLabel>
        <skos:definition>A full definition.</skos:definition>
        <skos:altLabel>Another term</skos:altLabel>
        <skos:hiddenLabel>A search hint</skos:hiddenLabel>
        <skos:example>A short example.</skos:example>
        <skos:altLabel xml:lang="fr">Une traduction longue</skos:altLabel>
        <rdfs:seeAlso rdf:resource="https://example.org/reference"/>
        <rdfs:subClassOf rdf:resource="https://folio.openlegalstandard.org/Rroot"/>
        <rdfs:subClassOf rdf:resource="https://folio.openlegalstandard.org/Rsecond"/>
      </owl:Class>
      <owl:Class rdf:about="https://folio.openlegalstandard.org/Rempty">
        <rdfs:label>Empty card</rdfs:label>
        <rdfs:subClassOf rdf:resource="https://folio.openlegalstandard.org/Rroot"/>
      </owl:Class>
      <owl:Class rdf:about="https://folio.openlegalstandard.org/Rgrandchild">
        <rdfs:label>Grandchild</rdfs:label>
        <rdfs:subClassOf rdf:resource="https://folio.openlegalstandard.org/Rempty"/>
      </owl:Class>
      <owl:ObjectProperty rdf:about="https://folio.openlegalstandard.org/Rproperty">
        <rdfs:label>relates to</rdfs:label>
        <skos:definition>A relation.</skos:definition>
      </owl:ObjectProperty>
    </rdf:RDF>""",
        encoding="utf-8",
    )
    logging.getLogger("folio.graph").setLevel(logging.ERROR)
    return path


def test_full_concept_card_renders_fields_in_order(snapshot):
    graph, _ = load_snapshot(snapshot)
    card = concept_card(graph, PREFIX + "Rfull")
    assert card.has_definition
    assert card.hidden_label == "A search hint"
    assert card.render().splitlines() == [
        "Preferred label: Preferred label",
        "Definition: A full definition.",
        "Synonyms: Another term",
        "Hidden label: A search hint",
        "Examples: A short example.",
        "Translations: fr=Une traduction longue",
        "Cross-references: https://example.org/reference",
        "Parent path: First branch",
    ]
    assert_render_cap(card)


def test_undefined_card_omits_definition(snapshot):
    graph, _ = load_snapshot(snapshot)
    card = concept_card(graph, PREFIX + "Rempty")
    assert card.has_definition is False
    assert "Definition:" not in card.render()


def test_cap_trims_translations_before_examples_and_keeps_path():
    card = ConceptCard(
        iri=PREFIX + "Rfull",
        preferred_label="Preferred label",
        definition="A full definition.",
        synonyms=("Another term",),
        hidden_label="A search hint",
        examples=("A short example.",),
        translations=(("fr", "Une traduction longue"),),
        cross_references=("https://example.org/reference",),
        parent_path=("First branch",),
    )
    assert_render_cap(card)


def test_coverage_branch_counts_reconcile_on_polyhierarchy(snapshot):
    graph, _ = load_snapshot(snapshot)
    total, branches = coverage_counts(graph)
    assert total["classes"] == 5
    assert total["definition"] == total["translations"] == 1
    assert all(total[key] == sum(branch[key] for branch in branches.values()) for key in total)
    assert branches["First branch"]["classes"] == 4
    assert branches["Second branch"]["classes"] == 1


def test_coverage_report_is_byte_identical_on_same_snapshot(snapshot):
    first = coverage_markdown(*load_snapshot(snapshot)).encode()
    second = coverage_markdown(*load_snapshot(snapshot)).encode()
    assert first == second
    assert b"Ontology SHA-256" in first


def test_depth_one_and_siblings_come_from_parent_traversal(snapshot):
    graph, _ = load_snapshot(snapshot)
    assert immediate_neighbors(graph, PREFIX + "Rroot") == {PREFIX + "Rfull", PREFIX + "Rempty"}
    assert sibling_iris(graph, PREFIX + "Rfull") == (PREFIX + "Rempty",)
    assert concept_card(graph, PREFIX + "Rproperty").definition == "A relation."


def test_two_french_alternate_labels_stay_in_translations(snapshot):
    snapshot.write_text(
        snapshot.read_text().replace(
            '<skos:altLabel xml:lang="fr">Une traduction longue</skos:altLabel>',
            '<skos:altLabel xml:lang="fr">Première traduction</skos:altLabel>'
            '<skos:altLabel xml:lang="fr">Une traduction longue</skos:altLabel>',
        ),
        encoding="utf-8",
    )
    graph, _ = load_snapshot(snapshot)
    card = concept_card(graph, PREFIX + "Rfull")
    assert card.translations == (("fr", "Première traduction"), ("fr", "Une traduction longue"))
    assert card.synonyms == ("Another term",)


def test_english_regional_alternate_label_is_a_synonym(snapshot):
    snapshot.write_text(
        snapshot.read_text().replace(
            "<skos:altLabel>Another term</skos:altLabel>",
            '<skos:altLabel xml:lang="en-GB">Legal demand</skos:altLabel>',
        ),
        encoding="utf-8",
    )
    graph, _ = load_snapshot(snapshot)
    card = concept_card(graph, PREFIX + "Rfull")
    assert card.synonyms == ("Legal demand",)
    assert card.translations == (("fr", "Une traduction longue"),)
