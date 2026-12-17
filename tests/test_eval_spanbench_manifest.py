import hashlib
import json
import re
from datetime import date
from pathlib import Path
from typing import Annotated, Literal

import pytest
from folio_eval.synthesize import SyntheticItem
from pydantic import BaseModel, ConfigDict, Field, HttpUrl, TypeAdapter, ValidationError

ROOT = Path(__file__).resolve().parents[1]
H0 = ROOT / "eval/spanbench/h0"
CORPUS = "eval/synthetic/corpus_v1.jsonl"
SELECTION = {
    "commercial agreement": "contract",
    "corporate board materials": "corporate_board_materials",
    "litigation brief": "brief",
    "regulatory submission": "regulatory_submission",
}
REAL_TYPES = {
    "contract",
    "complaint",
    "answer_with_affirmative_defenses",
    "motion",
    "brief",
    "judicial_opinion",
}
TIMEKEEPING_TYPES = {
    "timekeeping_transactional",
    "timekeeping_litigation",
    "timekeeping_regulatory",
    "timekeeping_advisory",
}
Nonempty = Annotated[str, Field(min_length=1)]


class _Record(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class _Document(_Record):
    document_id: Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9-]*$")]
    document_type: Nonempty
    path: Annotated[str, Field(pattern=r"^documents/[a-z0-9][a-z0-9-]*\.txt$")]
    sha256: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


class _RealSource(_Record):
    court_or_agency: Nonempty
    identifier: Nonempty
    url: HttpUrl
    retrieved_on: date
    filer: Nonempty


class _Real(_Document):
    kind: Literal["real"]
    source: _RealSource


class _BenchmarkSource(_Record):
    corpus: Literal["eval/synthetic/corpus_v1.jsonl"]
    item_id: Nonempty


class _Benchmark(_Document):
    kind: Literal["benchmark"]
    source: _BenchmarkSource


class _Modeled(_Document):
    kind: Literal["modeled"]


class _Manifest(_Record):
    schema_version: Literal[1]
    pending_real: list[Nonempty]
    pending_real_note: Nonempty
    documents: list[Annotated[_Real | _Benchmark | _Modeled, Field(discriminator="kind")]]


@pytest.fixture(scope="module")
def manifest():
    return _Manifest.model_validate_json((H0 / "manifest.json").read_bytes())


def test_every_document_has_one_manifest_row_and_file(manifest):
    paths = {str(p.relative_to(H0)) for p in (H0 / "documents").glob("*.txt")}
    assert len({row.document_id for row in manifest.documents}) == len(manifest.documents)
    assert len({row.path for row in manifest.documents}) == len(manifest.documents)
    assert paths == {row.path for row in manifest.documents}
    assert all(row.path == f"documents/{row.document_id}.txt" for row in manifest.documents)


def test_real_rows_require_traceable_source_fields(manifest):
    sample = {
        "court_or_agency": "Example agency",
        "identifier": "Example identifier",
        "url": "https://example.org/filing",
        "retrieved_on": "2026-12-17",
        "filer": "Example filer",
    }
    adapter = TypeAdapter(_RealSource)
    assert adapter.validate_python(sample).retrieved_on == date(2026, 12, 17)
    for field in sample:
        with pytest.raises(ValidationError):
            adapter.validate_python({key: value for key, value in sample.items() if key != field})
    for row in manifest.documents:
        if isinstance(row, _Real):
            assert row.document_type in REAL_TYPES | TIMEKEEPING_TYPES
            assert (H0 / row.path).read_text().strip()


def test_all_required_types_exist_or_are_documented_pending_real(manifest):
    pending = set(manifest.pending_real)
    real = {row.document_type for row in manifest.documents if isinstance(row, _Real)}
    all_types = {row.document_type for row in manifest.documents}
    assert pending <= REAL_TYPES
    assert len(pending) == len(manifest.pending_real)
    assert pending.isdisjoint(real)
    assert real | pending >= REAL_TYPES
    assert all_types | pending >= REAL_TYPES | TIMEKEEPING_TYPES
    assert not pending or "orchestrator" in manifest.pending_real_note.casefold()


def test_stored_hash_matches_every_document_byte(manifest):
    for row in manifest.documents:
        assert hashlib.sha256((H0 / row.path).read_bytes()).hexdigest() == row.sha256


def test_four_benchmark_rows_are_first_scoreable_per_selected_type(manifest):
    rows = [
        SyntheticItem.from_json(json.loads(line))
        for line in (ROOT / CORPUS).read_text().splitlines()
    ]
    expected = {
        alias: min(
            (
                row
                for row in rows
                if row.doc_type == native and row.is_scoreable and not row.is_nomatch
            ),
            key=lambda row: row.item_id,
        )
        for native, alias in SELECTION.items()
    }
    found = [row for row in manifest.documents if isinstance(row, _Benchmark)]
    assert len(found) == 4
    assert {row.document_type for row in found} == set(expected)
    for row in found:
        item = expected[row.document_type]
        assert row.source.item_id == item.item_id
        assert (H0 / row.path).read_bytes() == item.text.encode("utf-8")
        assert item.gold_iris


def test_modeled_timekeeping_exemplars_have_all_four_subtypes(manifest):
    modeled = [row for row in manifest.documents if isinstance(row, _Modeled)]
    assert len(modeled) == 4
    assert {row.document_type for row in modeled} == TIMEKEEPING_TYPES
    for row in modeled:
        text = (H0 / row.path).read_text()
        assert 300 <= len(text.split()) <= 500
        assert len(re.findall(r"\b\d+\.\d h\b", text)) >= 4


def test_real_rows_accept_a_whole_document(tmp_path, monkeypatch):
    import sys

    document = tmp_path / "documents/whole.txt"
    document.parent.mkdir()
    document.write_text("Paragraph with public filing text. " * 120)
    manifest = _Manifest.model_validate(
        {
            "schema_version": 1,
            "pending_real": [],
            "pending_real_note": "Complete.",
            "documents": [
                {
                    "kind": "real",
                    "document_id": "whole",
                    "document_type": "motion",
                    "path": "documents/whole.txt",
                    "sha256": hashlib.sha256(document.read_bytes()).hexdigest(),
                    "source": {
                        "court_or_agency": "Example court",
                        "identifier": "1",
                        "url": "https://example.org/filing",
                        "retrieved_on": "2026-12-17",
                        "filer": "Example filer",
                    },
                }
            ],
        }
    )
    monkeypatch.setattr(sys.modules[__name__], "H0", tmp_path)
    test_real_rows_require_traceable_source_fields(manifest)
    test_stored_hash_matches_every_document_byte(manifest)
