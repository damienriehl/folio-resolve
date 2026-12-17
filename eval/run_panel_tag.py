"""Collect the blind panel with a pinned local snapshot and export review jobs."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from collections.abc import Mapping, Sequence
from functools import partial
from pathlib import Path
from typing import Any

from folio_eval.concept_card import concept_card
from folio_eval.enrich_job_export import (
    enrich_job,
    job_content_id,
    panel_job_lock,
    require_current_placement_version,
)
from folio_eval.lookup_labels import ExactLabelLookup
from folio_eval.panel_merge import merge_panel
from folio_eval.panel_tag import (
    INLINE_CANDIDATE_LIMIT,
    LookupClaudeRunner,
    LookupCodexRunner,
    LookupMode,
    NarrativeSources,
    PanelReply,
    collect_panel,
    inline_candidates,
    lookup_workspace,
)
from folio_eval.resolve_labels import folio_cache_file
from folio_eval.span_ontology import has_definition, load_snapshot
from folio_eval.span_schema import Layer, SpanAnnotation, SpanDocument
from folio_eval.span_score import Counts, score_passage_report
from folio_eval.synthetic_checkpoint import _atomic_write, fsync_directory
from folio_eval.verifier_collect import Runner
from pydantic import TypeAdapter

DEFAULT_TEMPLATE = Path(__file__).parent / "spanbench/h0/prompt_template_v2.md"
PUBLICATION_RECORD = ".job-publication.json"
STAGED_JOB = ".staged-job.tmp"


def _valid_staged_job(staged: Path, job_id: str, document_id: str) -> bool:
    try:
        cache = json.loads(staged.read_bytes())["cache"]
        job = cache["job"]
        metadata = job["result"]["metadata"]
        if metadata["document_id"] != document_id:
            return False
        require_current_placement_version(job_id, metadata)
        body = {key: value for key, value in job.items() if key != "id"}
        return bool(
            cache["jobId"] == job["id"] == job_id == job_content_id(body)
            and cache["normalizedText"] == job["result"]["canonical_text"]["full_text"]
        )
    except (FileNotFoundError, KeyError, RecursionError, TypeError, ValueError):
        return False


def _rollback_publication(current: Path, predecessors: Sequence[str], *, had_current: bool) -> None:
    jobs = current.parent
    archive = jobs.parent / "superseded"
    (jobs / STAGED_JOB).unlink(missing_ok=True)
    if not had_current:
        current.unlink(missing_ok=True)
    for name in predecessors:
        original, archived = jobs / name, archive / name
        if not original.exists() and archived.exists():
            archived.replace(original)
    fsync_directory(jobs)
    if predecessors:
        fsync_directory(archive)
    (jobs.parent / PUBLICATION_RECORD).unlink(missing_ok=True)


def _recover_publication(output: Path) -> None:
    """Resolve an interrupted publication while holding the publication lock."""
    record = output / PUBLICATION_RECORD
    try:
        pending = json.loads(record.read_bytes())
    except FileNotFoundError:
        return
    jobs, archive = output / "jobs", output / "superseded"
    predecessors = pending["predecessors"]
    current = jobs / pending["replacement"]
    staged = jobs / STAGED_JOB
    replacement_visible = current.exists()
    # A legacy first publication could only record a replacement that was new.
    had_current = pending.get("had_current", replacement_visible and bool(predecessors))
    ambiguous_legacy = "had_current" not in pending and had_current
    if any((jobs / name).exists() for name in predecessors) or not (
        replacement_visible or _valid_staged_job(staged, current.stem, pending["document_id"])
    ):
        _rollback_publication(current, predecessors, had_current=had_current)
        return
    try:
        if predecessors:
            fsync_directory(archive)
        if replacement_visible:
            staged.unlink(missing_ok=True)
        else:
            staged.replace(current)
        fsync_directory(jobs)
        record.unlink()
    except BaseException:
        # With a visible replacement and archived predecessors, a legacy journal
        # cannot tell us whether the replacement was already current. Leave the
        # single visible job and journal for the next recovery attempt.
        if not ambiguous_legacy:
            _rollback_publication(current, predecessors, had_current=had_current)
        raise


def _publish_job(output: Path, document_id: str, job: dict[str, Any]) -> None:
    """Record the switch, stage the job durably, then archive and publish it."""
    output.mkdir(parents=True, exist_ok=True)
    with panel_job_lock(output):
        _recover_publication(output)
        jobs, archive = output / "jobs", output / "superseded"
        jobs.mkdir(exist_ok=True)
        current = jobs / f'{job["cache"]["jobId"]}.json'
        staged = jobs / STAGED_JOB
        record = output / PUBLICATION_RECORD
        predecessors = []
        for path in sorted(jobs.glob("*.json")):
            if path == current:
                continue
            metadata = json.loads(path.read_bytes())["cache"]["job"]["result"]["metadata"]
            if metadata["document_id"] == document_id:
                predecessors.append(path.name)
        had_current = current.exists()
        if had_current and not predecessors:
            return
        if predecessors:
            archive.mkdir(exist_ok=True)
        try:
            _atomic_write(
                record,
                {
                    "replacement": current.name,
                    "document_id": document_id,
                    "predecessors": predecessors,
                    "had_current": had_current,
                },
            )
            if not had_current:
                _atomic_write(staged, job)
            for name in predecessors:
                (jobs / name).replace(archive / name)
            if predecessors:
                fsync_directory(archive)
            if not had_current:
                staged.replace(current)
            fsync_directory(jobs)
            record.unlink()
        except BaseException:
            _rollback_publication(current, predecessors, had_current=had_current)
            raise


def run_panel(
    documents: Sequence[SpanDocument],
    runners: dict[str, Runner],
    *,
    ontology: Path,
    template: str,
    output: Path,
    model_identities: dict[str, str],
    passage_gold: dict[str, set[str]],
    narrative_sources: NarrativeSources | None = None,
    lookup_modes: Mapping[str, LookupMode] | None = None,
    relocate: bool = False,
) -> None:
    by_id = {doc.document_id: doc for doc in documents}
    if len(by_id) != len(documents):
        raise ValueError("duplicate document IDs")
    if passage_gold.keys() - by_id.keys():
        raise ValueError("unknown document IDs in passage gold")
    if narrative_sources is not None and narrative_sources.keys() - by_id.keys():
        raise ValueError("unknown document IDs in narrative sources")
    configured_modes = lookup_modes or {}
    if configured_modes.keys() - runners.keys():
        raise ValueError("lookup modes must match runner names")
    if output.is_dir():
        with panel_job_lock(output):
            _recover_publication(output)
    modes = {source: configured_modes.get(source, "mcp") for source in runners}
    inline_sources = {source for source, mode in modes.items() if mode == "inline"}
    residual_risks = []
    if inline_sources:
        residual_risks.append(
            f"Inline lookup is recall-limited. Each table contains at most "
            f"{INLINE_CANDIDATE_LIMIT} concepts matched by a snapshot label or alternate "
            "label across up to six words. Concepts expressed only by unmatched wording "
            "or excluded by the cap are unavailable to those sources."
        )
    per_document: dict[str, object] = {}
    tag_counts_by_source = {source: Counter(PanelReply().tag_counts()) for source in runners}
    predictions: dict[str, list[SpanAnnotation]] = {source: [] for source in runners}
    merged_tags: list[SpanAnnotation] = []
    complete: set[str] = set()
    tp = fp = fn = 0
    with lookup_workspace(ontology, output) as cwd:
        graph, digest = load_snapshot(cwd / "FOLIO.owl")
        labels = ExactLabelLookup(graph) if inline_sources else None
        candidate_lookup = partial(inline_candidates, labels) if labels is not None else None
        legacy_candidate_lookups = (
            (
                partial(inline_candidates, labels, include_in_word_punctuation=False),
                partial(inline_candidates, labels, include_punctuation_only=False),
                partial(
                    inline_candidates,
                    labels,
                    preserve_edge_punctuation=False,
                    include_punctuation_only=False,
                ),
            )
            if labels is not None
            else ()
        )

        def is_class(iri: str) -> bool:
            node = graph[iri]
            return node is not None and node.iri == iri

        def concept_exists(iri: str, layer: Layer) -> bool:
            if layer == "property":
                prop = graph.get_property(iri)
                return prop is not None and prop.iri == iri
            return is_class(iri)

        for collected in collect_panel(
            documents,
            runners,
            template=template,
            cwd=cwd,
            checkpoint_dir=output / "checkpoints",
            ontology_sha256=digest,
            concept_exists=concept_exists,
            model_identities=model_identities,
            narrative_sources=narrative_sources,
            inline_sources=inline_sources,
            candidate_lookup=candidate_lookup,
            legacy_candidate_lookups=legacy_candidate_lookups,
            relocate=relocate,
        ):
            document = by_id[collected.document_id]
            votes = {name: reply.tags for name, reply in collected.replies.items()}
            result = merge_panel(votes)
            # A partial merge can produce a review job. Only complete pairs contribute scores.
            paired = all(reply.succeeded for reply in collected.replies.values())
            if paired:
                complete.add(document.document_id)
                tp += result.agreement.tp
                fp += result.agreement.fp
                fn += result.agreement.fn
                merged_tags.extend(result.tags)
                for source, tags in votes.items():
                    predictions[source].extend(tags)
            job = enrich_job(
                document,
                result.tags,
                partial(concept_card, graph),
                ontology_sha256=digest,
                is_class=is_class,
                review_set=f"Span benchmark · {document.document_id}",
            )
            job_id = job["cache"]["jobId"]
            _publish_job(output, document.document_id, job)
            replies = {}
            for name, reply in collected.replies.items():
                tag_counts = reply.tag_counts()
                tag_counts_by_source[name].update(tag_counts)
                replies[name] = {
                    **tag_counts,
                    "location_coverage": {
                        "located": tag_counts["located"],
                        "returned": tag_counts["tags_returned"],
                    },
                    "tag_count": len(reply.tags),
                    "succeeded": reply.succeeded,
                    "error": reply.error,
                    "unknown_concepts": reply.unknown_concepts,
                }
            per_document[document.document_id] = {
                "agreement": result.agreement.to_json() if paired else None,
                "replies": replies,
                "job_id": job_id,
            }
        scored_gold = {key: passage_gold[key] for key in passage_gold.keys() & complete}
        report = {
            "ontology_sha256": digest,
            "models": model_identities,
            "lookup_modes": modes,
            "residual_risks": residual_risks,
            "agreement": Counts(tp, fp, fn).to_json(),
            "coverage": {"complete": len(complete), "total": len(documents)},
            "tag_counts_by_source": tag_counts_by_source,
            "location_coverage_by_source": {
                name: {"located": counts["located"], "returned": counts["tags_returned"]}
                for name, counts in tag_counts_by_source.items()
            },
            "documents": per_document,
            "passage_strict": {
                "coverage": {"complete": len(scored_gold), "total": len(passage_gold)},
                "models": {
                    name: score_passage_report(tags, scored_gold, partial(has_definition, graph))
                    for name, tags in predictions.items()
                },
                "merged": score_passage_report(
                    merged_tags,
                    scored_gold,
                    partial(has_definition, graph),
                ),
            },
        }
        _atomic_write(output / "panel-report.json", report)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--documents", type=Path, required=True, help="SpanDocument JSON array")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--ontology", type=Path, default=folio_cache_file())
    parser.add_argument("--prompt", type=Path, default=DEFAULT_TEMPLATE)
    parser.add_argument("--passage-gold", type=Path, help="Document IDs to benchmark concept sets")
    parser.add_argument(
        "--sources",
        type=Path,
        help="JSON mapping document IDs to narrative [start, end] code-point ranges for classes and properties",
    )
    parser.add_argument("--claude-model", required=True)
    parser.add_argument("--codex-model", required=True)
    for source in ("claude", "codex"):
        parser.add_argument(
            f"--{source}-lookup",
            choices=("mcp", "inline"),
            default="mcp",
            help="FOLIO lookup tool or a recall-limited candidate table (default: %(default)s)",
        )
    parser.add_argument(
        "--relocate",
        action="store_true",
        help="Rebuild review jobs and reports from stored raw replies using the original inputs",
    )
    args = parser.parse_args()
    documents = TypeAdapter(list[SpanDocument]).validate_json(args.documents.read_bytes())
    gold = (
        TypeAdapter(dict[str, set[str]]).validate_json(args.passage_gold.read_bytes())
        if args.passage_gold
        else {}
    )
    sources = (
        TypeAdapter(dict[str, list[tuple[int, int]]]).validate_json(
            args.sources.read_bytes(), strict=True
        )
        if args.sources
        else None
    )
    run_panel(
        documents,
        {
            "claude": (
                LookupClaudeRunner(args.claude_model, lookup_mode="inline")
                if args.claude_lookup == "inline"
                else LookupClaudeRunner(args.claude_model)
            ),
            "codex": (
                LookupCodexRunner(args.codex_model, lookup_mode="inline")
                if args.codex_lookup == "inline"
                else LookupCodexRunner(args.codex_model)
            ),
        },
        ontology=args.ontology,
        template=args.prompt.read_text(encoding="utf-8"),
        output=args.output,
        model_identities={"claude": args.claude_model, "codex": args.codex_model},
        passage_gold=gold,
        narrative_sources=sources,
        lookup_modes={"claude": args.claude_lookup, "codex": args.codex_lookup},
        relocate=args.relocate,
    )


if __name__ == "__main__":
    main()
