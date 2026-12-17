"""Score span/gold JSON arrays against document records and a local FOLIO snapshot."""

from __future__ import annotations

import argparse
import json
from functools import partial
from pathlib import Path

from folio_eval.resolve_labels import folio_cache_file
from folio_eval.span_ontology import has_definition, immediate_neighbors, load_snapshot
from folio_eval.span_schema import SpanAnnotation, SpanDocument
from folio_eval.span_score import score_passage_report, score_spans
from pydantic import TypeAdapter


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--documents", type=Path, required=True, help="SpanDocument JSON array")
    parser.add_argument("--predictions", type=Path, required=True, help="SpanAnnotation JSON array")
    parser.add_argument("--gold", type=Path, help="SpanAnnotation JSON array")
    parser.add_argument(
        "--gold-mode",
        choices=("manual", "review"),
        default="manual",
        help="Use review for imported folio-enrich rows to score only confirmed and swapped tags",
    )
    parser.add_argument(
        "--passage-gold", type=Path, help="JSON object of document IDs to concept sets"
    )
    parser.add_argument("--ontology", type=Path, default=folio_cache_file())
    args = parser.parse_args()
    if not (args.gold or args.passage_gold):
        parser.error("supply --gold or --passage-gold")
    annotations = TypeAdapter(list[SpanAnnotation])
    predicted = annotations.validate_json(args.predictions.read_bytes())
    graph, digest = load_snapshot(args.ontology)
    result: dict[str, object] = {"ontology_sha256": digest}
    documents = TypeAdapter(list[SpanDocument]).validate_json(args.documents.read_bytes())
    by_id = {doc.document_id: doc for doc in documents}
    if len(by_id) != len(documents):
        parser.error("duplicate document IDs")
    for tag in predicted:
        tag.quoted_text(by_id[tag.document_id])
    if args.gold:
        report = score_spans(
            predicted,
            annotations.validate_json(args.gold.read_bytes()),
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
        result["passage_strict"] = score_passage_report(
            predicted, gold, partial(has_definition, graph)
        )
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
