"""Collect the blind panel with a pinned local snapshot and export review jobs."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from collections import Counter
from collections.abc import Mapping, Sequence
from functools import partial
from pathlib import Path
from typing import Any, Literal

from folio_eval.concept_card import concept_card
from folio_eval.enrich_job_export import (
    REVIEW_SOURCE_KEY,
    enrich_job,
    job_content_id,
    panel_job_lock,
    parse_job_cache,
)
from folio_eval.harness_version import require_supported_job_version
from folio_eval.lookup_labels import ExactLabelLookup
from folio_eval.panel_merge import merge_panel, tag_counts_by_layer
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
    runner_collection_kinds,
)
from folio_eval.resolve_labels import folio_cache_file
from folio_eval.span_ontology import has_definition, load_snapshot
from folio_eval.span_schema import Layer, Nonempty, SpanAnnotation, SpanDocument, SpanRecord
from folio_eval.span_score import Counts, score_passage_report
from folio_eval.synthetic_checkpoint import _atomic_write, fsync_directory
from folio_eval.verifier_collect import Runner
from pydantic import TypeAdapter, ValidationError

DEFAULT_TEMPLATE = Path(__file__).parent / "spanbench/h0/prompt_template_v2.md"
RETIRED_TEMPLATE = DEFAULT_TEMPLATE.with_name("prompt_template_v1.md")
DEFAULT_POLICY = Path(__file__).parent / "spanbench/policy_v1.json"
POLICY_KEYS = (
    "repeated_mentions", "defined_terms", "billing_activities",
    "billing_structured_fields", "citations", "generic_nouns",
)
PUBLICATION_RECORD = ".job-publication.json"
STAGED_JOB = ".staged-job.tmp"


class TaggingPolicyError(ValueError):
    pass


class _PolicyRule(SpanRecord):
    status: Literal["proposed", "approved"]
    rule: Nonempty


def _prepare_template(template: str, allow_proposed: bool) -> tuple[str, dict[str, str]]:
    first_line, _, body = template.partition("\n")
    declaration = re.fullmatch(r"<!-- prompt_template: (v[1-9][0-9]*) -->", first_line)
    version = declaration[1] if declaration else None
    if declaration:
        template = body
    if version == "v1" or template == RETIRED_TEMPLATE.read_text(encoding="utf-8"):
        raise TaggingPolicyError(
            "prompt_template_v1.md uses the retired offsets-based reply contract. "
            "Select a quote-based prompt such as prompt_template_v2.md."
        )
    metadata = {"prompt_template_sha256": hashlib.sha256(template.encode("utf-8")).hexdigest()}
    if version is not None:
        metadata["prompt_template"] = version

    marker = "{tagging_policy}"
    if marker not in template:
        if version == "v3":
            raise TaggingPolicyError("the v3 prompt requires exactly one tagging policy placeholder")
        return template, metadata
    if template.count(marker) != 1:
        raise TaggingPolicyError("the prompt requires exactly one tagging policy placeholder")
    try:
        raw = DEFAULT_POLICY.read_bytes()
        policy = TypeAdapter(dict[str, _PolicyRule]).validate_json(raw)
    except (OSError, ValidationError) as exc:
        raise TaggingPolicyError(f"invalid tagging policy: {exc}") from exc
    if policy.keys() != set(POLICY_KEYS):
        raise TaggingPolicyError("the tagging policy must contain all six policy keys")
    proposed = [key for key in POLICY_KEYS if policy[key].status == "proposed"]
    if proposed and not allow_proposed:
        raise TaggingPolicyError(
            f"proposed tagging policy rules: {', '.join(proposed)}. "
            "Approve these rules or pass --allow-proposed-policy."
        )
    block = "\n".join(f"{key}: {policy[key].rule}" for key in POLICY_KEYS)
    return template.replace(marker, block), {
        **metadata,
        "policy_sha256": hashlib.sha256(raw).hexdigest(),
        "policy_status": "proposed" if proposed else "approved",
    }


def _valid_staged_job(staged: Path, job_id: str, document_id: str) -> bool:
    try:
        cache = json.loads(staged.read_bytes())["cache"]
        job = cache["job"]
        metadata = job["result"]["metadata"]
        if metadata["document_id"] != document_id:
            return False
        require_supported_job_version(job_id, metadata.get(REVIEW_SOURCE_KEY))
        body = {key: value for key, value in job.items() if key != "id"}
        return bool(
            cache["jobId"] == job["id"] == job_id == job_content_id(body)
            and cache["normalizedText"] == job["result"]["canonical_text"]["full_text"]
        )
    except (FileNotFoundError, KeyError, RecursionError, TypeError, ValueError):
        return False


def _rollback_publication(current: Path, predecessors: Sequence[str]) -> None:
    jobs = current.parent
    archive = jobs.parent / "superseded"
    (jobs / STAGED_JOB).unlink(missing_ok=True)
    current.unlink(missing_ok=True)
    for name in predecessors:
        original, archived = jobs / name, archive / name
        if not original.exists() and archived.exists():
            archived.replace(original)
    fsync_directory(jobs)
    if predecessors:
        fsync_directory(archive)
    (jobs.parent / PUBLICATION_RECORD).unlink(missing_ok=True)


def _archive_predecessors(jobs: Path, archive: Path, predecessors: Sequence[str]) -> None:
    if predecessors:
        archive.mkdir(exist_ok=True)
        for name in predecessors:
            prior = jobs / name
            if prior.exists():
                prior.replace(archive / name)
        fsync_directory(archive)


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
    if current.exists():
        # Once the replacement is visible, complete the switch. If a sync fails,
        # leave the record so the next recovery can retry the directory updates.
        _archive_predecessors(jobs, archive, predecessors)
        staged.unlink(missing_ok=True)
        fsync_directory(jobs)
        fsync_directory(output)
        record.unlink()
        return
    if any((jobs / name).exists() for name in predecessors) or not _valid_staged_job(
        staged, current.stem, pending["document_id"]
    ):
        _rollback_publication(current, predecessors)
        return
    try:
        if predecessors:
            fsync_directory(archive)
        staged.replace(current)
        fsync_directory(jobs)
        record.unlink()
    except BaseException:
        _rollback_publication(current, predecessors)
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
            metadata = parse_job_cache(path.read_bytes(), path)["job"]["result"]["metadata"]
            prior_document_id = metadata.get("document_id")
            if not isinstance(prior_document_id, str) or not prior_document_id:
                raise ValueError(f"{path}: panel job metadata must have a document_id")
            if prior_document_id == document_id:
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
            _archive_predecessors(jobs, archive, predecessors)
            if not had_current:
                staged.replace(current)
            fsync_directory(jobs)
            record.unlink()
        except BaseException:
            if not had_current:
                _rollback_publication(current, predecessors)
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
    allow_proposed_policy: bool = False,
) -> None:
    collection_kinds = runner_collection_kinds(runners)
    template, policy_metadata = _prepare_template(template, allow_proposed_policy)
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
            policy_sha256=policy_metadata.get("policy_sha256"),
        ):
            document = by_id[collected.document_id]
            reply_completion = dict.fromkeys(runners, None) | {
                name: reply.completion(collection_kinds[name])
                for name, reply in collected.replies.items()
            }
            votes = {
                source: collected.replies[source].tags if succeeded is True else ()
                for source, succeeded in reply_completion.items()
            }
            result = merge_panel(votes)
            # A partial merge can produce a review job. Only complete pairs contribute scores.
            paired = bool(reply_completion) and all(reply_completion.values())
            if paired:
                complete.add(document.document_id)
                tp += result.agreement.tp
                fp += result.agreement.fp
                fn += result.agreement.fn
                merged_tags.extend(result.tags)
                for source, tags in votes.items():
                    predictions[source].extend(tags)
            metadata: dict[str, object] = {
                "reply_completion": reply_completion,
                "collection_kinds": collection_kinds,
                **policy_metadata,
            }
            if document.family is not None:
                metadata["family"] = document.family
            job = enrich_job(
                document,
                result.tags,
                partial(concept_card, graph),
                ontology_sha256=digest,
                is_class=is_class,
                review_set=f"Span benchmark · {document.document_id}",
                additional_metadata=metadata,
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
                "tag_counts_by_layer": tag_counts_by_layer(result.tags),
                "replies": replies,
                "job_id": job_id,
            }
        scored_gold = {key: passage_gold[key] for key in passage_gold.keys() & complete}
        report = {
            **policy_metadata,
            "ontology_sha256": digest,
            "models": model_identities,
            "collection_kinds": collection_kinds,
            "lookup_modes": modes,
            "residual_risks": residual_risks,
            "agreement": Counts(tp, fp, fn).to_json(),
            "tag_counts_by_layer": tag_counts_by_layer(merged_tags),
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
    parser.add_argument("--documents", type=Path, required=True, help="SpanDocument JSON array with optional family")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--ontology", type=Path, default=folio_cache_file())
    parser.add_argument("--prompt", type=Path, default=DEFAULT_TEMPLATE)
    parser.add_argument(
        "--allow-proposed-policy", action="store_true",
        help="Allow v3 collection with proposed tagging policy rules",
    )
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
        help="Rebuild from stored replies using the original inputs. Replies without collection "
        "evidence are diagnostic only.",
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
    try:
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
            allow_proposed_policy=args.allow_proposed_policy,
        )
    except TaggingPolicyError as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
