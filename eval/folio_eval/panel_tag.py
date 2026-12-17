"""Blind panel collection with validated per-document checkpoints."""

from __future__ import annotations

import fcntl
import hashlib
import json
import logging
import os
import shlex
import subprocess
import sys
import tempfile
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any

from pydantic import Field, ValidationError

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

LOGGER = logging.getLogger(__name__)
CHECKPOINT_VERSION = 1
ENV = "/usr/bin/env"
ConceptExists = Callable[[str, Layer], bool]
NarrativeSources = Mapping[str, Sequence[tuple[int, int]]]


class _Rejected(SpanRecord):
    concept: Nonempty
    reason: Nonempty


class _ProposedTag(SpanRecord):
    start: Annotated[int, Field(ge=0, strict=True)]
    end: Annotated[int, Field(gt=0, strict=True)]
    text: str
    layer: Layer
    concept: Nonempty
    confidence: Annotated[float, Field(ge=0, le=1, strict=True)]
    reason: Nonempty
    rejected_candidates: tuple[_Rejected, ...]


class _Proposal(SpanRecord):
    tags: tuple[_ProposedTag, ...]


class PanelReply(SpanRecord):
    tags: tuple[SpanAnnotation, ...] = ()
    unknown_concepts: int = 0
    error: str | None = None

    @property
    def succeeded(self) -> bool:
        return self.error is None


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
) -> PanelReply:
    try:
        parsed = _Proposal.model_validate_json(reply.events)
    except ValidationError:
        return PanelReply(error="invalid_response")
    tags: list[SpanAnnotation] = []
    unknown = 0
    for proposed in parsed.tags:
        if (
            proposed.start >= proposed.end
            or proposed.end > len(document.text)
            or document.text[proposed.start : proposed.end] != proposed.text
        ):
            return PanelReply(error="span_text_mismatch")
        if (
            narrative is not None
            and proposed.layer != "individual"
            and not any(start <= proposed.start and proposed.end <= end for start, end in narrative)
        ):
            continue
        if not concept_exists(proposed.concept, proposed.layer):
            unknown += 1
            continue
        rejected = []
        for candidate in proposed.rejected_candidates:
            if concept_exists(candidate.concept, proposed.layer):
                rejected.append(
                    RejectedCandidate(
                        concept=candidate.concept,
                        reason=candidate.reason,
                        sources=(source,),
                    )
                )
            else:
                unknown += 1
        tags.append(
            SpanAnnotation(
                document_id=document.document_id,
                start=proposed.start,
                end=proposed.end,
                layer=proposed.layer,
                concept=proposed.concept,
                confidence=proposed.confidence,
                sources=(source,),
                rejected_candidates=tuple(rejected),
                lineage=(LineageStep(stage="panel_tag", source=source, reason=proposed.reason),),
            )
        )
    return PanelReply(tags=tuple(tags), unknown_concepts=unknown)


