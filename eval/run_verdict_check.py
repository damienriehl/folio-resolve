"""Check human verdicts from the review export and create focused review jobs."""

from __future__ import annotations

import argparse
import json
from functools import partial
from pathlib import Path

from folio_eval.concept_card import concept_card
from folio_eval.panel_tag import LookupClaudeRunner, LookupCodexRunner, lookup_workspace
from folio_eval.resolve_labels import folio_cache_file
from folio_eval.span_ontology import load_snapshot
from folio_eval.span_schema import SpanAnnotation, SpanDocument
from folio_eval.verdict_check import (
    check_verdicts,
    publish_verdict_check,
    review_export_annotations,
)
from pydantic import TypeAdapter


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--documents", type=Path, required=True, help="SpanDocument JSON array")
    parser.add_argument(
        "--verdicts",
        type=Path,
        nargs="+",
        required=True,
        help="Folio-enrich review exports bound to original panel jobs",
    )
    parser.add_argument(
        "--panel-jobs", type=Path, help="Original panel jobs for native review exports"
    )
    parser.add_argument("--ontology", type=Path, default=folio_cache_file())
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--runner", choices=("claude", "codex"), required=True)
    parser.add_argument("--model", required=True)
    args = parser.parse_args()
    if (args.output / "verdict-check.json").exists() or (args.output / "jobs").exists():
        parser.error("choose a fresh output directory")
    documents = TypeAdapter(list[SpanDocument]).validate_json(args.documents.read_bytes())
    by_id = {doc.document_id: doc for doc in documents}
    if len(by_id) != len(documents):
        parser.error("duplicate document IDs")
    runner = (
        LookupClaudeRunner(args.model) if args.runner == "claude" else LookupCodexRunner(args.model)
    )
    with lookup_workspace(args.ontology, args.output) as cwd:
        graph, digest = load_snapshot(cwd / "FOLIO.owl")
        lookup = partial(concept_card, graph)
        verdicts: list[SpanAnnotation] = []
        for path in args.verdicts:
            payload = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(payload, list):
                parser.error(
                    f"{path} has no original job ID to verify placements. "
                    "Rerun the original panel with --relocate and re-export a native review."
                )
            if args.panel_jobs is None:
                parser.error("supply --panel-jobs for native folio-enrich review exports")
            verdicts.extend(review_export_annotations(payload, args.panel_jobs, by_id, digest))

        def is_class(iri: str) -> bool:
            node = graph[iri]
            return node is not None and node.iri == iri

        questions = check_verdicts(documents, verdicts, runner, cwd=cwd, lookup=lookup)
        publish_verdict_check(
            documents,
            questions,
            args.output,
            lookup,
            ontology_sha256=digest,
            is_class=is_class,
        )


if __name__ == "__main__":
    main()
