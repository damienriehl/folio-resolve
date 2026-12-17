from collections import Counter

import pytest
from folio_eval.panel_merge import merge_panel
from folio_eval.span_schema import LineageStep, RejectedCandidate, SpanAnnotation


def tag(source, *, concept="force", start=0, end=21, layer="class", confidence=0.91, rejects=()):
    return SpanAnnotation(
        document_id="sample",
        start=start,
        end=end,
        layer=layer,
        concept=concept,
        confidence=confidence,
        sources=(source,),
        rejected_candidates=rejects,
        lineage=(
            LineageStep(stage="panel_tag", source=source, reason=f"{source} chose {concept}"),
        ),
    )


def test_agreements_single_sources_and_mutual_backups():
    left = [
        tag("left"),
        tag("left", concept="one", start=0, end=9),
        tag("left", concept="individual", start=10, end=15, layer="individual"),
    ]
    right = [tag("right", confidence=0.81), tag("right", concept="two", start=0, end=9)]
    report = merge_panel({"left": left, "right": right})
    assert Counter(row.review_priority for row in report.tags) == {
        "agreement": 1,
        "single_source": 1,
        "disagreement": 2,
    }
    assert report.agreement.tp == 1
    assert report.agreement.f1 == 0.4
    rows = {row.concept: row for row in report.tags}
    assert rows["force"].confidence == pytest.approx(0.86)
    assert rows["one"].confidence == 0.91
    assert rows["one"].rejected_candidates == (
        RejectedCandidate(concept="two", reason="right chose two", sources=("right",), confidence=0.91),
    )
    assert rows["two"].rejected_candidates == (
        RejectedCandidate(concept="one", reason="left chose one", sources=("left",), confidence=0.91),
    )


def test_agreed_tag_has_both_sources_and_only_one_primary():
    result = merge_panel({"left": [tag("left"), tag("left")], "right": [tag("right")]})
    assert len(result.tags) == 1
    assert result.tags[0].sources == ("left", "right")
    assert [step.reason for step in result.tags[0].lineage[:2]] == [
        "left chose force",
        "right chose force",
    ]


def test_unanimous_and_dissenting_tags_are_each_others_backups():
    result = merge_panel(
        {
            "left": [tag("left"), tag("left", concept="other")],
            "right": [tag("right")],
        }
    )
    agreed, dissent = sorted(result.tags, key=lambda tag: tag.concept)
    assert agreed.review_priority == "agreement"
    assert dissent.review_priority == "disagreement"
    assert agreed.rejected_candidates[0].concept == "other"
    assert dissent.rejected_candidates[0].sources == ("right",)


def test_model_rejections_retain_their_reasons_and_provenance():
    reason = RejectedCandidate(concept="less", reason="Too general.", sources=("left",))
    result = merge_panel({"left": [tag("left", rejects=(reason,))], "right": []})
    assert result.tags[0].rejected_candidates == (reason,)
