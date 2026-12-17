"""Rank current panel jobs for review. Print JSON to stdout and Markdown to stderr."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from collections.abc import Sequence
from decimal import Decimal, InvalidOperation
from fractions import Fraction
from pathlib import Path
from typing import TypedDict

from folio_eval.enrich_job_export import panel_job_lock, parse_job_cache
from folio_eval.panel_merge import tag_counts_by_layer
from folio_eval.span_schema import LAYERS, Layer, Nonempty, SpanAnnotation, SpanDocument
from pydantic import TypeAdapter

DEFAULT_MAX_SHARE = Decimal("0.35")


class DocumentStats(TypedDict):
    document_type: str
    family: str
    reply_completion: dict[str, bool | None]
    word_count: int
    tags_per_100_words: dict[Layer, float]
    tag_counts: dict[str, int]
    tag_counts_by_layer: dict[Layer, dict[str, int]]
    disagreement_share: float


class QueueEntry(TypedDict):
    document_id: str
    priority_tags_per_100_words: float
    decisions: int
    running_total: int


class ReviewPlan(TypedDict):
    budget: int
    max_share: float
    documents: dict[str, DocumentStats]
    incomplete: list[str]
    unmet_required_types: list[str]
    review_queue: list[QueueEntry]


def _document_stats(path: Path) -> tuple[str, DocumentStats]:
    result = parse_job_cache(path.read_bytes(), path)["job"]["result"]
    metadata = result["metadata"]
    if "questioned_verdicts" in metadata:
        raise ValueError(f"{path}: verdict-check job. Supply the original panel job.")
    try:
        document = SpanDocument(
            document_id=metadata["document_id"],
            document_type=metadata["document_type"],
            text=result["canonical_text"]["full_text"],
        )
        family = TypeAdapter(Nonempty).validate_python(metadata.get("family", document.document_id))
        completion = TypeAdapter(dict[Nonempty, bool | None]).validate_python(
            metadata.get("reply_completion", {}), strict=True,
        )
        tags = TypeAdapter(list[SpanAnnotation]).validate_python(metadata["span_annotations"])
        for tag in tags:
            tag.quoted_text(document)
            if tag.review_priority is None:
                raise ValueError(f"panel tag {tag.key} is missing its review priority")
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(f"{path}: invalid panel job ({exc})") from exc
    words = len(document.text.split())
    layers = Counter(tag.layer for tag in tags)
    priorities = Counter(tag.review_priority for tag in tags)
    return document.document_id, {
        "document_type": document.document_type,
        "family": family,
        "reply_completion": completion,
        "word_count": words,
        "tags_per_100_words": {layer: _density(layers[layer], words) for layer in LAYERS},
        "tag_counts": {
            "agreed": priorities["agreement"],
            "single_source": priorities["single_source"],
            "disagreement": priorities["disagreement"],
        },
        "tag_counts_by_layer": tag_counts_by_layer(tags),
        "disagreement_share": priorities["disagreement"] / len(tags) if tags else 0.0,
    }


def _density(tags: int, words: int) -> float:
    return 100 * tags / words if words else 0.0


def _reserve_required_types(
    documents: dict[str, DocumentStats],
    ranked: Sequence[tuple[float, str, int]],
    required: Sequence[str],
    budget: int,
    family_limit: int,
) -> dict[str, str]:
    options: dict[str, dict[str, str]] = {kind: {} for kind in required}
    for _, document_id, _ in ranked:
        stats = documents[document_id]
        if (families := options.get(stats["document_type"])) is not None:
            families.setdefault(stats["family"], document_id)

    # Match required types to family capacity. Move a previous reservation if
    # its family is the only way to fit another type.
    assignments: dict[str, list[str]] = {}
    selected: dict[str, str] = {}

    def reserve(kind: str, visited: set[str]) -> bool:
        for family, document_id in options[kind].items():
            if family in visited:
                continue
            visited.add(family)
            occupants = assignments.setdefault(family, [])
            if len(occupants) < family_limit:
                occupants.append(kind)
            else:
                for index, other in enumerate(occupants):
                    if reserve(other, visited):
                        occupants[index] = kind
                        break
                else:
                    continue
            selected[kind] = document_id
            return True
        return False

    if family_limit:
        for kind in required:
            if len(selected) == budget:
                break
            reserve(kind, set())
    return selected


def build_review_plan(
    output: Path,
    budget: int,
    *,
    max_share: Decimal | float | str = DEFAULT_MAX_SHARE,
    require_types: Sequence[str] = (),
) -> ReviewPlan:
    """Budget one decision per disagreement or single-source tag in the ranked jobs."""
    if budget < 0:
        raise ValueError("--budget must be nonnegative")
    try:
        share = Decimal(str(max_share))
    except InvalidOperation as exc:
        raise ValueError("--max-share must be a decimal between 0 and 1") from exc
    if not share.is_finite() or not 0 <= share <= 1:
        raise ValueError("--max-share must be between 0 and 1")
    family_limit = int(Fraction(share) * budget)
    documents: dict[str, DocumentStats] = {}
    with panel_job_lock(output, shared=True):
        jobs = output / "jobs"
        if not jobs.is_dir():
            raise ValueError(f"panel jobs directory not found: {jobs}")
        for path in sorted(jobs.glob("*.json")):
            document_id, stats = _document_stats(path)
            if document_id in documents:
                raise ValueError(f"{path}: multiple current panel jobs for {document_id}")
            documents[document_id] = stats

    incomplete = []
    ranked = []
    for document_id, stats in documents.items():
        completion = stats["reply_completion"]
        if not completion or not all(completion.values()):
            incomplete.append(document_id)
            continue
        counts = stats["tag_counts"]
        decisions = counts["disagreement"] + counts["single_source"]
        if decisions:
            ranked.append((_density(decisions, stats["word_count"]), document_id, decisions))

    ranked.sort(key=lambda row: (-row[0], row[1]))
    required = sorted(set(require_types))
    reserved = _reserve_required_types(documents, ranked, required, budget, family_limit)
    reserved_ids = set(reserved.values())
    family_counts = Counter(documents[document_id]["family"] for document_id in reserved_ids)
    remaining = budget - len(reserved_ids)

    queue: list[QueueEntry] = []
    running_total = 0
    for density, document_id, available in ranked:
        family = documents[document_id]["family"]
        reservation = int(document_id in reserved_ids)
        extra = min(available - reservation, remaining, family_limit - family_counts[family])
        decisions = reservation + extra
        if not decisions:
            continue
        remaining -= extra
        family_counts[family] += extra
        running_total += decisions
        queue.append({
            "document_id": document_id,
            "priority_tags_per_100_words": density,
            "decisions": decisions,
            "running_total": running_total,
        })
    return {
        "budget": budget,
        "max_share": float(share),
        "documents": dict(sorted(documents.items())),
        "incomplete": sorted(incomplete),
        "unmet_required_types": sorted(set(required) - reserved.keys()),
        "review_queue": queue,
    }


def _markdown(report: ReviewPlan) -> str:
    status = {True: "complete", False: "failed", None: "missing"}
    rows = [
        "| Document | Words | Class / 100 | Property / 100 | Individual / 100 | Agreed | Single-source | Disagreement | Disagreement share | Replies |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |",
    ]
    for document_id, stats in report["documents"].items():
        label = _markdown_label(document_id)
        rates = " | ".join(f"{stats['tags_per_100_words'][layer]:.2f}" for layer in LAYERS)
        counts = stats["tag_counts"]
        replies = ", ".join(
            f"{source}: {status[done]}" for source, done in sorted(stats["reply_completion"].items())
        )
        rows.append(
            f"| {label} | {stats['word_count']} | {rates} | {counts['agreed']} | "
            f"{counts['single_source']} | {counts['disagreement']} | {stats['disagreement_share']:.1%} | "
            f"{_markdown_label(replies) or 'unknown'} |"
        )
    rows.extend([
        "",
        "| Document | Layer | Agreed | Single-source | Disagreement |",
        "| --- | --- | ---: | ---: | ---: |",
    ])
    for document_id, stats in report["documents"].items():
        label = _markdown_label(document_id)
        for layer, counts in stats["tag_counts_by_layer"].items():
            rows.append(
                f"| {label} | {layer} | {counts['agreed']} | {counts['single_source']} | {counts['disagreement']} |"
            )
    if report["incomplete"]:
        rows.extend(["", "Incomplete documents", ""])
        rows.extend(f"- {_markdown_label(document_id)}" for document_id in report["incomplete"])
    if report["unmet_required_types"]:
        rows.extend(["", "Required types without a queued section", ""])
        rows.extend(f"- {_markdown_label(kind)}" for kind in report["unmet_required_types"])
    rows.extend([
        "",
        f"Review queue (budget {report['budget']})",
        "",
        "| Document | Priority tags / 100 words | Decisions | Running total |",
        "| --- | ---: | ---: | ---: |",
    ])
    for entry in report["review_queue"]:
        label = _markdown_label(entry["document_id"])
        rows.append(
            f"| {label} | {entry['priority_tags_per_100_words']:.2f} | "
            f"{entry['decisions']} | {entry['running_total']} |"
        )
    return "\n".join(rows)


def _markdown_label(value: str) -> str:
    return " ".join(value.replace("|", r"\|").splitlines())


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--panel-output", type=Path, required=True)
    parser.add_argument("--budget", type=int, default=180, help="Maximum review decisions (default 180)")
    parser.add_argument(
        "--max-share", default=DEFAULT_MAX_SHARE,
        help="Maximum fraction of the decision budget per document family (default %(default)s)",
    )
    parser.add_argument(
        "--require-types", action="extend", nargs="+", default=[], metavar="TYPE",
        help="Reserve a queued section for each available type within budget and family limits",
    )
    args = parser.parse_args()
    try:
        report = build_review_plan(
            args.panel_output, args.budget, max_share=args.max_share, require_types=args.require_types,
        )
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    print(json.dumps(report, indent=2, sort_keys=True, ensure_ascii=False))
    print(_markdown(report), file=sys.stderr)


if __name__ == "__main__":
    main()
