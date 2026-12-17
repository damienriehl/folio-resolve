"""Score span predictions against manual or reviewed gold and a local FOLIO snapshot."""

from __future__ import annotations

import argparse
import json
from functools import partial
from pathlib import Path

from folio_eval.resolve_labels import folio_cache_file
from folio_eval.span_ontology import has_definition, immediate_neighbors, load_snapshot
from folio_eval.span_schema import SpanAnnotation, SpanDocument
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
        help="Review mode validates native folio-enrich exports and scores confirmed and swapped tags",
    )
    parser.add_argument(
        "--panel-jobs", type=Path, help="Original versioned panel jobs for native review exports"
    )
    parser.add_argument(
        "--allow-unreviewed", action="store_true",
        help="In review mode, exclude documents without review snapshots",
    )
    parser.add_argument(
        "--passage-gold", type=Path, help="JSON object of document IDs to concept sets"
    )
    parser.add_argument("--ontology", type=Path, default=folio_cache_file())
    args = parser.parse_args()
    if args.gold_mode == "manual" and not (args.gold or args.passage_gold):
        parser.error("supply --gold or --passage-gold")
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
    unreviewed: set[str] = set()
    if args.gold or args.gold_mode == "review":
        span_gold: list[SpanAnnotation] = []
        if args.gold_mode == "review":
            try:
                snapshots = load_review_snapshots(args.gold or [], args.panel_jobs, by_id, digest)
            except ValueError as exc:
                parser.error(str(exc))
            unreviewed = by_id.keys() - snapshots.keys()
            if unreviewed and not args.allow_unreviewed:
                parser.error(f"missing review snapshot for {', '.join(sorted(unreviewed))}")
            result["unreviewed_documents"] = sorted(unreviewed)
            documents = [doc for doc in documents if doc.document_id in snapshots]
            predicted = [tag for tag in predicted if tag.document_id in snapshots]
            span_gold = [tag for snapshot in snapshots.values() for tag in snapshot]
        else:
            for path in args.gold:
                try:
                    span_gold.extend(annotations.validate_json(path.read_bytes()))
                except (KeyError, OSError, TypeError, ValueError) as exc:
                    parser.error(f"{path} failed gold validation ({exc})")
        report = score_spans(
            predicted,
            span_gold,
            documents,
            neighbors=lambda concept: immediate_neighbors(graph, concept),
            has_definition=lambda concept: has_definition(graph, concept),
            gold_mode=args.gold_mode,
        )
        result.update(strict=report.strict.to_json(), lenient=report.lenient.to_json())
    if args.passage_gold:
        gold = TypeAdapter(dict[str, set[str]]).validate_json(args.passage_gold.read_bytes())
        if gold.keys() - by_id.keys():
            parser.error("unknown document IDs in passage gold")
        gold = {
            document_id: concepts for document_id, concepts in gold.items()
            if document_id not in unreviewed
        }
        result["passage_strict"] = score_passage_report(
            predicted, gold, partial(has_definition, graph)
        )
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
