"""Load exact local OWL bytes with the locked folio-python parser."""

from __future__ import annotations

import hashlib
import sys
from pathlib import Path
from threading import Lock
from unittest.mock import patch

# The optional LLM client's import can open a home-directory log. FOLIO
# supports importing without that client, including its lexical indexes.
if "alea_llm_client" not in sys.modules:
    sys.modules["alea_llm_client"] = None  # type: ignore[assignment]
    try:
        from folio import FOLIO
        from folio.models import OWLClass, OWLObjectProperty
    finally:
        del sys.modules["alea_llm_client"]
else:
    from folio import FOLIO
    from folio.models import OWLClass, OWLObjectProperty

_LOAD_LOCK = Lock()


def load_snapshot(path: Path) -> tuple[FOLIO, str]:
    raw = path.read_bytes()
    owl = raw.decode("utf-8")
    # The locked constructor has no local source mode and otherwise initializes
    # a default LLM. Keep its parser and indexes while replacing both inputs.
    with (
        _LOAD_LOCK,
        patch.object(FOLIO, "load_owl", return_value=owl),
        patch("folio.graph.alea_llm_client", None),
    ):
        graph = FOLIO(use_cache=False)
    return graph, hashlib.sha256(raw).hexdigest()


def ontology_entry(graph: FOLIO, iri: str) -> OWLClass | OWLObjectProperty | None:
    entry = graph[iri] or graph.get_property(iri)
    return entry if entry is not None and entry.iri == iri else None


def immediate_neighbors(graph: FOLIO, iri: str) -> set[str]:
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
