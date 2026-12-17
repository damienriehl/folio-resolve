"""Check human verdicts from the review export and create focused review jobs."""

from __future__ import annotations

import argparse
from functools import partial
from pathlib import Path

from folio_eval.concept_card import concept_card
from folio_eval.panel_tag import LookupClaudeRunner, LookupCodexRunner, lookup_workspace
from folio_eval.resolve_labels import folio_cache_file
from folio_eval.span_ontology import load_snapshot
from folio_eval.span_schema import LAYERS, SpanDocument
from folio_eval.synthetic_checkpoint import _atomic_write
from folio_eval.verdict_check import (
    check_verdicts,
    group_review_snapshots,
    load_review_snapshots,
    publish_verdict_check,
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
        "--panel-jobs", type=Path, help="Current panel jobs directory for native review exports"
    )
    parser.add_argument(
        "--layers", choices=LAYERS, nargs="+", default=LAYERS,
        help="Layers to check. Use class alone for exports without non-class original candidates.",
    )
    parser.add_argument("--ontology", type=Path, default=folio_cache_file())
    parser.add_argument("--by-policy", action="store_true", help="Check each review policy separately")
    parser.add_argument("--require-settled-policy", action="store_true", help="Refuse proposed policies")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--runner", choices=("claude", "codex"), required=True)
    parser.add_argument("--model", required=True)
    args = parser.parse_args()
    if (
        (args.output / "verdict-check.json").exists()
        or (args.output / "jobs").exists()
        or any(args.output.glob("policy-*"))
    ):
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
        try:
            snapshots = load_review_snapshots(
                args.verdicts, args.panel_jobs, by_id, digest, layers=args.layers,
            )
            groups = group_review_snapshots(
                snapshots, by_policy=args.by_policy, require_settled_policy=args.require_settled_policy,
            )
        except ValueError as exc:
            parser.error(str(exc))

        def is_class(iri: str) -> bool:
            node = graph[iri]
            return node is not None and node.iri == iri

        reports = []
        separated = args.by_policy or any(policy.preview for policy in groups)
        for index, (policy, group) in enumerate(groups.items(), start=1):
            group_documents = [doc for doc in documents if doc.document_id in group]
            verdicts = [tag for snapshot in group.values() for tag in snapshot.annotations]
            questions = check_verdicts(group_documents, verdicts, runner, cwd=cwd, lookup=lookup)
            output = args.output / f"policy-{index}" if separated else args.output
            report = publish_verdict_check(
                group_documents, questions, output, lookup,
                ontology_sha256=digest, is_class=is_class, policy=policy,
            )
            if separated:
                reports.append({**report, "documents": sorted(group), "directory": output.name})
        if separated:
            _atomic_write(args.output / "verdict-check.json", {
                "ontology_sha256": digest,
                **({"policy": reports[0]["policy"]} if reports and not args.by_policy else {}),
                "policy_groups": reports,
            })


if __name__ == "__main__":
    main()
