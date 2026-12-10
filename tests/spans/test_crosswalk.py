import csv
from pathlib import Path

import pytest

from folio_resolve.spans.crosswalk import load_crosswalk

FIXTURE = Path(__file__).parent / "fixtures/folio-opengloss-mini.sssom.tsv"
BREACH = "https://folio.openlegalstandard.org/BreachOfContract"
SKOS = "http://www.w3.org/2004/02/skos/core#"


def test_fixture_links_confidences_metadata_and_expanded_curies():
    crosswalk = load_crosswalk(FIXTURE)
    links = crosswalk.for_subject(BREACH)
    assert [(r.predicate_id, r.object_id, r.confidence) for r in links] == [
        (SKOS + "broadMatch", "breach:noun:0", 0.85),
        (SKOS + "exactMatch", "breach_of_contract:noun:0", 0.95),
    ]
    assert all(r.subject_id == BREACH for r in links)
    assert all(
        r.mapping_justification == "https://w3id.org/semapv/vocab/ManualMappingCuration"
        for r in links
    )
    assert all(r.mapping_set_id == crosswalk.metadata["mapping_set_id"] for r in links)
    assert all(r.mapping_set_version == "0.1.0" for r in links)
    assert crosswalk.metadata["subject_source_version"] == "synthetic-folio-1"
    assert crosswalk.for_subject("missing") == ()


def test_ogs_namespace_is_read_from_header_for_curies_and_expanded_ids(tmp_path):
    contents = (
        FIXTURE.read_text()
        .replace(
            "tag:folio.openlegalstandard.org,2026:opengloss/sense/", "https://example.org/senses/"
        )
        .replace("OGS:breach:noun:0", "https://example.org/senses/breach:noun:0")
    )
    path = tmp_path / "alternate.tsv"
    path.write_text(contents)
    assert load_crosswalk(path).for_subject(BREACH)[0].object_id == "breach:noun:0"


def test_required_column_named_and_extra_column_ignored(tmp_path):
    lines = FIXTURE.read_text().splitlines()
    for mode in ("missing", "extra"):
        changed = []
        for line in lines:
            if not line.startswith("#"):
                cells = line.split("\t")
                if mode == "missing":
                    cells.pop(2)
                else:
                    cells.append("ignored_column" if cells[0] == "subject_id" else "ignored_value")
                line = "\t".join(cells)
            changed.append(line)
        path = tmp_path / f"{mode}.tsv"
        path.write_text("\n".join(changed))
        if mode == "missing":
            with pytest.raises(ValueError, match="predicate_id"):
                load_crosswalk(path)
        else:
            assert len(load_crosswalk(path).for_subject(BREACH)) == 2


@pytest.mark.parametrize("column", ["subject_id", "subject_label"])
def test_duplicate_named_column_reports_table_header_line(tmp_path, column):
    lines = FIXTURE.read_text().splitlines()
    header_index = next(i for i, line in enumerate(lines) if line.startswith("subject_id\t"))
    lines[header_index] += f"\t{column}"
    for i in range(header_index + 1, len(lines)):
        lines[i] += "\tduplicate"
    path = tmp_path / "duplicate-column.tsv"
    path.write_text("\n".join(lines) + "\n")

    with pytest.raises(
        ValueError, match=rf"SSSOM row {header_index + 1}: duplicate column '{column}'"
    ):
        load_crosswalk(path)


def test_short_row_reports_missing_required_cell(tmp_path):
    lines = FIXTURE.read_text().splitlines()
    row_index = next(i for i, line in enumerate(lines) if line.startswith("FOLIO:"))
    lines[row_index] = "\t".join(lines[row_index].split("\t")[:2])
    path = tmp_path / "short-row.tsv"
    path.write_text("\n".join(lines) + "\n")

    with pytest.raises(
        ValueError, match=rf"SSSOM row {row_index + 1}: missing required cell 'predicate_id'"
    ):
        load_crosswalk(path)


@pytest.mark.parametrize("value", ["", "  ", None], ids=["empty", "whitespace", "all-empty"])
def test_blank_required_cell_reports_physical_line(tmp_path, value):
    lines = FIXTURE.read_text().splitlines()
    lines.insert(-1, "")
    header = next(line.split("\t") for line in lines if line.startswith("subject_id\t"))
    cells = lines[-1].split("\t")
    if value is None:
        column = "subject_id"
        cells = [""] * len(header)
    else:
        column = "mapping_justification"
        cells[header.index(column)] = value
        cells[header.index("predicate_id")] = "skos:prefLabel"
    lines[-1] = "\t".join(cells)
    path = tmp_path / "empty-cell.tsv"
    path.write_text("\n".join(lines) + "\n")

    with pytest.raises(
        ValueError, match=rf"SSSOM row {len(lines)}: empty required cell '{column}'"
    ):
        load_crosswalk(path)


