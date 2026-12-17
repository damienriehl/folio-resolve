"""Blind panel collection with validated per-document checkpoints."""

from __future__ import annotations

import fcntl
import hashlib
import json
import logging
import os
import re
import shlex
import subprocess
import sys
import tempfile
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence, Set
from contextlib import contextmanager
from dataclasses import dataclass
from functools import cached_property, partial
from itertools import islice, product
from pathlib import Path
from textwrap import shorten
from typing import TYPE_CHECKING, Annotated, ClassVar, Literal

from pydantic import Field, ValidationError, field_validator

from .harness_version import HARNESS_VERSION, MIN_COLLECTION_EVIDENCE_VERSION
from .span_schema import (
    Layer,
    LineageStep,
    Nonempty,
    RejectedCandidate,
    SpanAnnotation,
    SpanDocument,
    SpanRecord,
)
from .synthetic_checkpoint import _atomic_write
from .verifier_collect import Runner, RunnerReply

if TYPE_CHECKING:
    from .concept_card import ConceptCard
    from .lookup_labels import ExactLabelLookup

LOGGER = logging.getLogger(__name__)
CHECKPOINT_VERSION = 2
PLACEMENT_VERSION = 1
REPLY_VERSION = 1
ENV = "/usr/bin/env"
ConceptExists = Callable[[str, Layer], bool]
NarrativeSources = Mapping[str, Sequence[tuple[int, int]]]
LookupMode = Literal["mcp", "inline"]
_LocationFailure = Literal["unlocatable", "ambiguous", "boundary"]
_WHITESPACE = re.compile(r"\s+")
_WORD = re.compile(r"\w+(?:[\u2019'-]\w+)*")
_NONWORD = re.compile(r"[^\w]+")
INLINE_CANDIDATE_LIMIT = 128
_MCP_GUIDANCE = (
    "Use the FOLIO lookup tool with an operation (search, card, parents, or children), "
    "a query, and an optional result limit. Search with a label phrase, then use card, "
    "parents, or children with a returned IRI to verify important choices. "
    "Report only IRIs verified in the supplied snapshot."
)
_INLINE_GUIDANCE = (
    "Use only concepts from the table below for tags and rejected candidates. This table is "
    "the supplied FOLIO snapshot evidence and takes precedence over any directions to use "
    "lookup tools. No lookup tools are available. Use a class row for an individual tag "
    "and a property row for a property tag. Return the same tags and rejected_candidates "
    "JSON format. Return an empty tags array if no candidate applies."
)


@dataclass(frozen=True)
class InlineCandidate:
    card: ConceptCard
    layer: Literal["class", "property"]


