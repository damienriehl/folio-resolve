"""Score span predictions against manual or reviewed gold and a local FOLIO snapshot."""

from __future__ import annotations

import argparse
import json
from functools import cache, partial
from pathlib import Path

from folio_eval.resolve_labels import folio_cache_file
from folio_eval.span_ontology import has_definition, immediate_neighbors, load_snapshot
from folio_eval.span_schema import LAYERS, SpanAnnotation, SpanDocument
from folio_eval.span_score import score_passage_report, score_spans
from folio_eval.verdict_check import load_review_snapshots
from pydantic import TypeAdapter


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--documents", type=Path, required=True, help="SpanDocument JSON array")
    parser.add_argument("--predictions", type=Path, required=True, help="SpanAnnotation JSON array")
    parser.add_argument(
        "--gold", type=Path, nargs="+", help="Manual SpanAnnotation arrays or native review exports"
    )
    parser.add_argument(
        "--gold-mode",
        choices=("manual", "review"),
        default="manual",
        help="Review mode validates native folio-enrich exports and scores fully resolved documents",
    )
    parser.add_argument(
        "--panel-jobs", type=Path, help="Original versioned panel jobs for native review exports"
    )
    parser.add_argument(
        "--allow-unreviewed", action="store_true",
        help="In review mode, exclude documents without review snapshots",
    )
    parser.add_argument(
        "--layers", choices=LAYERS, nargs="+", default=LAYERS,
        help="Layers to score. Use class alone for exports without non-class original candidates.",
    )
    parser.add_argument(
        "--require-human-reviewed", action="store_true",
        help="In review mode, restrict span gold to confirmed and swapped tags",
    )
    parser.add_argument(
        "--passage-gold", type=Path, help="JSON object of document IDs to concept sets"
    )
    parser.add_argument("--ontology", type=Path, default=folio_cache_file())
    args = parser.parse_args()
    if args.gold_mode == "manual" and not (args.gold or args.passage_gold):
        parser.error("supply --gold or --passage-gold")
    if args.require_human_reviewed and args.gold_mode != "review":
        parser.error("--require-human-reviewed requires --gold-mode review")
    annotations = TypeAdapter(list[SpanAnnotation])
    predicted = annotations.validate_json(args.predictions.read_bytes())
    graph, digest = load_snapshot(args.ontology)
    result: dict[str, object] = {"ontology_sha256": digest, "gold_mode": args.gold_mode}
    documents = TypeAdapter(list[SpanDocument]).validate_json(args.documents.read_bytes())
    by_id = {doc.document_id: doc for doc in documents}
    if len(by_id) != len(documents):
        parser.error("duplicate document IDs")
    for tag in predicted:
        tag.quoted_text(by_id[tag.document_id])
    predicted = [tag for tag in predicted if tag.layer in args.layers]
    unreviewed: set[str] = set()
    unresolved: dict[str, int] = {}
    gold_by_source: dict[str, list[SpanAnnotation]] = {}
    if args.gold or args.gold_mode == "review":
        span_gold: list[SpanAnnotation] = []
        if args.gold_mode == "review":
            try:
                snapshots = load_review_snapshots(
                    args.gold or [], args.panel_jobs, by_id, digest, layers=args.layers,
                )
            except ValueError as exc:
                parser.error(str(exc))
            unreviewed = by_id.keys() - snapshots.keys()
            if unreviewed and not args.allow_unreviewed:
                parser.error(f"missing review snapshot for {', '.join(sorted(unreviewed))}")
            gold_by_source = {"human_reviewed": [], "panel_agreed": []}
            for document_id, snapshot in snapshots.items():
                pending = sum(
                    tag.reviewer_verdict == "unreviewed" and not tag.panel_agreed for tag in snapshot
                )
                if pending:
                    unresolved[document_id] = pending
                    continue
                for tag in snapshot:
                    if tag.reviewer_verdict in {"confirmed", "swapped"}:
                        gold_by_source["human_reviewed"].append(tag)
                    elif tag.reviewer_verdict == "unreviewed" and not args.require_human_reviewed:
                        gold_by_source["panel_agreed"].append(tag)
            scored = snapshots.keys() - unresolved.keys()
            documents = [doc for doc in documents if doc.document_id in scored]
            predicted = [tag for tag in predicted if tag.document_id in scored]
            span_gold = [tag for tags in gold_by_source.values() for tag in tags]
            result.update(
                unreviewed_documents=sorted(unreviewed),
                unresolved_documents=unresolved,
                review_coverage={
                    "scored": len(scored),
                    "excluded_incomplete": len(unreviewed),
                    "excluded_unresolved": len(unresolved),
                },
            )
        else:
            for path in args.gold:
                try:
                    span_gold.extend(
                        tag for tag in annotations.validate_json(path.read_bytes())
                        if tag.layer in args.layers
                    )
                except (KeyError, OSError, TypeError, ValueError) as exc:
                    parser.error(f"{path} failed gold validation ({exc})")
        score = partial(
            score_spans,
            documents=documents,
            neighbors=cache(partial(immediate_neighbors, graph)),
            has_definition=cache(partial(has_definition, graph)),
        )
        combined = score(predicted, span_gold)
        strict, lenient = combined.strict.to_json(), combined.lenient.to_json()
        if gold_by_source:
            sources = {source: score(predicted, tags) for source, tags in gold_by_source.items()}
            strict["by_gold_source"] = {
                source: report.strict.to_json() for source, report in sources.items()
            }
            lenient["by_gold_source"] = {
                source: report.lenient.to_json() for source, report in sources.items()
            }
        result.update(strict=strict, lenient=lenient)
    if args.passage_gold:
        gold = TypeAdapter(dict[str, set[str]]).validate_json(args.passage_gold.read_bytes())
        if gold.keys() - by_id.keys():
            parser.error("unknown document IDs in passage gold")
        gold = {
            document_id: concepts for document_id, concepts in gold.items()
            if document_id not in unreviewed and document_id not in unresolved
        }
        result["passage_strict"] = score_passage_report(
            predicted, gold, partial(has_definition, graph)
        )
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
