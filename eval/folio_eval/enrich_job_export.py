"""Folio-enrich review job export, pinned to 73c9e106bc7b81bd88f73336633a3d45f6e9540d."""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from functools import cache
from itertools import accumulate
from pathlib import Path
from statistics import mean
from typing import Any
from uuid import NAMESPACE_URL, uuid5

from .concept_card import ConceptCard
from .harness_version import HARNESS_VERSION
from .panel_merge import PRIORITY
from .panel_tag import PLACEMENT_VERSION
from .span_schema import RejectedCandidate, SpanAnnotation, SpanDocument, SpanKey

ENRICH_REVISION = "73c9e106bc7b81bd88f73336633a3d45f6e9540d"
REVIEW_SOURCE_KEY = "review_source"
# Stable fixture timestamps let resumed runs reproduce their job bytes exactly.
EXPORT_TIMESTAMP = "2026-12-17T00:00:00Z"
_LINEAGE_LABELS = {
    "panel_tag": ("llm_concept", "identified"),
    "panel_merge": ("reconciliation", "merged"),
    "verdict_check": ("branch_judge", "identified"),
}


def _id(key: object) -> str:
    return str(uuid5(NAMESPACE_URL, "folio/spanbench/" + json.dumps(key, ensure_ascii=False)))


def job_content_id(body: Mapping[str, Any]) -> str:
    """Identify the complete job body before the ID is added."""
    return _id(_job_content_digest(body))


def _job_content_digest(body: Mapping[str, Any]) -> str:
    result = body["result"]
    metadata = result["metadata"]
    marker = metadata.get(REVIEW_SOURCE_KEY)
    if isinstance(marker, dict) and "sha256" in marker:
        # Hash the marker's provenance fields along with the rest of the original job.
        body = {
            **body,
            "result": {
                **result,
                "metadata": {
                    **metadata,
                    REVIEW_SOURCE_KEY: {key: value for key, value in marker.items() if key != "sha256"},
                },
            },
        }
    return hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()


def _review_source_fields(metadata: Mapping[str, Any]) -> dict[str, object]:
    return {
        "placement_version": metadata["placement_version"],
        "document_id": metadata["document_id"],
        "reply_completion": metadata.get("reply_completion", {}),
        **{
            key: metadata[key]
            for key in ("prompt_template", "prompt_template_sha256", "policy_sha256", "policy_status")
            if key in metadata
        },
    }


def job_content_marker(job: Mapping[str, Any]) -> dict[str, object]:
    """Capture the original job content for export with the review snapshot."""
    body = {key: value for key, value in job.items() if key != "id"}
    metadata = body["result"]["metadata"]
    saved = metadata.get(REVIEW_SOURCE_KEY)
    marker = {"sha256": _job_content_digest(body), **_review_source_fields(metadata)}
    if isinstance(saved, dict) and "harness_version" in saved:
        marker["harness_version"] = saved["harness_version"]
    return marker


@contextmanager
def panel_job_lock(output: Path, *, shared: bool = False) -> Iterator[None]:
    """Lock the common parent of the current and superseded job directories."""
    descriptor = os.open(output, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_SH if shared else fcntl.LOCK_EX)
        yield
    finally:
        os.close(descriptor)


def enrich_tag_id(review_set: str, key: SpanKey, namespace: str | None = None) -> str:
    if namespace is None:
        return _id((review_set, key))  # Historical jobs used only the review set and span key.
    return _id((namespace, key))


def parse_job_cache(raw: bytes, filename: str | Path) -> dict[str, Any]:
    """Validate the object envelopes shared by panel job readers."""
    try:
        payload = json.loads(raw)
    except (ValueError, RecursionError) as exc:
        raise ValueError(f"{filename}: invalid panel job JSON ({exc})") from exc
    if not isinstance(payload, dict):
        raise ValueError(f"{filename}: panel job file must contain an object")
    cache = payload.get("cache")
    if not isinstance(cache, dict):
        raise ValueError(f"{filename}: panel job cache must be an object")
    parent = cache
    for field in ("job", "result", "metadata"):
        child = parent.get(field)
        if not isinstance(child, dict):
            raise ValueError(f"{filename}: panel job {field} must be an object")
        parent = child
    return cache


def utf16_offsets(text: str) -> tuple[int, ...]:
    """Map each code-point boundary to its JavaScript string offset."""
    return tuple(accumulate((1 + (ord(char) > 0xFFFF) for char in text), initial=0))


def _card_fields(card: ConceptCard) -> dict[str, object]:
    return {
        "folio_iri": card.iri,
        "folio_label": card.preferred_label,
        "folio_definition": card.definition,
        "folio_examples": list(card.examples),
        "folio_alt_labels": list(card.synonyms),
    }