def test_non_mapping_predicate_names_row_number(tmp_path):
    contents = FIXTURE.read_text().replace("skos:broadMatch", "skos:prefLabel")
    path = tmp_path / "invalid.tsv"
    path.write_text(contents)
    row_number = next(
        i for i, line in enumerate(contents.splitlines(), 1) if line.startswith("FOLIO:")
    )
    with pytest.raises(ValueError, match=rf"row {row_number}\b"):
        load_crosswalk(path)


def test_literal_quotes_preserve_labels_and_column_values(tmp_path, monkeypatch):
    expected = load_crosswalk(FIXTURE)
    lines = FIXTURE.read_text().splitlines()
    table_start = next(i for i, line in enumerate(lines) if not line.startswith("#"))
    columns = lines[table_start].split("\t")
    rows = [dict(zip(columns, line.split("\t"), strict=True)) for line in lines[table_start + 1 :]]
    rows[0]["subject_label"] = '"Would" Language'
    rows[1]["object_label"] = 'Forward-looking MAE Standard - "Would" Language'
    path = tmp_path / "literal-quotes.tsv"
    path.write_text(
        "\n".join(
            lines[: table_start + 1] + ["\t".join(row[column] for column in columns) for row in rows]
        )
        + "\n"
    )
    parsed_rows = []

    class RecordingDictReader(csv.DictReader):
        def __next__(self):
            row = super().__next__()
            parsed_rows.append(row)
            return row

    monkeypatch.setattr(csv, "DictReader", RecordingDictReader)
    assert load_crosswalk(path) == expected
    assert parsed_rows == rows


def test_non_ogs_object_names_row_number_and_namespace(tmp_path):
    lines = FIXTURE.read_text().splitlines()
    lines.insert(3, "#   OGL: https://example.org/opengloss/lemma/")
    table_start = next(i for i, line in enumerate(lines) if not line.startswith("#"))
    columns = lines[table_start].split("\t")
    row_index = table_start + 2
    cells = lines[row_index].split("\t")
    cells[columns.index("object_id")] = "OGL:breach"
    lines[row_index] = "\t".join(cells)
    path = tmp_path / "non-ogs-object.tsv"
    path.write_text("\n".join(lines) + "\n")
    with pytest.raises(
        ValueError,
        match=rf"SSSOM row {row_index + 1}: object_id is outside the OGS namespace",
    ):
        load_crosswalk(path)


def test_quoted_header_scalars_and_prefixes(tmp_path):
    contents = (
        FIXTURE.read_text()
        .replace("#   OGS: tag:", '#   "OGS:": tag:')
        .replace("# mapping_set_version: 0.1.0", "# mapping_set_version: '0.1.0'")
    )
    path = tmp_path / "quoted.tsv"
    path.write_text(contents)
    assert load_crosswalk(path).for_subject(BREACH)[0].mapping_set_version == "0.1.0"


@pytest.mark.parametrize("omission", ["column", "trailing-cell"])
def test_confidence_can_be_omitted(tmp_path, omission):
    lines = []
    for line in FIXTURE.read_text().splitlines():
        if not line.startswith("#"):
            cells = line.split("\t")
            if omission == "column":
                cells.pop(7)
            else:
                cells = cells[: 8 if cells[0] == "subject_id" else 7]
            line = "\t".join(cells)
        lines.append(line)
    path = tmp_path / "no-confidence.tsv"
    path.write_text("\n".join(lines))
    assert all(link.confidence is None for link in load_crosswalk(path).for_subject(BREACH))


@pytest.mark.parametrize(("value", "expected"), [("", None), ("1", 1.0), ("1e-300", 1e-300)])
def test_blank_and_valid_boundary_confidence(tmp_path, value, expected):
    path = tmp_path / "confidence.tsv"
    path.write_text(FIXTURE.read_text().replace("\t0.95\t", f"\t{value}\t"))
    assert load_crosswalk(path).for_subject(BREACH)[1].confidence == expected


@pytest.mark.parametrize("value", ["NaN", "inf", "-inf", "0", "-0.1", "1.01", "not-a-number"])
def test_invalid_confidence_names_physical_line(tmp_path, value):
    lines = FIXTURE.read_text().splitlines()
    lines.insert(-1, "")
    lines[-1] = lines[-1].replace("\t0.95\t", f"\t{value}\t")
    path = tmp_path / "invalid-confidence.tsv"
    path.write_text("\n".join(lines) + "\n")
    with pytest.raises(ValueError, match=rf"SSSOM row {len(lines)}: confidence\b"):
        load_crosswalk(path)
