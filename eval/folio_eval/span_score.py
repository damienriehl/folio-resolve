"""Strict and lenient micro scores over distinct span-layer-concept keys."""

from __future__ import annotations

from collections import Counter, defaultdict, deque
from collections.abc import Callable, Iterable, Mapping, Set
from dataclasses import asdict, dataclass
from functools import cache
from typing import Literal

from .span_schema import LAYERS, Layer, SpanAnnotation, SpanDocument, SpanKey

GoldMode = Literal["manual", "review"]


@dataclass(frozen=True)
class Counts:
    tp: int = 0
    fp: int = 0
    fn: int = 0

    @property
    def precision(self) -> float:
        return self.tp / (self.tp + self.fp) if self.tp + self.fp else 0.0

    @property
    def recall(self) -> float:
        return self.tp / (self.tp + self.fn) if self.tp + self.fn else 0.0

    @property
    def f1(self) -> float:
        denominator = 2 * self.tp + self.fp + self.fn
        return 2 * self.tp / denominator if denominator else 0.0

    def to_json(self) -> dict[str, int | float]:
        return {**asdict(self), "precision": self.precision, "recall": self.recall, "f1": self.f1}


@dataclass(frozen=True)
class ScoreTable:
    overall: Counts
    by_layer: dict[str, Counts]
    by_document_type: dict[str, Counts]
    by_definition: dict[str, Counts]

    def to_json(self) -> dict[str, object]:
        return {
            "overall": self.overall.to_json(),
            "by_layer": {key: row.to_json() for key, row in self.by_layer.items()},
            "by_document_type": {key: row.to_json() for key, row in self.by_document_type.items()},
            "by_definition": {key: row.to_json() for key, row in self.by_definition.items()},
        }


@dataclass(frozen=True)
class SpanScores:
    strict: ScoreTable
    lenient: ScoreTable


def _lenient_matches(
    predicted: set[SpanKey],
    gold: set[SpanKey],
    neighbors: Callable[[str], Set[str]],
) -> dict[SpanKey, SpanKey]:
    """Maximize one-to-one matches, preferring strict matches when tied."""
    groups: dict[tuple[str, Layer], list[SpanKey]] = defaultdict(list)
    for key in sorted(gold):
        groups[key[0], key[3]].append(key)

    related = cache(neighbors)
    adjacency: dict[tuple[str, Layer], dict[SpanKey, list[SpanKey]]] = defaultdict(dict)
    for key in sorted(predicted):
        document, start, end, layer, concept = key
        adjacency[document, layer][key] = [
            target
            for target in groups[document, layer]
            if start < target[2]
            and target[1] < end
            and (concept == target[4] or (concept and target[4] and concept in related(target[4])))
        ]

    return {
        prediction: target
        for group in adjacency.values()
        for prediction, target in _minimum_cost_matching(group).items()
    }


def _minimum_cost_matching(adjacency: Mapping[SpanKey, list[SpanKey]]) -> dict[SpanKey, SpanKey]:
    # Exact pairs are disjoint and have cost zero, so they form a minimum-cost
    # starting matching. Each shortest alternating path adds one pair at minimum
    # cost. Non-exact edges cost one; undoing one refunds that cost.
    pred_to_gold = {key: key for key, targets in adjacency.items() if key in targets}
    gold_to_pred = pred_to_gold.copy()
    while True:
        queue = deque(key for key in adjacency if key not in pred_to_gold)
        waiting = set(queue)
        pred_cost = dict.fromkeys(queue, 0)
        gold_cost: dict[SpanKey, int] = {}
        predecessor: dict[SpanKey, SpanKey] = {}
        while queue:
            key = queue.popleft()
            waiting.remove(key)
            for target in adjacency[key]:
                previous = gold_to_pred.get(target)
                if previous == key:
                    continue
                cost = pred_cost[key] + (key != target)
                if target in gold_cost and gold_cost[target] <= cost:
                    continue
                gold_cost[target] = cost
                predecessor[target] = key
                if previous is None:
                    continue
                reverse_cost = cost - (previous != target)
                if previous not in pred_cost or reverse_cost < pred_cost[previous]:
                    pred_cost[previous] = reverse_cost
                    if previous not in waiting:
                        queue.append(previous)
                        waiting.add(previous)

        end = min(
            ((cost, target) for target, cost in gold_cost.items() if target not in gold_to_pred),
            default=None,
        )
        if end is None:
            return pred_to_gold
        free: SpanKey | None = end[1]
        while free is not None:
            previous = predecessor[free]
            gold_to_pred[free] = previous
            previous_gold = pred_to_gold.get(previous)
            pred_to_gold[previous] = free
            free = previous_gold