def inline_candidates(
    labels: ExactLabelLookup,
    text: str,
    *,
    limit: int = INLINE_CANDIDATE_LIMIT,
    preserve_edge_punctuation: bool = True,
    include_punctuation_only: bool = True,
    include_in_word_punctuation: bool = True,
) -> tuple[InlineCandidate, ...]:
    """Rank by matched phrase length, matching case, first occurrence, and IRI."""
    from .concept_card import concept_card

    words = list(_WORD.finditer(text))
    starts: list[tuple[int, ...]] = [(word.start(),) for word in words]
    ends: list[tuple[int, ...]] = [(word.end(),) for word in words]
    if preserve_edge_punctuation:
        # Include punctuation from the gaps on both sides of each word.
        for i, word in enumerate(words):
            prev_end = words[i - 1].end() if i else 0
            next_start = words[i + 1].start() if i + 1 < len(words) else len(text)
            starts[i] += tuple(
                islice(
                    (j for j in range(word.start() - 1, prev_end - 1, -1) if not text[j].isspace()),
                    labels.max_label_length,
                )
            )
            ends[i] += tuple(
                islice(
                    (j + 1 for j in range(word.end(), next_start) if not text[j].isspace()),
                    labels.max_label_length,
                )
            )
    best: dict[str, tuple[int, bool, int]] = {}
    for i, first in enumerate(starts):
        for length, last in enumerate(ends[i : i + 6], 1):
            for start, end in product(first, last):
                for iri, case_matches in labels.matches(text[start:end]):
                    rank = (-length, not case_matches, start)
                    if iri not in best or rank < best[iri]:
                        best[iri] = rank
    if include_punctuation_only:
        if include_in_word_punctuation:
            gaps: Iterable[tuple[int, int]] = (match.span() for match in _NONWORD.finditer(text))
        else:
            # Reconstruct tables that only searched gaps between whole words.
            gaps = zip(
                [0, *(word.end() for word in words)],
                [*(word.start() for word in words), len(text)],
                strict=True,
            )
        for lo, hi in gaps:
            gap, offsets = _normalize_with_offsets(text[lo:hi])
            for i, char in enumerate(gap):
                if char == " ":
                    continue
                for j in range(i, min(i + labels.max_label_length, len(gap))):
                    if gap[j] == " ":
                        continue
                    for iri, case_matches in labels.matches(gap[i : j + 1]):
                        rank = (0, not case_matches, lo + offsets[i])
                        if iri not in best or rank < best[iri]:
                            best[iri] = rank
    graph = labels.graph
    return tuple(
        InlineCandidate(
            concept_card(graph, iri, include_property_path=True),
            "class" if graph[iri] else "property",
        )
        for iri in sorted(best, key=lambda iri: (best[iri], iri))[:limit]
    )


def _candidate_table(candidates: Sequence[InlineCandidate]) -> str:
    rows = [
        "| IRI | Label | Layer | Definition | Parent path |",
        "| --- | --- | --- | --- | --- |",
    ]
    for row in candidates:
        card = row.card
        values = (
            card.iri,
            card.preferred_label,
            row.layer,
            shorten(card.definition, width=200, placeholder="…") if card.definition else "",
            " > ".join(card.parent_path),
        )
        rows.append(
            "| " + " | ".join(" ".join(value.split()).replace("|", r"\|") for value in values) + " |"
        )
    return "\n".join(rows)


class _Rejected(SpanRecord):
    concept: Nonempty | None
    reason: Nonempty


class _ProposedTag(SpanRecord):
    quote: str
    before: str
    after: str
    layer: Layer
    concept: Nonempty | None
    confidence: Annotated[float, Field(ge=0, le=1, strict=True)]
    reason: Nonempty | None = None
    rejected_candidates: tuple[_Rejected, ...]


class _Proposal(SpanRecord):
    tags: tuple[_ProposedTag, ...]
    error: object = None


def _normalize_with_offsets(text: str) -> tuple[str, list[int]]:
    pieces: list[str] = []
    offsets: list[int] = []
    end = 0
    for run in _WHITESPACE.finditer(text):
        pieces.extend((text[end : run.start()], " "))
        offsets.extend(range(end, run.start() + 1))
        end = run.end()
    pieces.append(text[end:])
    offsets.extend(range(end, len(text)))
    return "".join(pieces), offsets


def _letter_or_digit(char: str) -> bool:
    return char.isalpha() or char.isdigit()


