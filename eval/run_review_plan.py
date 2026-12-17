"""Rank current panel jobs for review. Print JSON to stdout and Markdown to stderr."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path
from typing import TypedDict

from folio_eval.enrich_job_export import panel_job_lock, parse_job_cache
from folio_eval.span_schema import LAYERS, Layer, SpanAnnotation, SpanDocument
from pydantic import TypeAdapter


class DocumentStats(TypedDict):
    word_count: int
    tags_per_100_words: dict[Layer, float]
    tag_counts: dict[str, int]
    disagreement_share: float


class QueueEntry(TypedDict):
    document_id: str
    priority_tags_per_100_words: float
    decisions: int
    running_total: int


class ReviewPlan(TypedDict):
    budget: int
    documents: dict[str, DocumentStats]
    review_queue: list[QueueEntry]


def _document_stats(path: Path) -> tuple[str, DocumentStats]:
    result = parse_job_cache(path.read_bytes(), path)["job"]["result"]
    metadata = result["metadata"]
    try:
        document = SpanDocument(
            document_id=metadata["document_id"],
            document_type=metadata["document_type"],
            text=result["canonical_text"]["full_text"],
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
        "word_count": words,
        "tags_per_100_words": {layer: _density(layers[layer], words) for layer in LAYERS},
        "tag_counts": {
            "agreed": priorities["agreement"],
            "single_source": priorities["single_source"],
            "disagreement": priorities["disagreement"],
        },
        "disagreement_share": priorities["disagreement"] / len(tags) if tags else 0.0,
    }


def _density(tags: int, words: int) -> float:
    return 100 * tags / words if words else 0.0


def build_review_plan(output: Path, budget: int) -> ReviewPlan:
    """Budget one decision per disagreement or single-source tag in the ranked jobs."""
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

    ranked = []
    for document_id, stats in documents.items():
        counts = stats["tag_counts"]
        decisions = counts["disagreement"] + counts["single_source"]
        if decisions:
            ranked.append((_density(decisions, stats["word_count"]), document_id, decisions))

    queue: list[QueueEntry] = []
    running_total = 0
    for density, document_id, available in sorted(ranked, key=lambda row: (-row[0], row[1])):
        if running_total == budget:
            break
        decisions = min(available, budget - running_total)
        running_total += decisions
        queue.append({
            "document_id": document_id,
            "priority_tags_per_100_words": density,
            "decisions": decisions,
            "running_total": running_total,
        })
    return {"budget": budget, "documents": dict(sorted(documents.items())), "review_queue": queue}


def _markdown(report: ReviewPlan) -> str:
    rows = [
        "| Document | Words | Class / 100 | Property / 100 | Individual / 100 | Agreed | Single-source | Disagreement | Disagreement share |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for document_id, stats in report["documents"].items():
        label = " ".join(document_id.replace("|", r"\|").splitlines())
        rates = " | ".join(f"{stats['tags_per_100_words'][layer]:.2f}" for layer in LAYERS)
        counts = stats["tag_counts"]
        rows.append(
            f"| {label} | {stats['word_count']} | {rates} | {counts['agreed']} | "
            f"{counts['single_source']} | {counts['disagreement']} | {stats['disagreement_share']:.1%} |"
        )
    rows.extend([
        "",
        f"Review queue (budget {report['budget']})",
        "",
        "| Document | Priority tags / 100 words | Decisions | Running total |",
        "| --- | ---: | ---: | ---: |",
    ])
    for entry in report["review_queue"]:
        label = " ".join(entry["document_id"].replace("|", r"\|").splitlines())
        rows.append(
            f"| {label} | {entry['priority_tags_per_100_words']:.2f} | "
            f"{entry['decisions']} | {entry['running_total']} |"
        )
    return "\n".join(rows)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--panel-output", type=Path, required=True)
    parser.add_argument("--budget", type=int, default=180, help="Maximum review decisions (default 180)")
    args = parser.parse_args()
    if args.budget < 0:
        parser.error("--budget must be nonnegative")
    try:
        report = build_review_plan(args.panel_output, args.budget)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    print(json.dumps(report, indent=2, sort_keys=True, ensure_ascii=False))
    print(_markdown(report), file=sys.stderr)


if __name__ == "__main__":
    main()
