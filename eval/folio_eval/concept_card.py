"""FOLIO concept cards and deterministic snapshot attribute coverage."""

from __future__ import annotations

from collections import Counter, defaultdict, deque
from collections.abc import Callable
from dataclasses import dataclass
from functools import cache
from typing import TYPE_CHECKING, cast

from .span_ontology import ontology_entry, tagged_alt_labels

if TYPE_CHECKING:
    from folio import FOLIO
    from folio.models import OWLClass, OWLObjectProperty

OWL_THING = "http://www.w3.org/2002/07/owl#Thing"
MAX_PARENT_DEPTH = 16
ATTRIBUTES = (
    "classes",
    "preferred_label",
    "definition",
    "synonyms",
    "hidden_label",
    "examples",
    "translations",
    "cross_references",
    "parent_path",
)


@dataclass(frozen=True)
class ConceptCard:
    iri: str
    preferred_label: str
    definition: str | None
    synonyms: tuple[str, ...]
    hidden_label: str | None
    examples: tuple[str, ...]
    translations: tuple[tuple[str, str], ...]
    cross_references: tuple[str, ...]
    parent_path: tuple[str, ...]
    domain_iris: tuple[str, ...] = ()
    range_iris: tuple[str, ...] = ()
    inverse_of_iri: str | None = None
    inverse_of_label: str | None = None

    @property
    def has_definition(self) -> bool:
        return self.definition is not None

    def render(self, max_chars: int = 2400) -> str:
        """Drop optional fields to fit, preserving the label, definition and path."""
        rows = {
            "Preferred label": self.preferred_label,
            "Definition": self.definition or "",
            "Synonyms": "; ".join(self.synonyms),
            "Hidden label": self.hidden_label or "",
            "Examples": "; ".join(self.examples),
            "Translations": "; ".join(
                f"{language}={label}" for language, label in self.translations
            ),
            "Cross-references": "; ".join(self.cross_references),
            "Parent path": " > ".join(self.parent_path),
        }

        def render_rows() -> str:
            return "\n".join(f"{key}: {value}" for key, value in rows.items() if value)

        rendered = render_rows()
        for optional in (
            "Translations",
            "Examples",
            "Cross-references",
            "Hidden label",
            "Synonyms",
        ):
            if len(rendered) <= max_chars:
                break
            rows.pop(optional)
            rendered = render_rows()
        # Required fields set a floor if they alone exceed the supplied cap.
        return rendered


def _clean(value: str | None) -> str:
    return (value or "").strip()


def _ordered_text(values: list[str]) -> tuple[str, ...]:
    return tuple(sorted({_clean(value) for value in values} - {""}))


def _parents(graph: FOLIO, iri: str) -> tuple[str, ...]:
    # folio-python's parent traversal includes the starting class.
    return tuple(
        sorted(
            {
                node.iri
                for node in graph.get_parents(iri, max_depth=1)
                if node.iri not in {iri, OWL_THING}
            }
        )
    )


def _parent_path(iri: str, parents: Callable[[str], tuple[str, ...]]) -> tuple[str, ...]:
    """Return the shortest root-to-parent path, with equal lengths tied by IRI."""
    queue: deque[tuple[str, ...]] = deque([(iri,)])
    seen = {iri}
    deepest: tuple[str, ...] = (iri,)
    while queue:
        path = queue.popleft()
        ancestors = parents(path[-1])
        if not ancestors:
            return path[:0:-1]
        if len(path) > len(deepest):
            deepest = path
        if len(path) > MAX_PARENT_DEPTH:
            continue
        for parent in ancestors:
            if parent not in seen:
                seen.add(parent)
                queue.append((*path, parent))
    return deepest[:0:-1]


def _entry_label(graph: FOLIO, iri: str) -> str:
    node = ontology_entry(graph, iri)
    return (_clean(node.preferred_label) or _clean(node.label) or iri) if node else iri


def _property_parents(graph: FOLIO, iri: str) -> tuple[str, ...]:
    prop = graph.get_property(iri)
    if prop is None:
        return ()
    return tuple(sorted(parent for parent in prop.sub_property_of if graph.get_property(parent)))


def sibling_iris(graph: FOLIO, iri: str) -> tuple[str, ...]:
    return tuple(
        sorted(
            {
                child.iri
                for parent in _parents(graph, iri)
                for child in graph.get_children(parent, max_depth=1)
                if child.iri != iri
            }
        )
    )