def _property_fields(card: ConceptCard) -> dict[str, object]:
    return {
        **_card_fields(card),
        "domain_iris": list(card.domain_iris),
        "range_iris": list(card.range_iris),
        "inverse_of_iri": card.inverse_of_iri,
        "inverse_of_label": card.inverse_of_label,
        "match_type": None,
    }


def _provenance(confidence: float, sources: Iterable[str], reason: str | None) -> dict[str, Any]:
    names = list(sources)
    return {
        "confidence": confidence,
        "sources": names,
        "reason": reason,
        "source": "+".join(names) or "panel",
    }


def enrich_job(
    document: SpanDocument,
    tags: Iterable[SpanAnnotation],
    lookup: Callable[[str], ConceptCard],
    *,
    ontology_sha256: str,
    is_class: Callable[[str], bool],
    review_set: str = "Span benchmark panel",
    review_reasons: Mapping[SpanKey, str] | None = None,
    additional_metadata: Mapping[str, object] | None = None,
) -> dict[str, Any]:
    """Write the main-view job shape and retain lossless panel rows in result metadata.

    Individual links use a containing class annotation when present, and otherwise
    use the verified ontology class IRI, as allowed by the pinned job format.
    """
    annotations: list[dict[str, object]] = []
    properties: list[dict[str, object]] = []
    individuals: list[dict[str, object]] = []
    producer_lineage = {}
    ordered = sorted(tags, key=lambda tag: tag.key)
    cards = cache(lookup)
    offsets = utf16_offsets(document.text)
    classes: dict[str, list[SpanAnnotation]] = {}
    annotation_ids: dict[SpanKey, str] = {}
    for tag in ordered:
        if tag.layer == "class" and tag.concept is not None:
            classes.setdefault(tag.concept, []).append(tag)
            annotation_ids[tag.key] = enrich_tag_id(review_set, tag.key)

    def class_link(tag: SpanAnnotation, iri: str | None, provenance: dict[str, Any]) -> dict[str, object] | None:
        if iri is None:
            return None
        if not is_class(iri):
            raise ValueError(f"unresolved individual class: {iri}")
        card = cards(iri)
        closest = min(
            (cls for cls in classes.get(iri, ()) if cls.start <= tag.start and cls.end >= tag.end),
            key=lambda cls: (cls.end - cls.start, cls.start),
            default=None,
        )
        return {
            "annotation_id": annotation_ids[closest.key] if closest else None,
            "folio_iri": card.iri,
            "folio_label": card.preferred_label,
            "branch": card.parent_path[0] if card.parent_path else "",
            "relationship": "instance_of",
            **{name: provenance[name] for name in ("confidence", "reason", "sources")},
        }

    for tag in ordered:
        text = tag.quoted_text(document)
        priority = PRIORITY[tag.review_priority or "single_source"]
        reason = (review_reasons or {}).get(tag.key)
        producer_steps = [
            {
                "stage": step.stage,
                "action": "tagged",
                "detail": step.source or "",
                "reasoning": step.reason or "",
                "confidence": tag.confidence,
            }
            for step in tag.lineage
        ]
        if reason:
            producer_steps.append(
                {
                    "stage": "verdict_check",
                    "action": "questioned",
                    "detail": "",
                    "reasoning": reason,
                    "confidence": None,
                }
            )
        if producer_steps:
            producer_lineage[enrich_tag_id(review_set, tag.key)] = producer_steps
        lineage = []
        for step in producer_steps:
            stage, action = _LINEAGE_LABELS.get(str(step["stage"]), ("llm_concept", "identified"))
            lineage.append({**step, "stage": stage, "action": action})
        row: dict[str, object] = {
            "id": enrich_tag_id(review_set, tag.key),
            "span": {"start": offsets[tag.start], "end": offsets[tag.end], "text": text},
            "lineage": lineage,
            "review_priority": priority,
        }
        alternatives: dict[str | None, list[RejectedCandidate]] = {}
        for rejected in tag.rejected_candidates:
            if rejected.concept != tag.concept:
                alternatives.setdefault(rejected.concept, []).append(rejected)

        primary_reasons = [step.reason for step in tag.lineage if step.stage == "panel_tag" and step.reason]
        if reason:
            primary_reasons.append(reason)
        backups = {}
        for index, (iri, candidates) in enumerate(alternatives.items()):
            reasons = [candidate.reason for candidate in candidates]
            if index == 0 and reason:
                reasons.insert(0, reason)
            confidences = [candidate.confidence for candidate in candidates if candidate.confidence is not None]
            backups[iri] = _provenance(
                mean(confidences) if confidences else tag.confidence,
                sorted({name for candidate in candidates for name in candidate.sources}),
                " / ".join(dict.fromkeys(reasons)),
            )

        primary_reason = " / ".join(dict.fromkeys(primary_reasons))
        if tag.layer == "individual" and None in backups:
            # The app swaps a literal null for “No class”. Its nearest rendered
            # evidence field is the primary link's reason in the review queue.
            other_reasons: list[str] = []
            opposing_choices: list[str] = []
            for candidate in alternatives[None]:
                opponents = sorted(set(candidate.sources) - set(tag.sources))
                if opponents:
                    opposing_choices.extend(f"{source} proposed no class: {candidate.reason}" for source in opponents)
                else:
                    other_reasons.append(f"No class alternative: {candidate.reason}")
            primary_reason = " ".join(
                sentence if sentence.endswith((".", "?", "!")) else f"{sentence}."
                for sentence in dict.fromkeys((primary_reason, *other_reasons, *opposing_choices))
                if sentence
            )
        primary = _provenance(tag.confidence, tag.sources, primary_reason or None)

        if tag.layer == "individual":
            link = class_link(tag, tag.concept, primary)
            individuals.append({
                **row,
                **primary,
                "name": text,
                "mention_text": text,
                "class_links": [link] if link is not None else [],
                "review_no_primary_class": link is None,
                "alternates": [class_link(tag, iri, provenance) for iri, provenance in backups.items()],
            })
            continue

        if tag.concept is None:
            raise ValueError(f"{tag.layer} tag requires a concept IRI")
        card = cards(tag.concept)
        if tag.layer == "class":
            annotations.append({
                **row,
                "state": "confirmed",
                "concepts": [
                    {
                        **_card_fields(card),
                        **primary,
                        "concept_text": text,
                        "state": "confirmed",
                        "branches": list(card.parent_path[:1]),
                        "hierarchy_path": list(card.parent_path),
                    },
                    *(
                        {**_card_fields(cards(iri)), **provenance, "concept_text": text, "state": "backup"}
                        for iri, provenance in backups.items() if iri is not None
                    ),
                ],
            })
        else:
            properties.append({
                **row,
                **_property_fields(card),
                **primary,
                "property_text": text,
                "alternates": [
                    {**_property_fields(cards(iri)), **provenance}
                    for iri, provenance in backups.items() if iri is not None
                ],
            })

    job: dict[str, Any] = {
        "status": "completed",
        "review_set": review_set,
        "created_at": EXPORT_TIMESTAMP,
        "updated_at": EXPORT_TIMESTAMP,
        "input": {
            "content": document.text,
            "format": "plain_text",
            "filename": f"{document.document_id}.txt",
            "ontology": "folio",
        },
        "result": {
            "canonical_text": {"full_text": document.text, "source_format": "plain_text"},
            "annotations": annotations,
            "properties": properties,
            "individuals": individuals,
            "metadata": {
                **(additional_metadata or {}),
                "document_id": document.document_id,
                "document_type": document.document_type,
                "ontology_sha256": ontology_sha256,
                "enrich_revision": ENRICH_REVISION,
                "span_offset_unit": "utf16",
                "placement_version": PLACEMENT_VERSION,
                "span_annotations": [tag.model_dump(mode="json") for tag in ordered],
            },
        },
    }
    metadata = job["result"]["metadata"]
    metadata[REVIEW_SOURCE_KEY] = {
        **_review_source_fields(metadata),
        "harness_version": HARNESS_VERSION,
    }
    # The provisional IDs are stable placeholders, including in individual links.
    # Hash the rendered job (including placement metadata) before assigning final IDs,
    # then hash again to bind the job ID to the completed payload.
    namespace = job_content_id(job)
    ids = {
        enrich_tag_id(review_set, tag.key): enrich_tag_id(review_set, tag.key, namespace)
        for tag in ordered
    }
    for row in (*annotations, *properties, *individuals):
        row["id"] = ids[str(row["id"])]
    if producer_lineage:
        metadata["producer_lineage"] = {ids[tag_id]: steps for tag_id, steps in producer_lineage.items()}
    for individual in job["result"]["individuals"]:
        for link in (*individual["class_links"], *individual["alternates"]):
            if link is not None and link["annotation_id"] is not None:
                link["annotation_id"] = ids[link["annotation_id"]]
    metadata["tag_id_namespace"] = namespace
    marker = job_content_marker(job)
    metadata[REVIEW_SOURCE_KEY] = marker
    job_id = _id(marker["sha256"])
    return {
        "cache": {
            "jobId": job_id,
            "normalizedText": document.text,
            "job": {"id": job_id, **job},
        },
    }
