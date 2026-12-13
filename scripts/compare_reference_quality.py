"""Compare versioned IBM i documentation bundles against the same source fixture."""

import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
from zipfile import ZipFile

from evaluate_maintenance import evaluate


def assess_bundle(bundle, source, scenarios):
    with ZipFile(bundle) as archive:
        manifest = json.loads(archive.read("bundle-manifest.json"))
        doc = json.loads(archive.read("documentation.json"))
        nav = json.loads(archive.read("reference-conformance.json"))
        site = json.loads(archive.read("site-model.json"))
        names = set(archive.namelist())
        ledger = doc.get("source_coverage_ledger", [])
        critical = [row for row in ledger if row["critical_candidate"]]
        if archive.testzip() or any(sha256(archive.read(row["path"])).hexdigest() != row["sha256"]
                                    for row in manifest["files"]):
            raise ValueError(f"Corrupt bundle or mismatched manifest: {bundle.name}")
        contracts = {}
        if "output-contract-completeness.json" in names:
            contracts = json.loads(archive.read("output-contract-completeness.json"))
        notes = {
            "file": bundle.name,
            "source_reconciled": manifest["source_sha256"] == sha256(source.read_bytes()).hexdigest(),
            "navigation": nav,
            "modules": [{"name": row["name"], "page": row["page"], "programs": row["programs"],
                         "classification": row.get("classification", "candidate")} for row in site["modules"]],
            "diagram_definitions": sum(name.endswith(".dot") for name in names),
            "diagram_links": json.loads(archive.read("diagram-links.json")) if "diagram-links.json" in names else None,
            "site_assets": doc["quality"].get("site"),
            "file_coverage": doc["quality"]["coverage_percent"],
            "source_edges": dict(Counter(row["resolution"] for row in doc["edges"])),
            "walkthroughs": {"covered": sum(bool(row["walkthrough_claims"]) for row in ledger), "eligible": len(ledger),
                             "structurally_complete": sum(row["structurally_complete"] for row in ledger),
                             "critical_complete": sum(row["structurally_complete"] for row in critical),
                             "critical_candidates": len(critical)},
            "contracts": contracts.get("counts"),
            "contract_detail": contracts.get("contracts", []),
            "quality_gates": doc["quality"].get("gates"),
            "model_execution": doc["quality"].get("model_execution"),
            "semantic_accuracy": "not validated",
            "native_runtime": "not validated",
        }
    if scenarios is not None:
        notes["maintenance_scenarios"] = evaluate(bundle, source, scenarios)
    return notes


def main():
    cmd = argparse.ArgumentParser(description=__doc__)
    cmd.add_argument("baseline", type=Path)
    cmd.add_argument("regenerated", type=Path)
    cmd.add_argument("source", type=Path)
    cmd.add_argument("--scenarios", type=Path)
    cmd.add_argument("--output", type=Path, required=True)
    args = cmd.parse_args()
    scenarios = json.loads(args.scenarios.read_text(encoding="utf-8")) if args.scenarios else None
    result = {label: assess_bundle(bundle, args.source, scenarios) for label, bundle in
              (("baseline", args.baseline), ("regenerated", args.regenerated))}
    args.output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
