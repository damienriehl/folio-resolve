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
from folio_eval.verdict_check import group_review_snapshots, load_review_snapshots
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
        "--panel-jobs", type=Path, help="Current panel jobs directory for native review exports"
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
    parser.add_argument("--by-policy", action="store_true", help="Report each review policy separately")
    parser.add_argument("--require-settled-policy", action="store_true", help="Refuse proposed policies")
    parser.add_argument("--ontology", type=Path, default=folio_cache_file())
    args = parser.parse_args()
    if args.gold_mode == "manual" and not (args.gold or args.passage_gold):
        parser.error("supply --gold or --passage-gold")
    if args.require_human_reviewed and args.gold_mode != "review":
        parser.error("--require-human-reviewed requires --gold-mode review")
    if (args.by_policy or args.require_settled_policy) and args.gold_mode != "review":
        parser.error("--by-policy and --require-settled-policy require --gold-mode review")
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
    passage_gold = (
        TypeAdapter(dict[str, set[str]]).validate_json(args.passage_gold.read_bytes())
        if args.passage_gold else None
    )
    if passage_gold is not None and passage_gold.keys() - by_id.keys():
        parser.error("unknown document IDs in passage gold")
    neighbors = cache(partial(immediate_neighbors, graph))
    defined = cache(partial(has_definition, graph))

    def tables(
        score_documents: list[SpanDocument],
        predictions: list[SpanAnnotation],
        span_gold: list[SpanAnnotation] | None,
        *,
        sources: dict[str, list[SpanAnnotation]] | None = None,
        label: str | None = None,
    ) -> dict[str, object]:
        report: dict[str, object] = {}
        table_label = {"label": label} if label is not None else {}
        if span_gold is not None:
            score = partial(score_spans, documents=score_documents, neighbors=neighbors, has_definition=defined)
            combined = score(predictions, span_gold)
            strict = {**table_label, **combined.strict.to_json()}
            lenient = {**table_label, **combined.lenient.to_json()}
            if sources is not None:
                source_scores = {source: score(predictions, tags) for source, tags in sources.items()}
                strict["by_gold_source"] = {
                    source: {**table_label, **scores.strict.to_json()} for source, scores in source_scores.items()
                }
                lenient["by_gold_source"] = {
                    source: {**table_label, **scores.lenient.to_json()} for source, scores in source_scores.items()
                }
            report.update(strict=strict, lenient=lenient)
        if passage_gold is not None:
            passage = {
                doc.document_id: passage_gold[doc.document_id]
                for doc in score_documents if doc.document_id in passage_gold
            }
            report["passage_strict"] = {**table_label, **score_passage_report(predictions, passage, defined)}
        return report

    if args.gold_mode == "manual":
        span_gold: list[SpanAnnotation] | None = None
        if args.gold:
            span_gold = []
            for path in args.gold:
                try:
                    span_gold.extend(
                        tag for tag in annotations.validate_json(path.read_bytes())
                        if tag.layer in args.layers
                    )
                except (KeyError, OSError, TypeError, ValueError) as exc:
                    parser.error(f"{path} failed gold validation ({exc})")
        result.update(tables(documents, predicted, span_gold))
    else:
        try:
            snapshots = load_review_snapshots(
                args.gold or [], args.panel_jobs, by_id, digest, layers=args.layers,
            )
            unreviewed = by_id.keys() - snapshots.keys()
            if unreviewed and not args.allow_unreviewed:
                parser.error(f"missing review snapshot for {', '.join(sorted(unreviewed))}")
            unresolved = {
                document_id: snapshot.unresolved_count for document_id, snapshot in snapshots.items()
                if snapshot.unresolved_count
            }
            groups = group_review_snapshots(
                {doc: snapshot for doc, snapshot in snapshots.items() if doc not in unresolved},
                by_policy=args.by_policy,
                require_settled_policy=args.require_settled_policy,
            )
        except ValueError as exc:
            parser.error(str(exc))
        if not args.by_policy:
            policy = next(iter(groups), None)
            result["policy"] = policy.header() if policy else None
        preview_count = sum(len(group) for policy, group in groups.items() if policy.preview)
        result.update(
            unreviewed_documents=sorted(unreviewed),
            unresolved_documents=unresolved,
            review_coverage={
                "scored": sum(len(group) for policy, group in groups.items() if not policy.preview),
                **({"preview": preview_count} if preview_count else {}),
                "excluded_incomplete": len(unreviewed),
                "excluded_unresolved": len(unresolved),
            },
        )
        reports = []
        for policy, group in groups.items():
            sources: dict[str, list[SpanAnnotation]] = {"human_reviewed": [], "panel_agreed": []}
            for snapshot in group.values():
                if not snapshot.gold_eligible(policy) and not (policy.preview and snapshot.policy == policy):
                    continue
                for tag in snapshot.annotations:
                    if tag.reviewer_verdict in {"confirmed", "swapped"}:
                        sources["human_reviewed"].append(tag)
                    elif tag.reviewer_verdict == "unreviewed" and not args.require_human_reviewed:
                        sources["panel_agreed"].append(tag)
            scores = tables(
                [doc for doc in documents if doc.document_id in group],
                [tag for tag in predicted if tag.document_id in group],
                [tag for tags in sources.values() for tag in tags],
                sources=sources,
                label=policy.label if policy.preview else None,
            )
            reports.append({"policy": policy.header(), "documents": sorted(group), **scores})
        if args.by_policy or any(policy.preview for policy in groups):
            result["policy_groups"] = reports
        elif reports:
            result.update(reports[0])
        else:
            result.update(tables([], [], [], sources={"human_reviewed": [], "panel_agreed": []}))
    print(json.dumps(result, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
