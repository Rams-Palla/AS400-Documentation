"""Compare versioned IBM i documentation bundles against the same source fixture."""

import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
from zipfile import ZipFile

from evaluate_maintenance import evaluate


def read_report(archive, name, fallback):
    return json.loads(archive.read(name)) if name in archive.namelist() else fallback


def reconcile(baseline, regenerated):
    """Compare evidence and operation identities across two versions of the same source."""
    with ZipFile(baseline) as old, ZipFile(regenerated) as new:
        previous = json.loads(old.read("documentation.json"))
        current = json.loads(new.read("documentation.json"))
        if previous["source_sha256"] != current["source_sha256"]:
            return {"status": "source snapshots differ"}
        prior_gaps = read_report(old, "direct-evidence-gaps.json", {}).get("findings", [])
        evidence = read_report(new, "direct-evidence-gaps.json", {})
        remaining = {row["id"]: row for row in evidence.get("findings", [])}
        repaired = set(evidence.get("direct_evidence_repaired", []))
        replacements = {row["original"]: row for row in evidence.get("claim_replacements", [])}
        old_claims = {row["id"]: row for section in previous["sections"] for row in section["claims"]}
        current_claims = {row["id"]: row for section in current["sections"] for row in section["claims"]}
        current_traces = {row["claim_id"]: row["evidence"] for row in current["traceability"]}
        evidence_closure = []
        for gap in prior_gaps:
            ident = gap["id"]
            resolution = replacements.get(ident, {})
            claim = current_claims.get(ident, {})
            refs = current_traces.get(ident, [])
            has_support = any(ref.get("assertion_support") or any(
                loc["role"] == "direct" for loc in ref.get("locations", [])) for ref in refs)
            status = "unresolved" if ident in remaining else "repaired" if ident in repaired else (
                "verified source relationship added" if has_support else
                "no longer flagged; disposition requires review" if claim else "missing; disposition requires review")
            evidence_closure.append({
                **gap, "assertion": old_claims[ident]["text"], "historical_stable_id": old_claims[ident].get("stable_id"),
                "semantic_id": claim.get("semantic_id"), "status": resolution.get("status", status),
                "replacement": resolution, "current_evidence": refs,
            })

        def operations(archive):
            report = read_report(archive, "operation-ownership.json", None)
            modules = report["modules"] if report else read_report(archive, "site-model.json", {}).get("modules", [])
            return {row["id"]: {**row, "module": module["name"]}
                    for module in modules for row in module.get("operations", [])}

        prior_ops, current_ops = operations(old), operations(new)
        ownership = []
        for ident in sorted(prior_ops.keys() | current_ops.keys()):
            before, after = prior_ops.get(ident), current_ops.get(ident)
            old_owners = (before or {}).get("implementing_source_members", [])
            new_owners = (after or {}).get("implementing_source_members", [])
            disposition = ("removed or renamed; review required" if after is None else "added" if before is None
                           else "ownership changed" if old_owners != new_owners
                           else "preserved" if new_owners else "unresolved")
            ownership.append({"id": ident, "before": before, "after": after, "status": disposition})
        return {"original_evidence_gaps": evidence_closure, "operation_ownership": ownership,
                "historical_relationships": read_report(new, "semantic-regression.json", {}),
                "independent_semantic_validation": "not validated"}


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
    result["reconciliation"] = reconcile(args.baseline, args.regenerated)
    args.output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
