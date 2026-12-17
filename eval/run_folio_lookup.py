"""Read-only FOLIO label search, concept cards, parents, and children."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import TYPE_CHECKING

from folio_eval.concept_card import concept_card
from folio_eval.span_ontology import load_snapshot, ontology_entry

if TYPE_CHECKING:
    from folio import FOLIO


def lookup(graph: FOLIO, operation: str, value: str, limit: int = 10) -> list[dict[str, str]]:
    if operation == "search":
        folded = value.casefold()
        properties = sorted(
            (
                p
                for p in graph.get_all_properties()
                if any(
                    folded in text.casefold()
                    for text in (
                        p.label or "",
                        p.preferred_label or "",
                        *p.alternative_labels,
                    )
                    if text
                )
            ),
            key=lambda p: (folded != (p.preferred_label or p.label or "").casefold(), p.iri),
        )
        classes = graph.search_by_label(value, limit=limit)
        iris = [p.iri for p in properties[:limit]] + [
            cls.iri for cls, score in classes if score > 0
        ]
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
        for iri in iris
    ]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ontology", type=Path, required=True)
    parser.add_argument("operation", choices=("search", "card", "parents", "children"))
    parser.add_argument("value")
    parser.add_argument("--limit", type=int, choices=range(1, 21), default=10, metavar="1-20")
    args = parser.parse_args()
    graph, digest = load_snapshot(args.ontology)
    try:
        rows = lookup(graph, args.operation, args.value, args.limit)
    except KeyError:
        parser.error("concept is absent from this snapshot")
    print(json.dumps({"ontology_sha256": digest, "concepts": rows}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
