"""Write FOLIO class attribute coverage from an existing local OWL file."""

from __future__ import annotations

import argparse
from pathlib import Path

from folio_eval.concept_card import coverage_markdown
from folio_eval.resolve_labels import folio_cache_file
from folio_eval.span_ontology import load_snapshot


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ontology", type=Path, default=folio_cache_file())
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    report = coverage_markdown(*load_snapshot(args.ontology))
    if args.output:
        args.output.write_text(report, encoding="utf-8")
    else:
        print(report, end="")


if __name__ == "__main__":
    main()
