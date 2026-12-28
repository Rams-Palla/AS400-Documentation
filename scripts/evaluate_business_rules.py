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
        if disposition is None and all(rule_id in rules for rule_id in current):
            # A previous duplicate candidate may resolve into two canonical rules
            # when source-backed decisions show different conditions or outcomes.
            left, right = (rules[rule_id] for rule_id in current)
            left_decisions = {(d.get("condition"), d.get("outcome")) for d in left.get("decisions", [])}
            right_decisions = {(d.get("condition"), d.get("outcome")) for d in right.get("decisions", [])}
            if left_decisions and right_decisions and left_decisions != right_decisions:
                disposition = "retained as distinct source-backed rules"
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
    missing = sorted(set(old_decisions) - set(new_decisions) - set(catalog.get("decision_aliases", {})))
    unqualified = sorted(d["id"] for d in new_decisions.values() if not d["outcome"] or not d["outcome_reason"])
    branch_cases = []
    for scenario in examples:
        for case in scenario.get("branch_effects", []):
            matches = [d for d in new_decisions.values() if re.search(case["condition"], d["condition"], re.I)
                       and re.search(case["action"], d["action"], re.I)]
            branch_cases.append({"condition": case["condition"], "decisions": [d["id"] for d in matches],
                "passed": bool(matches) and all(d.get("condition_status") == "replayed branch"
                    and all(re.search(pattern, d["outcome"], re.I) for pattern in case["required"])
                    and not any(re.search(pattern, d["outcome"], re.I) for pattern in case["forbidden"]) for d in matches)})
    old_gaps = [d["id"] for d in old_decisions.values() if d.get("outcome_status") == "not evidenced"]
    evidence_corrections = [{"id": key, "status": new_decisions.get(key, {}).get("outcome_status"),
                             "reason": new_decisions.get(key, {}).get("outcome_reason")} for key in old_gaps]
    gate = validation.get("condition_to_effect", {})
    sql_cases = []
    for scenario in examples:
        for expected in scenario.get("sql_diagnostics", []):
            rows = [d for d in validation.get("sql_statement_association", {}).get("indexed_diagnostics", [])
                    if PurePosixPath(d["path"]).name == scenario["member"] and d["guard_line"] == expected["guard"]]
            decisions = [d for d in new_decisions.values() if d.get("sql_origin")
                         and PurePosixPath(d["sql_origin"]["path"]).name == scenario["member"]
                         and any(line == expected["guard"] and path == d["sql_origin"]["path"] for path, line, _ in d["source_effects"])]
            sql_cases.append({"guard": expected["guard"], "passed": bool(rows and decisions)
                and all(any(origin["statement"]["line"] == expected["statement"] for origin in d["origins"])
                        and d["results"] == expected["results"] for d in rows)
                and all(d["sql_origin"]["line"] == expected["statement"] for d in decisions)})
        for a, b in scenario.get("consolidate_pairs", []):
            sql_cases.append({"pair": [a, b], "passed": aliases.get(a, a) == aliases.get(b, b)})
        if keyed_id := scenario.get("keyed_rule"):
            record = rules.get(aliases.get(keyed_id, keyed_id), {})
            sql_cases.append({"keyed_rule": keyed_id, "passed": bool(record.get("keyed_selection"))
                              and all(d["condition_status"] == "keyed iteration" for d in record["decisions"])})
    passed = (not missing and not unqualified and all(p["disposition"] for p in previous_candidates)
              and all(r["passed"] for r in [*corrected, *branch_cases, *sql_cases])
              and (not branch_cases or gate.get("status") == "PASS")
              and bool(audit["production"]) and "acceptance_status" in validation)
    return {"passed": passed, "previous_decisions": len(old_decisions), "previous_null_outcomes": sum(
        not d["outcome"] for d in old_decisions.values()), "current_decisions": len(new_decisions),
        "missing_decision_ids": missing, "unqualified_decisions": unqualified, "previous_candidate_dispositions": previous_candidates,
        "targeted_rule_structures": corrected, "branch_effect_cases": branch_cases, "sql_and_keyed_cases": sql_cases,
        "previously_unresolved_outcomes": evidence_corrections, "acceptance_status": validation["acceptance_status"]}


def workflow_behavior(bundle):
    """Ignore regenerated descriptive text while checking the published workflow contract."""
    rules = read(bundle, "workflow-contracts")
    behavior = []
    def relation_signature(item):
        caller_path = item.get("caller_path", item.get("caller"))
        caller_line = item.get("caller_line", item.get("line"))
        target_path = item.get("target_path", item.get("path"))
        condition = item.get("condition")
        return (caller_path, caller_line, target_path, condition,
                item.get("condition_path", caller_path if condition else None), item.get("condition_line"),
                item.get("relationship_role", item.get("role")), item.get("basis"))
    for row in rules["workflows"]:
        row = dict(row)
        row["prerequisites"] = sorted((relation_signature(item) for item in row.get("prerequisites", [])), key=str)
        note = dict(row.pop("narrative", {}))
        for key in ("trigger", "prerequisites"):
            note.pop(key, None)
        preconditions = [{k: v for k, v in p.items() if k not in {
            "text", "sources", "evidence", "caller_path", "caller_line", "target_path", "condition",
            "condition_path", "condition_line", "relationship_role"}} for p in row.pop("preconditions", [])]
        invocation = row.pop("invocation_context", None)
        control = ({k: {field: v for field, v in value.items() if field != "sources"}
                    for k, value in invocation.items() if isinstance(value, dict)} if invocation else None)
        row.pop("shared_preconditions", None)
        row.pop("triggers", None)
        behavior.append((row, note, preconditions, control))
    return behavior