def _table(
    predicted: set[SpanKey],
    gold: set[SpanKey],
    matches: Mapping[SpanKey, SpanKey],
    document_types: Mapping[str, str],
    defined: Callable[[str], bool],
) -> ScoreTable:
    overall: Counter[str] = Counter()
    layers: dict[str, Counter[str]] = {layer: Counter() for layer in LAYERS}
    types: dict[str, Counter[str]] = {
        kind: Counter() for kind in sorted(set(document_types.values()))
    }
    definition: dict[str, Counter[str]] = {"has_definition": Counter(), "no_definition": Counter()}
    matched_gold = set(matches.values())
    for outcome, keys in (
        ("tp", matched_gold),
        ("fp", predicted - matches.keys()),
        ("fn", gold - matched_gold),
    ):
        for doc, _, _, layer, concept in keys:
            split = "has_definition" if concept and defined(concept) else "no_definition"
            for bucket in (overall, layers[layer], types[document_types[doc]], definition[split]):
                bucket[outcome] += 1
    return ScoreTable(
        Counts(**overall),
        {key: Counts(**value) for key, value in layers.items()},
        {key: Counts(**value) for key, value in types.items()},
        {key: Counts(**value) for key, value in definition.items()},
    )


def score_spans(
    predicted: Iterable[SpanAnnotation],
    gold: Iterable[SpanAnnotation],
    documents: Iterable[SpanDocument],
    *,
    neighbors: Callable[[str], Set[str]],
    has_definition: Callable[[str], bool],
    gold_mode: GoldMode = "manual",
) -> SpanScores:
    """Matched rows use the gold definition split. Unmatched predictions use their own."""
    by_id: dict[str, SpanDocument] = {}
    for document in documents:
        if document.document_id in by_id:
            raise ValueError(f"duplicate document: {document.document_id}")
        by_id[document.document_id] = document

    def keys(annotations: Iterable[SpanAnnotation], *, is_gold: bool = False) -> set[SpanKey]:
        result: set[SpanKey] = set()
        for tag in annotations:
            if tag.document_id not in by_id:
                raise ValueError(f"unknown document: {tag.document_id}")
            actual = tag.quoted_text(by_id[tag.document_id])
            if tag.text is not None and tag.text != actual:
                raise ValueError(
                    f"span quote differs from document slice for "
                    f"{tag.document_id} at [{tag.start}, {tag.end})"
                )
            if is_gold and (
                tag.reviewer_verdict == "rejected"
                or (gold_mode == "review" and tag.reviewer_verdict not in {"confirmed", "swapped"})
            ):
                continue
            if is_gold and tag.reviewer_verdict == "swapped":
                result.add((*tag.key[:4], tag.final_concept or ""))
            else:
                result.add(tag.key)
        return result

    pred_keys, gold_keys = keys(predicted), keys(gold, is_gold=True)
    strict = {key: key for key in pred_keys & gold_keys}
    lenient = _lenient_matches(pred_keys, gold_keys, neighbors)
    types = {key: doc.document_type for key, doc in by_id.items()}
    defined = cache(has_definition)
    return SpanScores(
        _table(pred_keys, gold_keys, strict, types, defined),
        _table(pred_keys, gold_keys, lenient, types, defined),
    )


def project_passages(annotations: Iterable[SpanAnnotation]) -> dict[str, set[str]]:
    """Collapse span-layer keys to the distinct concepts emitted for each passage."""
    projected: dict[str, set[str]] = defaultdict(set)
    for annotation in annotations:
        if annotation.concept is not None:
            projected[annotation.document_id].add(annotation.concept)
    return dict(projected)


def score_passages(predicted: Iterable[SpanAnnotation], gold: Mapping[str, Set[str]]) -> Counts:
    """Use strict concept sets on the specified benchmark cohort."""
    return _score_passage_sets(project_passages(predicted), gold)


def _score_passage_sets(projected: Mapping[str, set[str]], gold: Mapping[str, Set[str]]) -> Counts:
    tp = fp = fn = 0
    for document_id, expected in gold.items():
        actual = projected.get(document_id, set())
        tp += len(actual & expected)
        fp += len(actual - expected)
        fn += len(expected - actual)
    return Counts(tp, fp, fn)


def score_passage_report(
    predicted: Iterable[SpanAnnotation],
    gold: Mapping[str, Set[str]],
    defined: Callable[[str], bool],
) -> dict[str, object]:
    """Report the strict passage projection with the same definition split as span scores."""
    projected = project_passages(predicted)
    definition = cache(defined)
    result: dict[str, object] = {"overall": _score_passage_sets(projected, gold).to_json()}
    result["by_definition"] = {
        label: _score_passage_sets(
            {
                key: {iri for iri in values if definition(iri) == include}
                for key, values in projected.items()
            },
            {
                key: {iri for iri in values if definition(iri) == include}
                for key, values in gold.items()
            },
        ).to_json()
        for label, include in (("has_definition", True), ("no_definition", False))
    }
    return result
