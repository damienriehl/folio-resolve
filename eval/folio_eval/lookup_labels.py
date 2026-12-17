"""Exact label search shared by the staged lookup and inline panel."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from folio import FOLIO


class ExactLabelLookup:
    def __init__(self, graph: FOLIO) -> None:
        self.graph = graph
        self._labels: dict[str, dict[str, set[str]]] = {}
        for entry in (*graph.classes, *graph.get_all_properties()):
            for label in (entry.label, entry.preferred_label, *entry.alternative_labels):
                if not label:
                    continue
                normalized = " ".join(label.split())
                if normalized:
                    entries = self._labels.setdefault(normalized.casefold(), {})
                    entries.setdefault(entry.iri, set()).add(normalized)
        self.max_label_length = max(map(len, self._labels), default=0)

    def matches(self, query: str) -> list[tuple[str, bool]]:
        """Return matching IRIs and whether the match also preserves case."""
        normalized = " ".join(query.split())
        matches = self._labels.get(normalized.casefold(), {})
        return sorted(
            ((iri, normalized in labels) for iri, labels in matches.items()),
            key=lambda match: (not match[1], match[0]),
        )
