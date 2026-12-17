"""Load exact local OWL bytes with the locked folio-python parser."""

from __future__ import annotations

import hashlib
import sys
from functools import cache
from pathlib import Path
from threading import Lock
from typing import TYPE_CHECKING
from unittest.mock import patch

if TYPE_CHECKING:
    from folio import FOLIO
    from folio.models import OWLClass, OWLObjectProperty

_LOAD_LOCK = Lock()


class _SnapshotLabels:
    language_tagged_labels: dict[str, set[tuple[str, str]]]


@cache
def _snapshot_types() -> tuple[type[FOLIO], type[FOLIO]]:
    # The optional LLM client's import can open a home-directory log. FOLIO
    # supports importing without that client, including its lexical indexes.
    if "alea_llm_client" not in sys.modules:
        sys.modules["alea_llm_client"] = None  # type: ignore[assignment]
        try:
            from folio import FOLIO
        finally:
            del sys.modules["alea_llm_client"]
    else:
        from folio import FOLIO

    class Snapshot(FOLIO, _SnapshotLabels):  # type: ignore[misc]  # folio-python ships without stubs
        """Keep the language-tagged alternate labels that folio-python flattens."""

        def parse_owl(self, buffer: str) -> None:
            super().parse_owl(buffer)
            iri_attr = self.get_ns_tag("rdf", "about")
            language_attr = self.get_ns_tag("xml", "lang")
            alt_label = self.get_ns_tag("skos", "altLabel")
            self.language_tagged_labels = {}
            for node in self.tree.iterchildren():
                iri = node.get(iri_attr)
                if not iri:
                    continue
                for label in node.iterchildren(tag=alt_label):
                    language = label.get(language_attr)
                    if language and label.text:
                        self.language_tagged_labels.setdefault(iri, set()).add((language, label.text))

    return FOLIO, Snapshot


def tagged_alt_labels(graph: FOLIO, iri: str) -> set[tuple[str, str]]:
    if isinstance(graph, _SnapshotLabels):
        return graph.language_tagged_labels.get(iri, set())
    node = graph[iri]
    return set(node.translations.items()) if node is not None else set()


def load_snapshot(path: Path) -> tuple[FOLIO, str]:
    raw = path.read_bytes()
    owl = raw.decode("utf-8")
    # The constructor calls FOLIO.load_owl directly and otherwise initializes
    # a default LLM. Keep its parser and indexes while replacing both inputs.
    with _LOAD_LOCK:
        folio_type, snapshot_type = _snapshot_types()
        with (
            patch.object(folio_type, "load_owl", return_value=owl),
            patch("folio.graph.alea_llm_client", None),
        ):
            graph = snapshot_type(use_cache=False)
    return graph, hashlib.sha256(raw).hexdigest()


def ontology_entry(graph: FOLIO, iri: str) -> OWLClass | OWLObjectProperty | None:
    entry = graph[iri] or graph.get_property(iri)
    return entry if entry is not None and entry.iri == iri else None


def immediate_neighbors(graph: FOLIO, iri: str) -> set[str]:
    from folio.models import OWLClass, OWLObjectProperty

    entry = ontology_entry(graph, iri)
    if isinstance(entry, OWLClass):
        return {
            node.iri
            for node in (
                *graph.get_parents(iri, max_depth=1),
                *graph.get_children(iri, max_depth=1),
            )
            if node.iri != iri
        }
    if isinstance(entry, OWLObjectProperty):
        return set(entry.sub_property_of) | {
            prop.iri for prop in graph.get_all_properties() if iri in prop.sub_property_of
        }
    return set()


def has_definition(graph: FOLIO, iri: str) -> bool:
    entry = ontology_entry(graph, iri)
    return entry is not None and bool((entry.definition or "").strip())
