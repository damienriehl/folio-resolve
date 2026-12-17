import json
from pathlib import Path

import pytest
from folio_eval.span_schema import SpanAnnotation, SpanDocument
from folio_eval.span_score import Counts, project_passages, score_passages, score_spans
from folio_eval.synthesize import SyntheticItem
from pydantic import ValidationError

DOC = SpanDocument(document_id="one", document_type="complaint", text="Excessive Force Claim")


def tag(concept="force", start=0, end=21, layer="class", document_id="one"):
    return SpanAnnotation(
        document_id=document_id, start=start, end=end, layer=layer, concept=concept, confidence=0.9
    )


def score(predicted, gold, documents=(DOC,)):
    return score_spans(
        predicted,
        gold,
        documents,
        neighbors=lambda c: {"force": {"parent", "child"}}.get(c, set()),
        has_definition=lambda c: c != "undefined",
    )


def test_nested_class_and_property_both_hit():
    tags = [tag(), tag("asserted", 16, 21, "property")]
    report = score(tags, tags)
    for table in (report.strict, report.lenient):
        assert table.overall == Counts(tp=2)
        assert table.by_layer["class"] == table.by_layer["property"] == Counts(tp=1)
        assert table.by_document_type["complaint"] == Counts(tp=2)


def test_one_word_short_hits_leniently_only():
    report = score([tag(end=15)], [tag()])
    assert report.strict.overall == Counts(fp=1, fn=1)
    assert report.lenient.overall == Counts(tp=1)


@pytest.mark.parametrize(
    ("concept", "hit"), [("parent", True), ("child", True), ("grandparent", False)]
)
def test_only_immediate_parent_or_child_earns_credit(concept, hit):
    report = score([tag(concept)], [tag()])
    assert report.strict.overall == Counts(fp=1, fn=1)
    assert report.lenient.overall == (Counts(tp=1) if hit else Counts(fp=1, fn=1))


def test_class_cannot_match_property():
    report = score([tag()], [tag(layer="property")])
    assert report.strict.overall == report.lenient.overall == Counts(fp=1, fn=1)


def test_duplicate_prediction_counts_once():
    report = score([tag(), tag()], [tag()])
    assert report.strict.overall == report.lenient.overall == Counts(tp=1)


def test_no_definition_split_uses_gold_for_lenient_hit():
    report = score_spans(
        [tag("parent")],
        [tag("undefined")],
        [DOC],
        neighbors=lambda _: {"parent"},
        has_definition=lambda c: c != "undefined",
    )
    assert report.strict.by_definition["no_definition"] == Counts(fn=1)
    assert report.lenient.by_definition["no_definition"] == Counts(tp=1)
    assert report.lenient.by_definition["has_definition"] == Counts()


def test_empty_predictions_have_zero_recall():
    report = score([], [tag()])
    assert report.strict.overall.recall == report.lenient.overall.recall == 0
    assert report.strict.overall == Counts(fn=1)


def test_ten_tag_fixture_uses_maximum_one_to_one_matching():
    second = SpanDocument(document_id="two", document_type="motion", text=DOC.text)
    gold = [
        tag(end=10),
        tag(start=9, end=15),
        tag("undefined", 16, 21),
        tag("person", 0, 8, "individual", "two"),
        tag("missing", 8, 15, "class", "two"),
    ]
    predicted = [
        tag(start=3, end=12),
        tag(start=5, end=9),
        tag("undefined", 16, 21),
        tag("person", 0, 8, "individual", "two"),
        tag("other", 8, 15, "property", "two"),
    ]
    report = score(predicted, gold, (DOC, second))
    assert report.strict.overall == Counts(tp=2, fp=3, fn=3)
    assert report.lenient.overall == Counts(tp=4, fp=1, fn=1)
    assert report.lenient.overall.f1 == pytest.approx(0.8)
    assert report.lenient.by_document_type == {"complaint": Counts(tp=3), "motion": Counts(1, 1, 1)}
    assert report.lenient.by_definition == {
        "has_definition": Counts(3, 1, 1),
        "no_definition": Counts(1),
    }