@dataclass(frozen=True)
class _SpanLocator:
    text: str

    @cached_property
    def normalized(self) -> tuple[str, list[int]]:
        return _normalize_with_offsets(self.text)

    def locate(self, tag: _ProposedTag) -> tuple[int, int] | _LocationFailure:
        quote = _WHITESPACE.sub(" ", tag.quote).strip()
        if not quote:
            return "unlocatable"

        contexts = [("", "")]
        if tag.before or tag.after:
            # Whitespace trimmed from either quote edge still separates it from supplied context.
            before = (
                _WHITESPACE.sub(" ", tag.before + (" " if tag.quote[0].isspace() else ""))
                if tag.before
                else ""
            )
            after = (
                _WHITESPACE.sub(" ", (" " if tag.quote[-1].isspace() else "") + tag.after)
                if tag.after
                else ""
            )
            contexts.insert(0, (before, after))

        text, offsets = self.normalized
        left_word = _letter_or_digit(quote[0])
        right_word = _letter_or_digit(quote[-1])
        for before, after in contexts:
            phrase = before + quote + after
            match = text.find(phrase)
            if match == -1:
                continue
            accepted = None
            while match != -1:
                start = match + len(before)
                end = start + len(quote)
                if not (
                    (left_word and start > 0 and _letter_or_digit(text[start - 1]))
                    or (right_word and end < len(text) and _letter_or_digit(text[end]))
                ):
                    if accepted is not None:
                        return "ambiguous"
                    accepted = (offsets[start], offsets[end - 1] + 1)
                match = text.find(phrase, match + 1)
            if accepted is not None:
                return accepted
            if before or after:
                return "boundary"
        return "unlocatable"


class CompletedTurn(SpanRecord):
    kind: Literal["event_stream"] = "event_stream"
    turn_number: Annotated[int, Field(ge=1)]
    answer_sha256: str


class NonErrorResult(SpanRecord):
    kind: Literal["single_object"] = "single_object"
    is_error: bool
    answer_sha256: str


CollectionKind = Literal["event_stream", "single_object"]


def runner_collection_kinds(runners: Mapping[str, Runner]) -> dict[str, CollectionKind]:
    kinds: dict[str, CollectionKind] = {}
    for source, runner in runners.items():
        kind = getattr(runner, "collection_kind", None)
        if kind not in ("event_stream", "single_object"):
            raise ValueError(f"runner {source} must declare a valid collection_kind")
        kinds[source] = kind
    return kinds


class CollectionEvidence(SpanRecord):
    harness_version: int
    completion: Annotated[CompletedTurn | NonErrorResult, Field(discriminator="kind")]

    def verifies(self, answer: str, expected_kind: CollectionKind) -> bool:
        return (
            MIN_COLLECTION_EVIDENCE_VERSION <= self.harness_version <= HARNESS_VERSION
            and self.completion.kind == expected_kind
            and self.completion.answer_sha256 == _answer_digest(answer)
            and (isinstance(self.completion, CompletedTurn) or self.completion.is_error is False)
        )


def _answer_digest(answer: str) -> str:
    return hashlib.sha256(answer.encode("utf-8", errors="surrogatepass")).hexdigest()


@dataclass(frozen=True)
class CollectedReply(RunnerReply):
    collection: CollectionEvidence


class PanelReply(SpanRecord):
    tags: tuple[SpanAnnotation, ...] = ()
    unknown_concepts: int = 0
    error: str | None = None
    raw_reply: str | None = None
    placement_version: int | None = None
    reply_version: int | None = None
    harness_version: int | None = None
    collection: CollectionEvidence | None = None
    tags_returned: int = 0
    dropped_unlocatable: int = 0
    dropped_ambiguous: int = 0
    dropped_boundary: int = 0
    dropped_unknown_concept: int = 0
    dropped_outside_narrative: int = 0
    dropped_outside_candidates: int = 0
    dropped_outside_rejected_candidates: int = 0

    @field_validator("collection", mode="before")
    @classmethod
    def _read_collection(cls, value: object) -> CollectionEvidence | None:
        try:
            return CollectionEvidence.model_validate(value, strict=True) if value is not None else None
        except ValidationError:
            return None

    def verifies_collection(self, expected_kind: CollectionKind) -> bool:
        return (
            self.raw_reply is not None
            and self.collection is not None
            and self.collection.verifies(self.raw_reply, expected_kind)
        )

    def completion(self, expected_kind: CollectionKind) -> bool | None:
        if self.error != "unverified" and self.verifies_collection(expected_kind):
            return self.succeeded
        return False if self.error == "runner_failed" else None

    @property
    def succeeded(self) -> bool:
        return self.error is None and (bool(self.tags) or self.tags_returned == 0)

    def tag_counts(self) -> dict[str, int]:
        return {
            "tags_returned": self.tags_returned,
            "located": len(self.tags),
            "dropped_unlocatable": self.dropped_unlocatable,
            "dropped_ambiguous": self.dropped_ambiguous,
            "dropped_boundary": self.dropped_boundary,
            "dropped_unknown_concept": self.dropped_unknown_concept,
            "dropped_outside_narrative": self.dropped_outside_narrative,
            "dropped_outside_candidates": self.dropped_outside_candidates,
            "dropped_outside_rejected_candidates": self.dropped_outside_rejected_candidates,
        }


