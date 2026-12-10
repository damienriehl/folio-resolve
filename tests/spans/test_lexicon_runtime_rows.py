import gzip
import hashlib
import json
from pathlib import Path

import pytest

from folio_resolve.spans.lexicon import load_lexicon, verify_lexicon

ROW = {
    "sense_id": "good-faith:noun:0",
    "headword": "Good-Faith",
    "pos": "noun",
    "sense_index": 0,
    "domain": None,
    "tier": "tier1",
    "source": "synthetic",
    "gloss": "Honesty of intention.",
}


def _json_row(row: dict[str, object]) -> bytes:
    return json.dumps(row).encode("utf-8")


def _write_artifact(tmp_path: Path, *lines: bytes) -> tuple[Path, Path]:
    # Exercise CRLF and a final line without a terminator.
    content = b"\r\n".join(lines)
    artifact = tmp_path / "lexicon.jsonl.gz"
    artifact.write_bytes(gzip.compress(content))
    manifest = tmp_path / "lexicon.manifest.json"
    manifest.write_text(
        json.dumps(
            {
                "dataset_id": "synthetic",
                "revision": "test",
                "source_sha256": {},
                "row_count": len(lines),
                "content_sha256": hashlib.sha256(content).hexdigest(),
            }
        ),
        encoding="utf-8",
    )
    return artifact, manifest


def _assert_rejected(artifact: Path, manifest: Path, diagnostic: str) -> None:
    with pytest.raises(ValueError, match=diagnostic) as verified:
        verify_lexicon(artifact, manifest)
    with pytest.raises(ValueError, match=diagnostic) as loaded:
        load_lexicon(artifact, manifest)
    assert str(verified.value) == str(loaded.value)


@pytest.mark.parametrize(
    ("bad_row", "diagnostic"),
    [
        pytest.param(b"", "JSON", id="blank-line"),
        pytest.param(b'{"sense_id":', "JSON", id="invalid-json"),
        pytest.param(b'{"sense_id":"\xff"}', "UTF-8", id="invalid-utf8"),
        pytest.param(b"[]", "object", id="non-object"),
        pytest.param(
            _json_row({k: v for k, v in ROW.items() if k != "domain"}), "domain", id="missing"
        ),
        pytest.param(_json_row(dict(ROW, extra="field")), "extra", id="unexpected"),
        pytest.param(_json_row(dict(ROW, sense_id=17)), "sense_id", id="non-string-id"),
        pytest.param(_json_row(dict(ROW, sense_id=" \t")), "sense_id", id="blank-id"),
        pytest.param(_json_row(dict(ROW, sense_id="\ud800")), "sense_id", id="invalid-unicode-id"),
        pytest.param(_json_row(dict(ROW, headword=None)), "headword", id="null-headword"),
        pytest.param(_json_row(dict(ROW, headword=" \t")), "headword", id="blank-headword"),
        pytest.param(_json_row(dict(ROW, headword="---")), "headword", id="unmatchable-headword"),
        pytest.param(_json_row(dict(ROW, pos=None)), "pos", id="null-pos"),
        pytest.param(_json_row(dict(ROW, domain=1)), "domain", id="invalid-domain"),
        pytest.param(_json_row(dict(ROW, sense_index=True)), "sense_index", id="boolean-index"),
        pytest.param(_json_row(dict(ROW, sense_index=1.0)), "sense_index", id="float-index"),
        pytest.param(_json_row(dict(ROW, sense_index="1")), "sense_index", id="string-index"),
    ],
)
def test_verify_and_load_report_the_same_bad_physical_row(tmp_path, bad_row, diagnostic):
    artifact, manifest = _write_artifact(tmp_path, _json_row(ROW), bad_row, _json_row(ROW))
    _assert_rejected(artifact, manifest, rf"row 2:.*{diagnostic}")


def test_verify_and_load_accept_null_domain_and_keep_lookup_order(tmp_path):
    rows = (
        dict(ROW, sense_id="later-sense", sense_index=2),
        ROW,
        dict(ROW, sense_id="earlier-id", headword="good faith"),
        dict(ROW, sense_id="first-pos", pos="adjective"),
    )
    artifact, manifest = _write_artifact(tmp_path, *map(_json_row, rows))

    lexicon = load_lexicon(artifact, manifest)
    assert verify_lexicon(artifact, manifest) == lexicon.manifest
    senses = lexicon.senses_for("GOOD FAITH")
    assert [sense.sense_id for sense in senses] == [
        "first-pos",
        "earlier-id",
        "good-faith:noun:0",
        "later-sense",
    ]
    assert senses[2].headword == "Good-Faith"
    assert senses[2].domain is None


def test_integrity_errors_take_precedence_over_row_errors(tmp_path):
    artifact, manifest = _write_artifact(tmp_path, b"invalid")
    data = json.loads(manifest.read_text(encoding="utf-8"))
    manifest.write_text(
        json.dumps(dict(data, content_sha256="0" * 64, row_count=2)), encoding="utf-8"
    )
    _assert_rejected(artifact, manifest, "Lexicon digest mismatch")

    manifest.write_text(json.dumps(dict(data, row_count=2)), encoding="utf-8")
    _assert_rejected(artifact, manifest, "Lexicon row count mismatch: expected 2, actual 1")
