"""Sweep annotation boundaries to produce display segments with text offsets.

This framework-neutral primitive adapts folio-enrich's ``renderAnnotatedText``.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from itertools import pairwise

from .models import Annotation


@dataclass(frozen=True)
class RenderedSegment:
    start: int
    end: int
    text: str
    annotation_ids: tuple[str, ...]  # covering annotations, highest-confidence-first


def render_segments(text: str, annotations: list[Annotation]) -> list[RenderedSegment]:
    """Flatten overlapping annotation spans into ordered, non-overlapping display segments."""
    if not text:
        return []

    length = len(text)
    points = {0, length}
    starts: dict[int, list[int]] = defaultdict(list)
    ends: dict[int, list[int]] = defaultdict(list)
    for index, ann in enumerate(annotations):
        span = ann.span
        start = max(0, span.start)
        end = min(length, span.end)
        # Empty and reversed spans can still introduce boundaries inside the text.
        points.update((start, end))
        if start < end:
            starts[start].append(index)
            ends[end].append(index)
    ordered = sorted(point for point in points if 0 <= point <= length)

    active: set[int] = set()
    segments: list[RenderedSegment] = []
    for seg_start, seg_end in pairwise(ordered):
        active.difference_update(ends.get(seg_start, ()))
        active.update(starts.get(seg_start, ()))

        # Dedup by primary IRI, keeping the highest-confidence annotation per IRI.
        best_by_iri: dict[str, Annotation] = {}
        # Input order resolves ties and determines the first appearance of each IRI.
        for index in sorted(active):
            ann = annotations[index]
            iri = ann.primary_iri or f"__no_iri_{ann.id}"
            conf = ann.concepts[0].confidence if ann.concepts else 0.0
            existing = best_by_iri.get(iri)
            existing_conf = (
                existing.concepts[0].confidence if existing and existing.concepts else -1.0
            )
            if existing is None or conf > existing_conf:
                best_by_iri[iri] = ann
        ranked = sorted(
            best_by_iri.values(),
            key=lambda a: (a.concepts[0].confidence if a.concepts else 0.0),
            reverse=True,
        )
        segments.append(
            RenderedSegment(
                start=seg_start,
                end=seg_end,
                text=text[seg_start:seg_end],
                annotation_ids=tuple(a.id for a in ranked),
            )
        )
    return segments