class PanelDocument(SpanRecord):
    fingerprint: str
    document_id: str
    replies: dict[str, PanelReply]


def parse_panel_reply(
    reply: RunnerReply,
    document: SpanDocument,
    source: str,
    concept_exists: ConceptExists,
    *,
    narrative: Sequence[tuple[int, int]] | None = None,
    candidate_iris: Set[str] | None = None,
    _locator: _SpanLocator | None = None,
) -> PanelReply:
    try:
        parsed = _Proposal.model_validate_json(reply.events)
    except ValidationError:
        return PanelReply(
            error="invalid_response", raw_reply=reply.events, placement_version=PLACEMENT_VERSION,
            reply_version=REPLY_VERSION, harness_version=HARNESS_VERSION,
        )
    locator = _locator if _locator is not None else _SpanLocator(document.text)
    tags: list[SpanAnnotation] = []
    location_failures = dict.fromkeys(("unlocatable", "ambiguous", "boundary"), 0)
    outside_narrative = unknown = unknown_candidates = 0
    outside_candidates = outside_rejected = 0

    def known(concept: str | None, layer: Layer) -> bool:
        return layer == "individual" if concept is None else concept_exists(concept, layer)

    for proposed in parsed.tags:
        location = locator.locate(proposed)
        if isinstance(location, str):
            location_failures[location] += 1
            continue
        start, end = location
        if (
            narrative is not None
            and proposed.layer != "individual"
            and not any(lo <= start and end <= hi for lo, hi in narrative)
        ):
            outside_narrative += 1
            continue
        if not known(proposed.concept, proposed.layer):
            unknown += 1
            continue
        if candidate_iris is not None and proposed.concept is not None and proposed.concept not in candidate_iris:
            outside_candidates += 1
            continue
        rejected = []
        for candidate in proposed.rejected_candidates:
            if not known(candidate.concept, proposed.layer):
                unknown_candidates += 1
            elif candidate_iris is not None and candidate.concept is not None and candidate.concept not in candidate_iris:
                outside_rejected += 1
            else:
                rejected.append(
                    RejectedCandidate(
                        concept=candidate.concept,
                        reason=candidate.reason,
                        sources=(source,),
                    )
                )
        tags.append(
            SpanAnnotation(
                document_id=document.document_id,
                start=start,
                end=end,
                text=document.text[start:end],
                layer=proposed.layer,
                concept=proposed.concept,
                confidence=proposed.confidence,
                sources=(source,),
                rejected_candidates=tuple(rejected),
                lineage=(LineageStep(stage="panel_tag", source=source, reason=proposed.reason),),
            )
        )
    error = None
    if "error" in parsed.model_fields_set:
        error = "reported_error"
    elif parsed.tags and not tags:
        error = "no_usable_tags"
    return PanelReply(
        tags=tuple(tags),
        unknown_concepts=unknown + unknown_candidates,
        error=error,
        raw_reply=reply.events,
        placement_version=PLACEMENT_VERSION,
        reply_version=REPLY_VERSION,
        harness_version=HARNESS_VERSION,
        tags_returned=len(parsed.tags),
        dropped_unlocatable=location_failures["unlocatable"],
        dropped_ambiguous=location_failures["ambiguous"],
        dropped_boundary=location_failures["boundary"],
        dropped_unknown_concept=unknown,
        dropped_outside_narrative=outside_narrative,
        dropped_outside_candidates=outside_candidates,
        dropped_outside_rejected_candidates=outside_rejected,
    )