def test_benchmark_projection_uses_existing_strict_gold():
    path = Path(__file__).resolve().parents[1] / "eval/synthetic/corpus_v1.jsonl"
    for line in path.read_text().splitlines():
        item = SyntheticItem.from_json(json.loads(line))
        if item.is_scoreable:
            break
    correct = min(item.gold_iris)
    predictions = [
        tag(correct, 0, 4, document_id=item.item_id),
        tag(correct, 5, 9, document_id=item.item_id),
        tag("unrelated", 0, 4, document_id=item.item_id),
    ]
    assert project_passages(predictions) == {item.item_id: {correct, "unrelated"}}
    assert score_passages(predictions, {item.item_id: item.gold_iris}) == Counts(
        tp=1,
        fp=1,
        fn=len(item.gold_iris) - 1,
    )


def test_span_schema_rejects_invalid_offsets_and_confidence():
    with pytest.raises(ValidationError):
        tag(start=5, end=5)
    with pytest.raises(ValidationError):
        SpanAnnotation.model_validate({**tag().model_dump(), "confidence": 1.1})
    with pytest.raises(ValueError, match="out of bounds"):
        score([tag(end=22)], [])


def test_maximum_matching_keeps_exact_pair_and_undefined_concept():
    predicted = [tag("C", 1, 3), tag("A", 1, 4), tag("A", 3, 4)]
    gold = [tag("A", 1, 2), tag("A", 1, 4), tag("B", 1, 4), tag("C", 1, 4)]
    chain = {"A": {"B"}, "B": {"A", "C"}, "C": {"B"}}
    report = score_spans(
        predicted, gold, [DOC], neighbors=chain.__getitem__, has_definition=lambda c: c != "C"
    )
    assert report.lenient.overall == Counts(tp=3, fn=1)
    assert report.lenient.by_definition["no_definition"] == Counts(tp=1)


def test_exact_pair_yields_when_breaking_it_increases_cardinality():
    predicted = [tag("A", 1, 4), tag("B", 3, 4)]
    gold = [tag("A", 1, 4), tag("A", 1, 2)]
    report = score_spans(
        predicted, gold, [DOC], neighbors=lambda _: {"B"}, has_definition=lambda _: True
    )
    assert report.strict.overall == Counts(tp=1, fp=1, fn=1)
    assert report.lenient.overall == Counts(tp=2)


def test_review_export_gold_excludes_untouched_and_rejected_rows():
    untouched = tag("panel")
    confirmed = tag("confirmed", 0, 3).model_copy(update={"reviewer_verdict": "confirmed"})
    swapped = SpanAnnotation.model_validate(
        {**tag("old", 4, 8).model_dump(), "reviewer_verdict": "swapped", "final_concept": "new"}
    )
    rejected = tag("rejected", 9, 13).model_copy(update={"reviewer_verdict": "rejected"})
    kwargs = {"neighbors": lambda _: set(), "has_definition": lambda _: True}
    guesses = [untouched, confirmed, tag("new", 4, 8), rejected]
    adjudicated = score_spans(
        guesses, [untouched, confirmed, swapped, rejected], [DOC], gold_mode="review", **kwargs
    )
    assert adjudicated.strict.overall == Counts(tp=2, fp=2)
    assert score_spans([untouched], [untouched], [DOC], **kwargs).strict.overall == Counts(tp=1)


@pytest.mark.parametrize("mismatched_side", ["prediction", "gold"])
def test_span_score_validates_any_supplied_quote_against_document(mismatched_side):
    document = DOC.model_copy(update={"text": "Claim"})
    predicted = tag(end=5).model_copy(update={"text": "Claim"})
    gold = tag(end=5)
    assert score([predicted], [gold], [document]).strict.overall == Counts(tp=1)
    wrong = predicted.model_copy(update={"text": "Other"})
    with pytest.raises(ValueError, match="quote"):
        if mismatched_side == "prediction":
            score([wrong], [gold], [document])
        else:
            score([predicted], [wrong], [document])
