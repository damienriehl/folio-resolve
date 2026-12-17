"""Reconcile two blind panel responses and measure their exact-key agreement."""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from statistics import mean

from .span_schema import (
    LAYERS,
    Layer,
    LineageStep,
    RejectedCandidate,
    ReviewPriority,
    SpanAnnotation,
    SpanKey,
)
from .span_score import Counts

PRIORITY: dict[ReviewPriority, int] = {"disagreement": 0, "single_source": 1, "agreement": 2}


@dataclass(frozen=True)
class PanelMerge:
    tags: tuple[SpanAnnotation, ...]
    agreement: Counts


def tag_counts_by_layer(tags: Iterable[SpanAnnotation]) -> dict[Layer, dict[str, int]]:
    counts = Counter((tag.layer, tag.review_priority) for tag in tags)
    return {
        layer: {
            "agreed": counts[layer, "agreement"],
            "single_source": counts[layer, "single_source"],
            "disagreement": counts[layer, "disagreement"],
        }
        for layer in LAYERS
    }


def _choice_reason(tag: SpanAnnotation, source: str) -> str:
    for step in tag.lineage:
        if step.source == source and step.reason:
            return step.reason
    return f"{source} selected this concept for the same span and layer."


def merge_panel(responses: Mapping[str, Iterable[SpanAnnotation]]) -> PanelMerge:
    if len(responses) != 2:
        raise ValueError("panel merge requires exactly two sources")
    by_key: dict[SpanKey, dict[str, SpanAnnotation]] = defaultdict(dict)
    by_location: dict[tuple[str, int, int, str], dict[str, dict[str | None, SpanAnnotation]]] = (
        defaultdict(lambda: defaultdict(dict))
    )
    sources = sorted(responses)
    for source in sources:
        for tag in responses[source]:
            current = by_key[tag.key].get(source)
            if current is None or tag.confidence > current.confidence:
                by_key[tag.key][source] = tag
                by_location[tag.key[:4]][source][tag.concept] = tag

    tags: list[SpanAnnotation] = []
    for key, votes in sorted(by_key.items()):
        chosen = next(iter(votes.values()))
        alternatives: dict[tuple[str | None, str], set[str]] = defaultdict(set)
        alternate_confidence: dict[tuple[str | None, str], float] = {}
        disagreement = False
        for source, tag in votes.items():
            for rejected in tag.rejected_candidates:
                if rejected.concept != chosen.concept:
                    alternate = (rejected.concept, rejected.reason)
                    alternatives[alternate].add(source)
                    if rejected.confidence is not None:
                        alternate_confidence[alternate] = rejected.confidence
            other_source = sources[1] if source == sources[0] else sources[0]
            for concept, other in by_location[key[:4]][other_source].items():
                if concept != chosen.concept and (len(votes) == 1 or len(by_key[other.key]) == 1):
                    alternate = (concept, _choice_reason(other, other_source))
                    alternatives[alternate].add(other_source)
                    alternate_confidence[alternate] = other.confidence
                    disagreement = True

        priority: ReviewPriority = "single_source"
        if len(votes) == 2:
            priority = "agreement"
        elif disagreement:
            priority = "disagreement"
        lineage = tuple(step for vote in votes.values() for step in vote.lineage)
        tags.append(
            chosen.model_copy(
                update={
                    "confidence": mean(vote.confidence for vote in votes.values()),
                    "review_priority": priority,
                    "sources": tuple(votes),
                    "rejected_candidates": tuple(
                        RejectedCandidate(
                            concept=concept, reason=reason, sources=tuple(sorted(names)),
                            confidence=alternate_confidence.get((concept, reason)),
                        )
                        for (concept, reason), names in sorted(
                            alternatives.items(), key=lambda item: (item[0][0] or "", item[0][1])
                        )
                    ),
                    "lineage": (*lineage, LineageStep(stage="panel_merge", reason=priority)),
                }
            )
        )
    first, second = (
        {key for key, votes in by_key.items() if source in votes} for source in sources
    )
    return PanelMerge(
        tuple(tags),
        Counts(len(first & second), len(first - second), len(second - first)),
    )