def _fingerprint(parts: list[object]) -> str:
    return hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()


def collect_panel(
    documents: Iterable[SpanDocument],
    runners: Mapping[str, Runner],
    *,
    template: str,
    cwd: Path,
    checkpoint_dir: Path,
    ontology_sha256: str,
    concept_exists: ConceptExists,
    model_identities: Mapping[str, str] | None = None,
    narrative_sources: NarrativeSources | None = None,
    inline_sources: Set[str] = frozenset(),
    candidate_lookup: Callable[[str], Sequence[InlineCandidate]] | None = None,
    legacy_candidate_lookups: Sequence[Callable[[str], Sequence[InlineCandidate]]] = (),
    relocate: bool = False,
    policy_sha256: str | None = None,
) -> Iterator[PanelDocument]:
    collection_kinds = runner_collection_kinds(runners)
    if "{tagging_policy}" in template:
        raise ValueError("Render the tagging policy before collecting the panel")
    if len(runners) != 2 or template.count("{document_json}") != 1:
        raise ValueError("require two runners and exactly one document placeholder")
    identities = (
        dict(model_identities) if model_identities is not None else dict.fromkeys(runners, "")
    )
    if identities.keys() != runners.keys():
        raise ValueError("runner identities must match runner names")
    if inline_sources - runners.keys() or (inline_sources and candidate_lookup is None):
        raise ValueError("inline lookup needs a candidate source and matching runner names")
    seen: set[str] = set()
    for document in documents:
        if document.document_id in seen:
            raise ValueError(f"duplicate document: {document.document_id}")
        seen.add(document.document_id)
        narrative = (narrative_sources or {}).get(document.document_id)
        document_json = document.model_dump_json()
        prompt = template.replace("{lookup_instructions}", _MCP_GUIDANCE).replace(
            "{document_json}", document_json
        )
        narrative_instructions = ""
        if narrative is not None:
            narrative = sorted(narrative)
            if any(not 0 <= start < end <= len(document.text) for start, end in narrative):
                raise ValueError(f"invalid narrative source offsets for {document.document_id}")
            narrative_instructions = (
                "\n\nFor class and property tags, the narrative scope overrides the full-text "
                "directions above. Each class or property span must be wholly inside one of these "
                f"half-open code-point ranges: {json.dumps(narrative)}. "
                "Tag individuals across the full text. Copy quotes and context from the full text."
            )
            prompt += narrative_instructions
        inline_prompt = ""
        inline_prefix = ""
        candidates: Sequence[InlineCandidate] = ()
        # Preserve existing MCP checkpoint fingerprints. Bind inline checkpoints to the
        # sources that used the table and the exact prompt they received.
        fingerprint_parts: list[object] = [CHECKPOINT_VERSION, prompt, ontology_sha256, identities]
        if policy_sha256 is not None:
            fingerprint_parts.append(policy_sha256)
        if inline_sources and candidate_lookup is not None:
            candidates = candidate_lookup(document.text)
            inline_template = (
                template.replace("{lookup_instructions}", _INLINE_GUIDANCE)
                if "{lookup_instructions}" in template
                else _INLINE_GUIDANCE + "\n\n" + template
            )
            inline_prefix = (
                inline_template.replace("{document_json}", document_json)
                + narrative_instructions
                + "\n\n"
            )
            inline_prompt = inline_prefix + _candidate_table(candidates)
            fingerprint_parts.append(sorted(inline_sources))
        fingerprint = _fingerprint(
            [*fingerprint_parts, inline_prompt] if inline_sources else fingerprint_parts
        )
        file_key = hashlib.sha256(document.document_id.encode()).hexdigest()
        path = checkpoint_dir / f"{file_key}.json"

        checkpoint_dir.mkdir(parents=True, exist_ok=True)
        # Serialize updates to a document so concurrent resumes cannot overwrite
        # a successful reply with an earlier read of the partial checkpoint.
        with path.with_suffix(".lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            if relocate and not path.exists():
                raise ValueError(f"no stored panel checkpoint for {document.document_id}")
            replies = {}
            saved_replies = {}
            if path.exists():
                saved = json.loads(path.read_bytes())
                saved_replies = saved["replies"]
                # Parsed tags are derived data, including when they no longer match the schema.
                checkpoint = PanelDocument.model_validate({
                    **saved,
                    "replies": {source: {**reply, "tags": []} for source, reply in saved_replies.items()},
                })
                if checkpoint.fingerprint != fingerprint and inline_sources:
                    # Retry and relocate with the exact table the checkpoint attests to.
                    for lookup in legacy_candidate_lookups:
                        original_candidates = lookup(document.text)
                        original_prompt = inline_prefix + _candidate_table(original_candidates)
                        original_fingerprint = _fingerprint([*fingerprint_parts, original_prompt])
                        if original_fingerprint == checkpoint.fingerprint:
                            candidates = original_candidates
                            inline_prompt = original_prompt
                            fingerprint = original_fingerprint
                            break
                if (
                    checkpoint.fingerprint != fingerprint
                    or checkpoint.document_id != document.document_id
                    or checkpoint.replies.keys() - runners.keys()
                ):
                    raise ValueError(f"checkpoint input changed for {document.document_id}")
                replies = checkpoint.replies
            candidate_iris = frozenset(row.card.iri for row in candidates)
            locator = _SpanLocator(document.text)
            for source, run in sorted(runners.items()):
                expected_kind = collection_kinds[source]
                previous = replies.get(source)
                parse = partial(
                    parse_panel_reply,
                    document=document,
                    source=source,
                    concept_exists=concept_exists,
                    narrative=narrative,
                    candidate_iris=candidate_iris if source in inline_sources else None,
                    _locator=locator,
                )
                result = None
                collection = None
                if (
                    previous is not None
                    and previous.raw_reply is not None
                    and (relocate or previous.verifies_collection(expected_kind))
                ):
                    placement_changed = previous.placement_version != PLACEMENT_VERSION
                    result = parse(RunnerReply(previous.raw_reply))
                    collection = previous.collection
                    # Retry failures already recorded by the old run. A newly
                    # rejected placement is reported as such on this pass.
                    if (
                        not relocate and not result.succeeded
                        and (not placement_changed or previous.error is not None)
                    ):
                        result = None
                if result is None:
                    try:
                        reply = None if relocate else run(
                            inline_prompt if source in inline_sources else prompt, cwd
                        )
                    except (ValueError, subprocess.SubprocessError, FileNotFoundError):
                        reply = None
                    collection = reply.collection if isinstance(reply, CollectedReply) else None
                    result = parse(reply) if reply is not None else PanelReply(
                        error="missing_reply" if relocate else "runner_failed",
                        placement_version=PLACEMENT_VERSION,
                        reply_version=REPLY_VERSION,
                        harness_version=HARNESS_VERSION,
                    )
                if result.raw_reply is not None:
                    result = result.model_copy(update={"collection": collection})
                    if not result.verifies_collection(expected_kind):
                        result = result.model_copy(update={"error": "unverified"})
                if result.error:
                    LOGGER.warning(
                        "panel reply rejected for %s (%s): %s",
                        document.document_id,
                        source,
                        result.error,
                    )
                if result.unknown_concepts:
                    LOGGER.warning(
                        "unknown concepts for %s (%s): %d",
                        document.document_id,
                        source,
                        result.unknown_concepts,
                    )
                if result.dropped_unlocatable or result.dropped_ambiguous or result.dropped_boundary:
                    LOGGER.warning(
                        "panel tags dropped for %s (%s): %d unlocatable, %d ambiguous, %d boundary",
                        document.document_id,
                        source,
                        result.dropped_unlocatable,
                        result.dropped_ambiguous,
                        result.dropped_boundary,
                    )
                replies[source] = result
                serialized = result.model_dump(mode="json")
                if serialized != saved_replies.get(source):
                    saved_replies[source] = serialized
                    _atomic_write(path, {
                        "fingerprint": fingerprint,
                        "document_id": document.document_id,
                        "replies": saved_replies,
                    })
            # Keep the document lock through consumer publication so a partial revision
            # cannot overwrite a completed job from a concurrent resume.
            yield PanelDocument(
                fingerprint=fingerprint, document_id=document.document_id, replies=replies
            )


# Auth stays in the CLI process. The lookup launcher starts with an empty environment.
_CLI_AUTH = {
    "codex": {"CODEX_HOME", "CODEX_API_KEY", "OPENAI_API_KEY"},
    "claude": {
        "CLAUDE_CONFIG_DIR",
        "CLAUDE_CODE_OAUTH_TOKEN",
        "ANTHROPIC_API_KEY",
        "ANTHROPIC_AUTH_TOKEN",
    },
}


def _run_cli(argv: list[str], prompt: str, cwd: Path, timeout: float) -> str:
    allowed = {"PATH", "HOME", "LANG"} | _CLI_AUTH[argv[0]]
    env = {
        key: value for key, value in os.environ.items() if key in allowed or key.startswith("LC_")
    }
    result = subprocess.run(
        argv,
        cwd=cwd,
        env=env,
        input=prompt,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=True,
    )
    return result.stdout


def _lookup_args(cwd: Path) -> list[str]:
    return ["-i", str(cwd / "folio-lookup"), "--mcp"]


def _decode_envelope(raw: str) -> object:
    try:
        return json.loads(raw)
    except RecursionError as exc:
        raise ValueError("panel provider envelope exceeds decoder nesting limit") from exc


@dataclass(frozen=True)
class LookupCodexRunner:
    collection_kind: ClassVar[CollectionKind] = "event_stream"
    model: str
    timeout: float = 900
    lookup_mode: LookupMode = "mcp"

    def __call__(self, prompt: str, cwd: Path) -> CollectedReply:
        argv = [
            "codex",
            "-a",
            "never",
            "exec",
            "-C",
            str(cwd),
            "--skip-git-repo-check",
            "--ephemeral",
            "--sandbox",
            "read-only",
            "--json",
            "--ignore-user-config",
            "--ignore-rules",
            "--strict-config",
            "--disable",
            "shell_tool",
            "--disable",
            "apps",
            "--disable",
            "plugins",
            "--disable",
            "remote_plugin",
            "--disable",
            "multi_agent",
            "--disable",
            "multi_agent_v2",
            "-c",
            'web_search="disabled"',
            "-c",
            'shell_environment_policy.inherit="none"',
        ]
        if self.lookup_mode == "mcp":
            argv.extend(
                [
                    "-c",
                    f"mcp_servers.folio.command={json.dumps(ENV)}",
                    "-c",
                    f"mcp_servers.folio.args={json.dumps(_lookup_args(cwd), ensure_ascii=False)}",
                    "-c",
                    'mcp_servers.folio.enabled_tools=["lookup"]',
                    "-c",
                    'mcp_servers.folio.tools.lookup.approval_mode="approve"',
                    "-c",
                    'mcp_servers.folio.default_tools_approval_mode="approve"',
                    "-c",
                    "mcp_servers.folio.required=true",
                ]
            )
        argv.extend(["--model", self.model, "-"])
        answer = None
        completed_answer = None
        active_turn = False
        turn_number = 0
        last_type = None
        for line in _run_cli(argv, prompt, cwd, self.timeout).splitlines():
            if not line.strip():
                continue
            event = _decode_envelope(line)
            if not isinstance(event, dict) or not isinstance(event.get("type"), str):
                raise ValueError("invalid Codex panel event")
            last_type = event["type"]
            if last_type == "turn.started":
                if active_turn:
                    raise ValueError("Codex panel started an overlapping turn")
                active_turn = True
                turn_number += 1
                answer = None
            elif last_type == "turn.failed":
                active_turn = False
                answer = None
            elif last_type == "turn.completed":
                if not active_turn:
                    raise ValueError("Codex panel completion outside an active turn")
                if answer is None:
                    raise ValueError("Codex panel turn returned no answer")
                completed_answer, answer = answer, None
                active_turn = False
            elif last_type == "item.completed":
                item = event.get("item")
                if not isinstance(item, dict) or not isinstance(item.get("type"), str):
                    raise ValueError("invalid Codex panel item")
                if item["type"] == "agent_message":
                    if not active_turn:
                        raise ValueError("Codex panel message outside an active turn")
                    answer = item.get("text")
                    if not isinstance(answer, str):
                        raise ValueError("invalid Codex panel message")
        if last_type != "turn.completed" or completed_answer is None:
            raise ValueError("Codex panel turn did not complete")
        # The CLI stream identifies turns by order, with no ID on its turn events.
        completion = CompletedTurn(turn_number=turn_number, answer_sha256=_answer_digest(completed_answer))
        return CollectedReply(
            completed_answer, CollectionEvidence(harness_version=HARNESS_VERSION, completion=completion)
        )


@dataclass(frozen=True)
class LookupClaudeRunner:
    collection_kind: ClassVar[CollectionKind] = "single_object"
    model: str
    timeout: float = 900
    lookup_mode: LookupMode = "mcp"

    def __call__(self, prompt: str, cwd: Path) -> CollectedReply:
        use_mcp = self.lookup_mode == "mcp"
        servers = {"folio": {"command": ENV, "args": _lookup_args(cwd)}} if use_mcp else {}
        argv = [
            "claude",
            "-p",
            "--output-format",
            "json",
            "--model",
            self.model,
            "--no-session-persistence",
            "--disable-slash-commands",
            "--no-chrome",
            "--setting-sources",
            "",
            "--restricted",
            "--strict-mcp-config",
            "--mcp-config",
            json.dumps({"mcpServers": servers}),
            "--tools",
            "",
        ]
        if use_mcp:
            argv.extend(["--allowedTools", "mcp__folio__lookup"])
        argv.extend(["--permission-mode", "dontAsk"])
        result = _decode_envelope(_run_cli(argv, prompt, cwd, self.timeout))
        if (
            not isinstance(result, dict)
            or result.get("type") != "result"
            or result.get("subtype") != "success"
            or result.get("is_error") is not False
            or not isinstance(result.get("result"), str)
        ):
            raise ValueError("Claude panel turn did not complete")
        return CollectedReply(
            result["result"],
            CollectionEvidence(
                harness_version=HARNESS_VERSION,
                completion=NonErrorResult(is_error=False, answer_sha256=_answer_digest(result["result"])),
            ),
        )


@contextmanager
def lookup_workspace(ontology: Path, directory: Path) -> Iterator[Path]:
    """Stage the lookup separately from checkpoints and review output."""
    with tempfile.TemporaryDirectory(prefix="panel-lookup-") as temp:
        cwd = Path(temp).resolve()
        if directory.resolve() in cwd.parents:
            raise ValueError("set TMPDIR outside the panel output directory")
        snapshot = cwd / "FOLIO.owl"
        snapshot.write_bytes(ontology.read_bytes())
        snapshot.chmod(0o444)
        launcher = cwd / "folio-lookup"
        program = Path(__file__).resolve().parents[1] / "run_folio_lookup.py"
        argv = shlex.join([ENV, "-i", sys.executable, str(program)])
        launcher.write_text(
            f'#!/bin/sh\ncd {shlex.quote(str(cwd))} || exit 1\nexec {argv} "$@"\n',
            encoding="utf-8",
        )
        launcher.chmod(0o555)
        cwd.chmod(0o555)
        try:
            yield cwd
        finally:
            cwd.chmod(0o700)
