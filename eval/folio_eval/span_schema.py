"""Shared document and annotation records for the span evaluation lane."""

from __future__ import annotations

from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

Nonempty = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
Layer = Literal["class", "property", "individual"]
LAYERS: tuple[Layer, ...] = ("class", "property", "individual")
ReviewPriority = Literal["disagreement", "single_source", "agreement"]
VerdictAction = Literal["unreviewed", "confirmed", "rejected", "swapped"]
SpanKey = tuple[str, int, int, Layer, str]


class SpanRecord(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class SpanDocument(SpanRecord):
    document_id: Nonempty
    document_type: Nonempty
    text: str
    # Keep review-planning metadata out of serialized prompts and fingerprints.
    family: Nonempty | None = Field(default=None, exclude=True)


class RejectedCandidate(SpanRecord):
    concept: Nonempty | None
    reason: Nonempty
    sources: tuple[Nonempty, ...] = ()
    confidence: float | None = Field(default=None, ge=0, le=1, strict=True)


class LineageStep(SpanRecord):
    stage: Nonempty
    source: Nonempty | None = None
    reason: Nonempty | None = None


class SpanAnnotation(SpanRecord):
    """Character offsets use Python Unicode code points and a half-open interval."""

    document_id: Nonempty
    start: int = Field(ge=0, strict=True)
    end: int = Field(gt=0, strict=True)
    layer: Layer
    concept: Nonempty | None
    confidence: float = Field(ge=0.0, le=1.0, strict=True)
    review_priority: ReviewPriority | None = None
    sources: tuple[Nonempty, ...] = ()
    rejected_candidates: tuple[RejectedCandidate, ...] = ()
    reviewer_verdict: VerdictAction = "unreviewed"
    final_concept: Nonempty | None = None
    lineage: tuple[LineageStep, ...] = ()
    text: str | None = None

    @model_validator(mode="after")
    def check_span_and_verdict(self) -> Self:
        if self.end <= self.start:
            raise ValueError("end must be after start")
        if self.layer != "individual" and (
            self.concept is None or any(candidate.concept is None for candidate in self.rejected_candidates)
        ):
            raise ValueError("only individuals can have a null class")
        if self.reviewer_verdict == "swapped":
            if self.final_concept == self.concept or (self.final_concept is None and self.layer != "individual"):
                raise ValueError("a swap must name a different final concept")
        elif self.final_concept is not None and (
            self.reviewer_verdict == "rejected" or self.final_concept != self.concept
        ):
            raise ValueError("final concept conflicts with verdict")
        return self

    @property
    def key(self) -> SpanKey:
        # Keep keys sortable and preserve the existing identity for every nonempty IRI.
        return (self.document_id, self.start, self.end, self.layer, self.concept or "")

    @property
    def panel_agreed(self) -> bool:
        return len(set(self.sources)) >= 2

    def quoted_text(self, document: SpanDocument) -> str:
        if self.document_id != document.document_id:
            raise ValueError("span belongs to a different document")
        if self.end > len(document.text):
            raise ValueError(f"span out of bounds for {self.document_id}")
        return document.text[self.start : self.end]
