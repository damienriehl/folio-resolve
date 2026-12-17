"""Folio-enrich review job export, pinned to 0b87d1a2af8be0920c85e6d3f5afae53fa4d0dbb."""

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
from typing import Any
from uuid import NAMESPACE_URL, uuid5

from .concept_card import ConceptCard
from .panel_merge import PRIORITY
from .panel_tag import PLACEMENT_VERSION
from .span_schema import SpanAnnotation, SpanDocument, SpanKey

ENRICH_REVISION = "0b87d1a2af8be0920c85e6d3f5afae53fa4d0dbb"
REVIEW_SOURCE_KEY = "review_source"
# Stable fixture timestamps let resumed runs reproduce their job bytes exactly.
EXPORT_TIMESTAMP = "2026-12-17T00:00:00Z"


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
    }


def job_content_marker(job: Mapping[str, Any]) -> dict[str, object]:
    """Capture the original job content for export with the review snapshot."""
    body = {key: value for key, value in job.items() if key != "id"}
    return {
        "sha256": _job_content_digest(body),
        **_review_source_fields(body["result"]["metadata"]),
    }


def require_current_placement_version(job_id: str, metadata: Mapping[str, object]) -> None:
    version = metadata.get("placement_version")
    if type(version) is not int or version != PLACEMENT_VERSION:
        raise ValueError(
            f"Job {job_id} requires placement_version {PLACEMENT_VERSION} (found {version!r}). "
            "Rerun the original panel with --relocate and re-export the review."
        )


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
    ordered = sorted(tags, key=lambda tag: tag.key)
    cards = cache(lookup)
    offsets = utf16_offsets(document.text)
    classes: dict[str, list[SpanAnnotation]] = {}
    annotation_ids: dict[SpanKey, str] = {}
    for tag in ordered:
        if tag.layer == "class":
            classes.setdefault(tag.concept, []).append(tag)
            annotation_ids[tag.key] = enrich_tag_id(review_set, tag.key)

    for tag in ordered:
        text = tag.quoted_text(document)
        card = cards(tag.concept)
        source = "+".join(tag.sources) or "panel"
        priority = PRIORITY.get(tag.review_priority, 1) if tag.review_priority else 1
        reason = (review_reasons or {}).get(tag.key)
        lineage = [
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
            lineage.append(
                {
                    "stage": "verdict_check",
                    "action": "questioned",
                    "detail": "",
                    "reasoning": reason,
                    "confidence": None,
                }
            )
        row: dict[str, object] = {
            "id": enrich_tag_id(review_set, tag.key),
            "span": {"start": offsets[tag.start], "end": offsets[tag.end], "text": text},
            "lineage": lineage,
            "review_priority": priority,
        }
        alternatives: dict[str, list[tuple[str, tuple[str, ...]]]] = {}
        for rejected in tag.rejected_candidates:
            if rejected.concept != tag.concept:
                alternatives.setdefault(rejected.concept, []).append(
                    (rejected.reason, rejected.sources)
                )

        if reason:
            row["review_reason"] = reason
            if alternatives:
                # Preserve near-miss text in views that show it with the first backup.
                next(iter(alternatives.values())).insert(0, (reason, ()))
        backups = [
            {
                **_card_fields(cards(iri)),
                "concept_text": text,
                "confidence": tag.confidence,
                "source": "panel",
                "state": "backup",
                "reason": " / ".join(dict.fromkeys(line for line, _ in summary)),
                "sources": sorted({name for _, names in summary for name in names}),
            }
            for iri, summary in alternatives.items()
        ]
        if tag.layer == "class":
            primary = {
                **_card_fields(card),
                "concept_text": text,
                "confidence": tag.confidence,
                "source": source,
                "state": "confirmed",
                "sources": list(tag.sources),
                "branches": list(card.parent_path[:1]),
                "hierarchy_path": list(card.parent_path),
            }
            annotations.append(
                {
                    **row,
                    "state": "confirmed",
                    "concepts": [primary, *backups],
                }
            )
        elif tag.layer == "property":
            properties.append(
                {
                    **row,
                    **_card_fields(card),
                    "property_text": text,
                    "confidence": tag.confidence,
                    "source": source,
                    "alternates": backups,
                }
            )
        else:
            if not is_class(tag.concept):
                raise ValueError(f"unresolved individual class: {tag.concept}")
            containing = [
                cls
                for cls in classes.get(tag.concept, ())
                if cls.start <= tag.start and cls.end >= tag.end
            ]
            closest = min(
                containing, key=lambda cls: (cls.end - cls.start, cls.start), default=None
            )
            link = {
                "annotation_id": annotation_ids[closest.key] if closest else None,
                "folio_iri": card.iri,
                "folio_label": card.preferred_label,
                "branch": card.parent_path[0] if card.parent_path else "",
                "relationship": "instance_of",
                "confidence": tag.confidence,
            }
            individuals.append(
                {
                    **row,
                    "name": text,
                    "mention_text": text,
                    "class_links": [link],
                    "confidence": tag.confidence,
                    "source": source,
                    "alternates": backups,
                }
            )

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
    metadata[REVIEW_SOURCE_KEY] = _review_source_fields(metadata)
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
    for individual in job["result"]["individuals"]:
        for link in individual["class_links"]:
            if link["annotation_id"] is not None:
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