def concept_card(graph: FOLIO, iri: str, *, include_property_path: bool = False) -> ConceptCard:
    entry = ontology_entry(graph, iri)
    if entry is None:
        raise KeyError(iri)
    cls = graph[iri]
    path = _parent_path(iri, lambda key: _parents(graph, key)) if cls else ()
    if cls is None and include_property_path:
        path = _parent_path(iri, lambda key: _property_parents(graph, key))
    return _card(entry, cls, path, graph)


def _card(
    entry: OWLClass | OWLObjectProperty, cls: OWLClass | None, path: tuple[str, ...], graph: FOLIO
) -> ConceptCard:
    translations = tuple(
        sorted(
            (lang, label.strip())
            for lang, label in tagged_alt_labels(graph, entry.iri)
            if lang.lower().split("-", 1)[0] != "en" and label.strip()
        )
    )
    other_labels = {label for _, label in translations} | {_clean(cls.hidden_label) if cls else ""}
    prop = cast("OWLObjectProperty", entry) if cls is None else None
    inverse = prop.inverse_of if prop is not None else None
    return ConceptCard(
        iri=entry.iri,
        preferred_label=_clean(entry.preferred_label) or _clean(entry.label) or entry.iri,
        definition=_clean(entry.definition) or None,
        synonyms=_ordered_text(
            [value for value in entry.alternative_labels if _clean(value) not in other_labels]
        ),
        hidden_label=(_clean(cls.hidden_label) or None) if cls else None,
        examples=_ordered_text(entry.examples),
        translations=translations,
        cross_references=_ordered_text([*cls.see_also, cls.is_defined_by or ""]) if cls else (),
        parent_path=tuple(_entry_label(graph, parent) for parent in path),
        domain_iris=tuple(sorted(set(prop.domain))) if prop is not None else (),
        range_iris=tuple(sorted(set(prop.range))) if prop is not None else (),
        inverse_of_iri=inverse,
        inverse_of_label=_entry_label(graph, inverse) if inverse is not None else None,
    )


def coverage_counts(graph: FOLIO) -> tuple[dict[str, int], dict[str, dict[str, int]]]:
    """Assign each class to one branch so the branch rows sum to the snapshot."""
    parents = cache(lambda iri: _parents(graph, iri))
    counts: dict[str, Counter[str]] = defaultdict(Counter)
    for node in graph.classes:
        if node.iri == OWL_THING:
            continue
        path = _parent_path(node.iri, parents)
        branch = path[0] if path else node.iri
        card = _card(node, node, path, graph)
        row = counts[branch]
        row["classes"] += 1
        for key in ATTRIBUTES[1:]:
            row[key] += bool(getattr(card, key))
    labels = {iri: _entry_label(graph, iri) for iri in counts}
    label_counts = Counter(labels.values())
    branches = {
        label if label_counts[label] == 1 else f"{label} ({iri})": {
            key: counts[iri][key] for key in ATTRIBUTES
        }
        for iri, label in sorted(labels.items(), key=lambda item: (item[1].casefold(), item[0]))
    }
    total = {key: sum(row[key] for row in branches.values()) for key in ATTRIBUTES}
    return total, branches


def coverage_markdown(graph: FOLIO, digest: str) -> str:
    total, branches = coverage_counts(graph)
    lines = [
        "# FOLIO attribute coverage",
        "",
        f"Ontology SHA-256 {digest}. Parsed with folio-python 0.3.6.",
        "",
        "Counts cover FOLIO classes, excluding OWL Thing. A regular label supplies the preferred-label field when needed.",
        "Translations count non-English labels. Cross-references include See Also and Is Defined By.",
        "Synonyms exclude translated and hidden labels, which have their own columns.",
        "A class with multiple parents is assigned to the branch of its shortest path to a root.",
        "Equal-length paths are resolved by IRI order.",
        "",
        "| Branch | Classes | Preferred label | Definition | Synonyms | Hidden label | Examples | Translations | Cross-references | Parent path |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for name, row in [("**Total**", total), *branches.items()]:
        label = name.replace("|", r"\|").replace("\n", " ")
        values = " | ".join(f"{row[key]:,}" for key in ATTRIBUTES)
        lines.append(f"| {label} | {values} |")
    return "\n".join(lines) + "\n"