def _read_checkpoint(
    path: Path, fingerprint: str, document_id: str, runners: Mapping[str, Runner]
) -> PanelDocument:
    checkpoint = PanelDocument.model_validate_json(path.read_bytes())
    if (
        checkpoint.fingerprint != fingerprint
        or checkpoint.document_id != document_id
        or checkpoint.replies.keys() - runners.keys()
    ):
        raise ValueError(f"checkpoint input changed for {document_id}")
    return checkpoint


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
) -> Iterator[PanelDocument]:
    if len(runners) != 2 or template.count("{document_json}") != 1:
        raise ValueError("require two runners and exactly one document placeholder")
    identities = (
        dict(model_identities) if model_identities is not None else dict.fromkeys(runners, "")
    )
    if identities.keys() != runners.keys():
        raise ValueError("runner identities must match runner names")
    seen: set[str] = set()
    for document in documents:
        if document.document_id in seen:
            raise ValueError(f"duplicate document: {document.document_id}")
        seen.add(document.document_id)
        narrative = (narrative_sources or {}).get(document.document_id)
        prompt = template.replace("{document_json}", document.model_dump_json())
        if narrative is not None:
            narrative = sorted(narrative)
            if any(not 0 <= start < end <= len(document.text) for start, end in narrative):
                raise ValueError(f"invalid narrative source offsets for {document.document_id}")
            prompt += (
                "\n\nFor class and property tags, the narrative scope overrides the full-text "
                "directions above. Each class or property span must be wholly inside one of these "
                f"half-open code-point ranges: {json.dumps(narrative)}. "
                "Tag individuals across the full text. Keep all offsets relative to the full text."
            )
        fingerprint = hashlib.sha256(
            json.dumps(
                [CHECKPOINT_VERSION, prompt, ontology_sha256, identities],
                sort_keys=True,
            ).encode()
        ).hexdigest()
        file_key = hashlib.sha256(document.document_id.encode()).hexdigest()
        path = checkpoint_dir / f"{file_key}.json"

        checkpoint_dir.mkdir(parents=True, exist_ok=True)
        # Serialize updates to a document so concurrent resumes cannot overwrite
        # a successful reply with an earlier read of the partial checkpoint.
        with path.with_suffix(".lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            replies = (
                _read_checkpoint(path, fingerprint, document.document_id, runners).replies
                if path.exists()
                else {}
            )
            for source, run in sorted(runners.items()):
                previous = replies.get(source)
                if previous is not None and previous.succeeded:
                    continue
                try:
                    reply = run(prompt, cwd)
                except (ValueError, subprocess.SubprocessError, FileNotFoundError):
                    result = PanelReply(error="runner_failed")
                else:
                    result = parse_panel_reply(
                        reply, document, source, concept_exists, narrative=narrative
                    )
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
                replies[source] = result
                row = PanelDocument(
                    fingerprint=fingerprint, document_id=document.document_id, replies=replies
                )
                _atomic_write(path, row.model_dump(mode="json"))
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


@dataclass(frozen=True)
class LookupCodexRunner:
    model: str
    timeout: float = 900

    def __call__(self, prompt: str, cwd: Path) -> RunnerReply:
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
            "-c",
            f"mcp_servers.folio.command={json.dumps(ENV)}",
            "-c",
            f"mcp_servers.folio.args={json.dumps(_lookup_args(cwd), ensure_ascii=False)}",
            "-c",
            'mcp_servers.folio.enabled_tools=["lookup"]',
            "-c",
            "mcp_servers.folio.required=true",
            "--model",
            self.model,
            "-",
        ]
        events: list[dict[str, Any]] = [
            json.loads(line)
            for line in _run_cli(
                argv,
                prompt,
                cwd,
                self.timeout,
            ).splitlines()
            if line.strip()
        ]
        if not events or events[-1].get("type") != "turn.completed":
            raise ValueError("Codex panel turn did not complete")
        answers = [
            event["item"]["text"]
            for event in events
            if event.get("type") == "item.completed"
            and event["item"].get("type") == "agent_message"
        ]
        if not answers:
            raise ValueError("Codex panel turn returned no answer")
        return RunnerReply(answers[-1])


@dataclass(frozen=True)
class LookupClaudeRunner:
    model: str
    timeout: float = 900

    def __call__(self, prompt: str, cwd: Path) -> RunnerReply:
        mcp = {"mcpServers": {"folio": {"command": ENV, "args": _lookup_args(cwd)}}}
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
            json.dumps(mcp),
            "--tools",
            "",
            "--allowedTools",
            "mcp__folio__lookup",
            "--permission-mode",
            "dontAsk",
        ]
        result = json.loads(_run_cli(argv, prompt, cwd, self.timeout))
        if result.get("is_error") or not isinstance(result.get("result"), str):
            raise ValueError("Claude panel turn did not complete")
        return RunnerReply(result["result"])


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