def prerequisite_validation_preserved(baseline, revised):
    """Compare the established GAP-03 contract while allowing the additive source inventory."""
    before = read(baseline, "workflow-prerequisite-validation")
    after = read(revised, "workflow-prerequisite-validation")
    legacy_counts = set(before.get("counts", {}))
    if (before.get("status") != after.get("status") or before.get("errors") != after.get("errors")
            or any(before["counts"].get(key) != after["counts"].get(key) for key in legacy_counts)):
        return False
    recognition = after.get("recognition")
    if not recognition:
        return False
    counts = recognition.get("counts", {})
    categories = (counts.get("recognized"), counts.get("partially_recognized"), counts.get("unresolved"))
    coordinate = after.get("source_coordinate_validation", {})
    return (recognition.get("status") in {"PASS", "NOT OBSERVED"}
            and all(isinstance(value, int) and value >= 0 for value in categories)
            and counts.get("source_discovered") == sum(categories)
            and coordinate.get("status") == "PASS"
            and coordinate.get("shared_relationship_references") == 12)


def normalized_workflow_relationships(workflows):
    """Compare legacy path/line relationships with explicit caller/target coordinates."""
    result = []
    for workflow in workflows:
        row = dict(workflow)
        relations = []
        for item in row.get("prerequisites", []):
            caller = item.get("caller_path", item.get("caller"))
            line = item.get("caller_line", item.get("line"))
            target = item.get("target_path", item.get("path"))
            condition = item.get("condition")
            relations.append((caller, line, target, condition,
                              item.get("condition_path", caller if condition else None), item.get("condition_line"),
                              item.get("relationship_role", item.get("role")), item.get("basis")))
        row["prerequisites"] = sorted(relations, key=str)
        result.append(row)
    return result


def assess(baseline, revised, examples):
    old = read(baseline, "documentation")
    new = read(revised, "documentation")
    catalog = read(revised, "business-rule-catalog")
    validation = read(revised, "business-rule-validation")
    rules = catalog["rules"]
    preserved = ("rules", "sections", "traceability", "calculation_documentation", "canonical_operations",
                 "source_coverage_ledger", "edges", "developer_maintenance",
                 "workflow_narratives", "functional_workflows")
    contracts = ("calculation-contracts.json", "operation-ownership.json",
                 "workflow-prerequisite-validation.json", "maintenance-journeys.json")
    diagram_assets = [name for name in baseline.namelist() if name.startswith("workflow_") and name.endswith((".dot", ".svg"))]
    regressions = [key for key in preserved if (normalized_workflow_relationships(old[key]) !=
                    normalized_workflow_relationships(new[key]) if key == "functional_workflows" else old[key] != new[key])]
    if workflow_behavior(baseline) != workflow_behavior(revised):
        regressions.append("Workflow prerequisite behavior, identities or graphs")
    regressions.extend(name for name in ("calculation-contracts.json", "operation-ownership.json",
                                         "maintenance-journeys.json", *diagram_assets)
                       if name not in revised.namelist() or baseline.read(name) != revised.read(name))
    if ("workflow-prerequisite-validation.json" not in revised.namelist()
            or not prerequisite_validation_preserved(baseline, revised)):
        regressions.append("workflow-prerequisite-validation.json")
    release = read(revised, "release-quality")
    prior_gates = read(baseline, "release-quality")["gate_results"]
    gates = release["gate_results"]
    if len(gates) != 15 or gates.keys() != prior_gates.keys() or release["blocking_deficiencies"] or any(
            value["status"] != "PASS" or value["target"] != prior_gates[name]["target"] or
            (name != "internal_links" and value != prior_gates[name]) for name, value in gates.items()):
        regressions.append("Existing global gates or readiness")
    analyses = []
    decisions_by_id = {d["id"]: d for rule in rules for d in rule["decisions"]}
    for scenario in examples:
        members = {scenario["member"], *scenario.get("related_members", [])}
        matched = [r for r in rules if any(PurePosixPath(impl["path"]).name in members
                                          for impl in r["implementations"])]
        text = " ".join(" ".join([rule["title"], *rule["summary"], *rule["processing"], *rule["exceptions"],
                                *rule["affected_data"], *(op["title"] for op in rule["operations"]),
                                *(d["condition"] + " " + d["action"] + " " + (d["outcome"] or "")
                                                         for d in [*rule["decisions"], *(decisions_by_id[item["id"]]
                                                                 for item in rule.get("decision_references", []))])]) for rule in matched)
        missing = [pattern for pattern in scenario["expected"] if not re.search(pattern, text, re.I)]
        mismatched = [f"{title}: {op}" for title, op in scenario.get("excluded_operation_for", {}).items()
                      if not any(r["title"] == title and r["operations"] and
                                 all(link["title"] != op for link in r["operations"]) for r in matched)]
        analyses.append({"example": scenario["example"], "member": scenario["member"],
                         "rules": [r["id"] for r in matched], "missing": missing, "incorrect_ownership": mismatched,
                         "passed": bool(matched) and not missing and not mismatched and
                         any(r["operations"] and (r["decisions"] or r.get("decision_references")) for r in matched)})
    if set(old["rules"]) != {rule["id"] for rule in rules} | catalog["aliases"].keys() | {
            r["id"] for r in catalog.get("program_observations", [])}:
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
