"""Independently compare the GAP-04 bundle with the previous verified documentation."""
import argparse
import json
import re
from pathlib import Path, PurePosixPath
from zipfile import ZipFile

from scripts.evaluate_operation_ownership import read


def final_correction(baseline, revised, catalog, validation, examples):
    if "decision_outcomes" not in validation:
        return {}
    previous = read(baseline, "business-rule-catalog")
    rules = {r["id"]: r for r in catalog["rules"]}
    aliases = catalog["aliases"]
    old_decisions = {d["id"]: d for r in previous["rules"] for d in r["decisions"]}
    new_decisions = {d["id"]: d for r in rules.values() for d in r["decisions"]}
    existing_pairs = {tuple(sorted(previous["aliases"].get(i, i) for i in pair["ids"]))
                      for pair in previous["duplicate_candidates"]}
    reported_pairs = {tuple(pair["ids"]): pair["disposition"] for pair in catalog["duplicate_candidates"]}
    previous_candidates = []
    for pair in sorted(existing_pairs):
        current = tuple(sorted(aliases.get(i, i) for i in pair))
        disposition = "consolidated" if current[0] == current[1] else reported_pairs.get(current)
        previous_candidates.append({"before": list(pair), "after": list(current), "disposition": disposition})
    audit = read(revised, "application-agnostic-audit")
    corrected = []
    for example in examples:
        for title in example.get("structured_rules", []):
            matches = [r for r in rules.values() if r["title"] == title]
            passed = len(matches) == 1 and bool(matches[0]["data_model"] or matches[0]["affected_data"]) and bool(
                matches[0]["workflows"] and matches[0]["operations"] and matches[0]["decisions"]
                and all(d["outcome_status"] == "source verified" and d["outcome_evidence"] for d in matches[0]["decisions"]))
            corrected.append({"title": title, "passed": passed})
    missing = sorted(set(old_decisions) - set(new_decisions))
    unqualified = sorted(d["id"] for d in new_decisions.values() if not d["outcome"] or not d["outcome_reason"])
    passed = (not missing and not unqualified and all(p["disposition"] for p in previous_candidates)
              and all(r["passed"] for r in corrected) and bool(audit["production"]) and "acceptance_status" in validation)
    return {"passed": passed, "previous_decisions": len(old_decisions), "previous_null_outcomes": sum(
        not d["outcome"] for d in old_decisions.values()), "current_decisions": len(new_decisions),
        "missing_decision_ids": missing, "unqualified_decisions": unqualified, "previous_candidate_dispositions": previous_candidates,
        "targeted_rule_structures": corrected, "acceptance_status": validation["acceptance_status"]}


def assess(baseline, revised, examples):
    old = read(baseline, "documentation")
    new = read(revised, "documentation")
    catalog = read(revised, "business-rule-catalog")
    validation = read(revised, "business-rule-validation")
    rules = catalog["rules"]
    preserved = ("rules", "sections", "traceability", "calculation_documentation", "canonical_operations",
                 "source_coverage_ledger", "edges", "developer_maintenance", "workflow_prerequisites",
                 "workflow_narratives", "functional_workflows")
    contracts = ("calculation-contracts.json", "operation-ownership.json", "workflow-contracts.json",
                 "workflow-prerequisite-validation.json", "maintenance-journeys.json")
    diagram_assets = [name for name in baseline.namelist() if name.startswith("workflow_") and name.endswith((".dot", ".svg"))]
    regressions = [key for key in preserved if old[key] != new[key]]
    regressions.extend(name for name in [*contracts, *diagram_assets]
                       if name not in revised.namelist() or baseline.read(name) != revised.read(name))
    release = read(revised, "release-quality")
    prior_gates = read(baseline, "release-quality")["gate_results"]
    gates = release["gate_results"]
    if len(gates) != 15 or gates.keys() != prior_gates.keys() or release["blocking_deficiencies"] or any(
            value["status"] != "PASS" or value["target"] != prior_gates[name]["target"] or
            (name != "internal_links" and value != prior_gates[name]) for name, value in gates.items()):
        regressions.append("Existing global gates or readiness")
    analyses = []
    for scenario in examples:
        members = {scenario["member"], *scenario.get("related_members", [])}
        matched = [r for r in rules if any(PurePosixPath(impl["path"]).name in members
                                          for impl in r["implementations"])]
        text = " ".join(" ".join([rule["title"], *rule["summary"], *rule["processing"], *rule["exceptions"],
                                *rule["affected_data"], *(op["title"] for op in rule["operations"]),
                                *(d["condition"] + " " + d["action"] + " " + (d["outcome"] or "")
                                                         for d in rule["decisions"])]) for rule in matched)
        missing = [pattern for pattern in scenario["expected"] if not re.search(pattern, text, re.I)]
        mismatched = [f"{title}: {op}" for title, op in scenario.get("excluded_operation_for", {}).items()
                      if not any(r["title"] == title and r["operations"] and
                                 all(link["title"] != op for link in r["operations"]) for r in matched)]
        analyses.append({"example": scenario["example"], "member": scenario["member"],
                         "rules": [r["id"] for r in matched], "missing": missing, "incorrect_ownership": mismatched,
                         "passed": bool(matched) and not missing and not mismatched and
                         any(r["operations"] and r["decisions"] for r in matched)})
    if set(old["rules"]) != {rule["id"] for rule in rules} | catalog["aliases"].keys():
        regressions.append("Stable rule IDs changed")
    correction = final_correction(baseline, revised, catalog, validation, examples)
    baseline_catalog = read(baseline, "business-rule-catalog") if "business-rule-catalog.json" in baseline.namelist() else None
    return {"passed": validation["status"] == "PASS" and not regressions and all(row["passed"] for row in analyses)
                      and (not correction or correction["passed"]),
            "reconciliation": {"before": len(old["rules"]), "after": len(rules),
                               "baseline_canonical": len(baseline_catalog["rules"]) if baseline_catalog else None,
                               "new_consolidations": len(catalog["aliases"]) - len(baseline_catalog["aliases"]) if baseline_catalog else None,
                               "consolidated_existing_ids": len(catalog["aliases"]), "aliases": catalog["aliases"]},
            "validation": validation, "examples": analyses, "regressions": regressions, "final_correction": correction,
            "preserved_workflow_assets": len(diagram_assets), "release_gates": gates}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("baseline", "revised", "examples", "output"):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    with ZipFile(args.baseline) as baseline, ZipFile(args.revised) as revised:
        report = assess(baseline, revised, json.loads(args.examples.read_text(encoding="utf-8")))
    args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    if not report["passed"]:
        raise SystemExit("One or more GAP-04 checks failed.")


if __name__ == "__main__":
    main()
