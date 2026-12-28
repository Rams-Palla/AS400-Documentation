"""Reconcile previously generated IBM i drafts under the current block validator."""
import argparse
from collections import Counter
import json
from pathlib import Path
from zipfile import ZipFile

from app.completeness import coverage_ledger
from app.discovery import discover
from app.source_evidence import SourceEvidence


def replay(path, discovery, sources):
    with ZipFile(path) as bundle:
        doc = json.loads(bundle.read("documentation.json"))
    if doc["source_sha256"] != sources.archive_sha256:
        raise ValueError("The draft does not document this source snapshot.")
    claims = [claim for section in doc["sections"] for claim in section["claims"]]
    rows = coverage_ledger(discovery, sources, claims)
    return {
        "bundle": path.name, "source_sha256": sources.archive_sha256,
        "original_gates": doc["quality"]["gates"],
        "replayed_classifications": dict(Counter(row["classification"] for row in rows)),
        "material_coverage": {"covered": sum(row["material_covered"] for row in rows),
                              "applicable": sum(row["material_applicable"] for row in rows)},
        "critical_candidates": sum(row["critical_candidate"] for row in rows),
        "programs": rows,
        "independent_semantic_validation": "not validated",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("drafts", nargs="+", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    original = args.source.read_bytes()
    discovery = discover(original)
    sources = SourceEvidence(original, discovery)
    results = [replay(draft, discovery, sources) for draft in args.drafts]
    args.output.write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
