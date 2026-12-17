"""Read-only FOLIO label search, concept cards, parents, and children."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Literal

from folio_eval.concept_card import concept_card
from folio_eval.lookup_labels import ExactLabelLookup
from folio_eval.span_ontology import load_snapshot, ontology_entry
from pydantic import BaseModel, ConfigDict, Field

if TYPE_CHECKING:
    from folio import FOLIO


Operation = Literal["search", "card", "parents", "children"]


class LookupRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    operation: Operation
    query: Annotated[str, Field(min_length=1)]
    limit: Annotated[int, Field(ge=1, le=20)] = 10


_MCP_VERSIONS = ("2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25")


def lookup(
    graph: FOLIO,
    operation: Operation,
    value: str,
    limit: int = 10,
    *,
    exact_labels: ExactLabelLookup | None = None,
) -> list[dict[str, str]]:
    if operation == "search":
        exact = exact_labels if exact_labels is not None else ExactLabelLookup(graph)
        iris = [iri for iri, _ in exact.matches(value)]
        if len(iris) < limit:
            folded = value.casefold()
            properties = sorted(
                p.iri
                for p in graph.get_all_properties()
                if any(
                    text and folded in text.casefold()
                    for text in (p.label, p.preferred_label, *p.alternative_labels)
                )
            )
            classes = graph.search_by_label(value, limit=limit)
            class_iris = [cls.iri for cls, score in classes if score > 0]
            iris = list(dict.fromkeys([*iris, *properties, *class_iris]))
    else:
        entry = ontology_entry(graph, value)
        if entry is None:
            raise KeyError(value)
        if operation == "card":
            iris = [entry.iri]
        elif graph[entry.iri]:
            if operation == "parents":
                nodes = graph.get_parents(entry.iri, max_depth=1)
            else:
                nodes = graph.get_children(entry.iri, max_depth=1)
            iris = sorted({node.iri for node in nodes if node.iri != entry.iri})
        elif operation == "parents":
            prop = graph.get_property(entry.iri)
            iris = sorted(p for p in prop.sub_property_of if graph.get_property(p)) if prop else []
        else:
            iris = sorted(
                p.iri for p in graph.get_all_properties() if entry.iri in p.sub_property_of
            )
    return [
        {
            "iri": iri,
            "layer": "class" if graph[iri] else "property",
            "card": concept_card(graph, iri).render(),
        }
        for iri in iris[:limit]
    ]


def _tool_result(
    name: object,
    arguments: object,
    snapshot: Callable[[], tuple[FOLIO, str]],
    exact_labels: Callable[[], ExactLabelLookup],
) -> dict[str, object]:
    try:
        if name != "lookup":
            raise ValueError
        query = LookupRequest.model_validate(arguments)
    except ValueError:
        return _tool_error("Invalid FOLIO lookup request.")
    graph, digest = snapshot()
    try:
        rows = lookup(
            graph,
            query.operation,
            query.query,
            query.limit,
            exact_labels=exact_labels() if query.operation == "search" else None,
        )
    except KeyError:
        return _tool_error("Concept is absent from this snapshot.")
    payload = json.dumps({"ontology_sha256": digest, "concepts": rows}, ensure_ascii=False)
    return {"content": [{"type": "text", "text": payload}]}


def _tool_error(message: str) -> dict[str, object]:
    return {"isError": True, "content": [{"type": "text", "text": message}]}


def _serve_mcp(snapshot_path: Path) -> None:
    """Serve the one lookup tool over newline-delimited MCP stdio."""
    snapshot = cache(lambda: load_snapshot(snapshot_path))
    exact_labels = cache(lambda: ExactLabelLookup(snapshot()[0]))
    for line in sys.stdin:
        try:
            request = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(request, dict) or "id" not in request:
            continue  # MCP notifications do not get replies.
        response: dict[str, object] = {"jsonrpc": "2.0", "id": request["id"]}
        method = request.get("method")
        params = request.get("params")
        if not isinstance(params, dict):
            params = {}
        if method == "initialize":
            version = params.get("protocolVersion")
            response["result"] = {
                "protocolVersion": version if version in _MCP_VERSIONS else _MCP_VERSIONS[0],
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "folio", "version": "1"},
            }
        elif method == "ping":
            response["result"] = {}
        elif method == "tools/list":
            response["result"] = {
                "tools": [
                    {
                        "name": "lookup",
                        "description": "Search FOLIO labels or retrieve concept cards, parents, and children from the pinned snapshot.",
                        "inputSchema": LookupRequest.model_json_schema(),
                    }
                ]
            }
        elif method == "tools/call":
            response["result"] = _tool_result(
                params.get("name"), params.get("arguments"), snapshot, exact_labels
            )
        else:
            response["error"] = {"code": -32601, "message": "Method not found"}
        print(json.dumps(response, ensure_ascii=False), flush=True)


def main() -> None:
    snapshot = Path("FOLIO.owl")
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    if sys.argv[1:] == ["--mcp"]:
        _serve_mcp(snapshot)
        return
    parser.add_argument("operation", choices=("search", "card", "parents", "children"))
    parser.add_argument("query")
    parser.add_argument("--limit", type=int, choices=range(1, 21), default=10, metavar="1-20")
    args = parser.parse_args()
    graph, digest = load_snapshot(snapshot)
    try:
        rows = lookup(graph, args.operation, args.query, args.limit)
    except KeyError:
        parser.error("concept is absent from this snapshot")
    print(json.dumps({"ontology_sha256": digest, "concepts": rows}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
