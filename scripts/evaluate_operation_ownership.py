"""Assess the packaged canonical ownership model using an independent fixture."""
import argparse
import json
import re
from pathlib import Path, PurePosixPath
from zipfile import ZipFile

from scripts.calculation_scenarios import assess_accuracy


def read(archive, stem):
    return json.loads(archive.read(stem + ".json"))


def member(path):
    return PurePosixPath(path).name.split(".")[0]


def catalogue(report):
    return [{**operation, "module": module["name"]} for module in report["modules"] for operation in module["operations"]]


def has_anchor(archive, location):
    page, _, anchor = location.partition("#")
    return page in archive.namelist() and (not anchor or f'id="{anchor}"'.encode() in archive.read(page))


def final_accuracy(old, new, source, fixture, calculation_fixture):
    before, after = (read(archive, "operation-ownership") for archive in (old, new))
    previous = {op["id"]: op for op in catalogue(before)}
    operations = {op["id"]: op for op in catalogue(after)}
    caller = fixture["caller"]
    prerequisite, prerequisite_line = fixture["shared_prerequisite"]
    cases = []
    for title, target, action, line, declaration in fixture["dispatches"]:
        operation, = [op for op in operations.values() if op["title"] == title]
        def call_lines(record):
            return sorted(row["line"] for row in record["relationships"]
                          if member(row["caller"]) == caller and member(row["target"]) == target)
        dispatch = [row for row in operation["relationships"] if row["scope"] == "operation dispatch"]
        dependencies = [row for row in operation["program_dependencies"] if member(row["caller"]) == caller
                        and member(row["target"]) == target]
        declarations = sorted(item["line"] for row in dependencies for item in row["declarations"]
                              if member(item["path"]) == caller)
        shared = any(member(row["caller"]) == caller and member(row["target"]) == prerequisite and
                     row["line"] == prerequisite_line and row["scope"] == "shared prerequisite"
                     for row in operation["relationships"])
        passed = (call_lines(operation) == [line] and declarations == [declaration] and shared
                  and any(member(row["caller"]) == caller and row["line"] == line and repr(action) in row["condition"]
                          for row in dispatch))
        cases.append({"operation": title, "action": action, "before": call_lines(previous[operation["id"]]),
                      "after": call_lines(operation), "prototype_declarations": declarations,
                      "shared_prerequisite_preserved": shared, "passed": passed})
    calc = read(new, "calculation-contracts")
    view_cases = []
    for expression, alias, view in fixture["view_calculations"]:
        site, = [row for row in calc["sites"] if member(row["path"]) == fixture["view_member"] and row["expression"] == expression]
        owners = [row for row in calc["supporting_definitions"] if row["id"] in site["supporting_owners"]]
        valid = (len(owners) == 1 and owners[0]["name"] == view and alias in owners[0]["projection"]
                 and owners[0]["applicability"] == "source evidenced" and not owners[0]["uncovered_sites"]
                 and not site["operation_owners"] and all(has_anchor(new, owners[0][key]) for key in ("reference", "source")))
        view_cases.append({"expression": expression, "owners": site["supporting_owners"], "view": view, "passed": valid})
    name, predicate = fixture["filtered_view"]
    filter_preserved = any(row["name"] == name and row["predicate"] == predicate and row["applicability"] == "not applicable"
                           for row in calc["supporting_definitions"])
    doc = read(new, "documentation")
    gap01 = assess_accuracy(source, calculation_fixture, doc)
    unchanged = previous.keys() == operations.keys() and all(previous[key][field] == operations[key][field]
        for key in previous for field in ("module", "title", "dispatch", "ownership_evidence"))
    anchor_count = sum(has_anchor(new, site[key]) for site in calc["sites"] for key in ("reference", "source"))
    declarations_disjoint = all((link["caller"], link["target"], link["line"]) not in {
        (row["caller"], row["target"], item["line"]) for row in op["program_dependencies"]
        for item in row["declarations"] if item["path"] == row["caller"]}
        for op in operations.values() for link in op["relationships"])
    dispatch_owners = {(row["caller"], row["target"], row["line"]): op["id"]
                       for op in operations.values() for row in op["dispatch"]}
    wrong_dispatch_links = []
    for op in operations.values():
        for link in op["relationships"]:
            key = (link["caller"], link["target"], link["line"])
            if key not in dispatch_owners:
                continue
            if dispatch_owners[key] != op["id"] and not (link["scope"] == "shared prerequisite"
                    and any(row["caller"] == link["caller"] and link["line"] < row["condition_line"] for row in op["dispatch"])):
                wrong_dispatch_links.append({"operation": op["id"], "relationship": link})
    unresolved = [site["id"] for site in calc["sites"] if site.get("ownership_status") == "unresolved"]
    checked = sum(site["control_validation"] == "source checked" for site in calc["sites"])
    agreement = (read(new, "site-model")["supporting_definitions"] == after["supporting_definitions"] and all(
        row["relationships"] == operations[row["id"]]["relationships"] and
        row["program_dependencies"] == operations[row["id"]]["program_dependencies"]
        for row in catalogue(read(new, "site-model"))))
    passed = (all(row["passed"] for row in [*cases, *view_cases]) and unchanged and not unresolved and not wrong_dispatch_links and
              filter_preserved and declarations_disjoint and agreement and
              anchor_count == 2 * len(calc["sites"]) and all(item["source_matches"] and item["published_matches"]
              and all(case["passed"] for case in item["cases"]) for item in gap01))
    return {"passed": passed, "branch_relationships": cases, "reporting_calculations": view_cases,
            "filtered_view_confirmed": filter_preserved, "canonical_operations_preserved": unchanged,
            "declarations_distinct_from_invocations": declarations_disjoint, "ownership_models_agree": agreement,
            "calculation_source_and_reference_anchors": anchor_count, "source_checked_calculation_sites": checked,
            "unresolved_calculations": unresolved, "unrelated_dispatch_links": wrong_dispatch_links, "gap01_scenarios": gap01}


def assess(old, new, source, fixture):
    before = read(old, "operation-ownership")
    after = read(new, "operation-ownership")
    ops = catalogue(after)
    owners = {op["id"]: set(map(member, op["implementing_source_members"])) for op in ops}
    by_member = {name: [op for op in ops if name in owners[op["id"]]] for names in owners.values() for name in names}
    components = after["executable_responsibilities"]
    baseline, current = read(old, "documentation"), read(new, "documentation")
    legacy = catalogue(before)
    ref_members = {row["path"] for row in read(new, "source-coverage-ledger")}
    criteria = {}
    criteria["operation_cases"] = [{"member": name, "name_pattern": title, "matches": [op["id"] for op in by_member.get(name, [])
                                   if re.search(title, op["title"], re.I)]} for name, title in fixture["operations"]]
    matched_ids = [case["matches"][0] for case in criteria["operation_cases"] if len(case["matches"]) == 1]
    criteria["combined_distinct_operations"] = len(matched_ids) - len(set(matched_ids))
    criteria["missing_support"] = [[owner, support] for owner, support in fixture["support"]
        if not any(member(row["path"]) == support for op in by_member.get(owner, []) for row in op["relationships"])]
    criteria["incorrect_primary"] = sorted(set(fixture["excluded_primary"]) & by_member.keys())
    criteria["incorrect_module_pairs"] = [[left, right] for left, right in fixture["distinct_modules"]
        if {op["module"] for op in by_member.get(left, [])} & {op["module"] for op in by_member.get(right, [])}]
    expected = set(fixture["dispatch_lines"])
    observed = {line: [op["id"] for op in ops for entry in op["dispatch"]
                       if entry["line"] == line and member(entry["caller"]) == fixture["dispatch_caller"]] for line in expected}
    criteria["dispatch"] = observed
    dispatch_ids = [ids[0] for ids in observed.values() if len(ids) == 1]
    criteria["combined_dispatch_entries"] = len(dispatch_ids) - len(set(dispatch_ids))
    criteria["component_reconciliation"] = {"expected": len(ref_members), "observed": len(components),
        "missing": sorted(ref_members - {row["path"] for row in components}),
        "unresolved": [row["path"] for row in components if (row["component"] or {}).get("role") == "unresolved"]}
    criteria["unowned_calculation_members"] = [name for name in fixture["calculation_owners"]
        if not any(op["calculations"] for op in by_member.get(name, []))]
    old_gates = read(old, "release-quality")["gate_results"]
    gates = read(new, "release-quality")["gate_results"]
    criteria["gate_regressions"] = [key for key, row in old_gates.items() if row["status"] == "PASS"
                                    and gates.get(key, {}).get("status") != "PASS"]
    criteria["prior_population_regressions"] = [key for key, row in old_gates.items()
        if key not in {"applicable_contracts_assessed", "internal_links", "diagram_navigation"}
        and any(row[field] is not None and (gates[key][field] is None or gates[key][field] < row[field])
                for field in ("numerator", "denominator"))]
    old_contract = read(old, "calculation-contracts")
    new_contract = read(new, "calculation-contracts")
    attribution = {"operation_owners", "supporting_owners", "ownership_status", "ownership_limitation"}
    criteria["calculations_preserved"] = (baseline["calculation_documentation"] == current["calculation_documentation"]
        and [{k: v for k, v in site.items() if k not in attribution} for site in old_contract["sites"]]
        == [{k: v for k, v in site.items() if k not in attribution} for site in new_contract["sites"]])
    criteria["accepted_content_preserved"] = all(baseline[key] == current[key] for key in
        ("sections", "traceability", "source_coverage_ledger", "feature_associations", "developer_maintenance"))
    expected_legacy = before.get("operation_aliases")
    criteria["legacy_references_preserved"] = ({op["id"] for op in legacy} <= {
        item["previous_id"] for item in after["operation_aliases"]} if expected_legacy is None else
        expected_legacy == after["operation_aliases"] and all(has_anchor(new, row["location"]) for row in expected_legacy))
    def complete_rules(archive):
        return {row["rule_id"] for row in read(archive, "maintenance-journeys")["entries"] if row["structural_path_present"]}
    criteria["lost_maintenance_journeys"] = sorted(complete_rules(old) - complete_rules(new))
    source_checks = []
    for op in ops:
        for block in op["ownership_evidence"]:
            lines = source.read(block["path"]).decode("utf-8-sig").splitlines()
            if not 1 <= block["start"] <= block["end"] <= len(lines):
                source_checks.append(op["id"])
    criteria["invalid_source_bounds"] = source_checks
    criteria["missing_branch_evidence"] = []
    for name, title, statements in fixture.get("branch_evidence", []):
        matches = [op for op in by_member.get(name, []) if re.search(title, op["title"], re.I)]
        evidence = "\n".join("\n".join(source.read(block["path"]).decode("utf-8-sig").splitlines()[
            block["start"] - 1:block["end"]]) for op in matches for block in op["ownership_evidence"]
            if member(block["path"]) == name).casefold()
        missing = [statement for statement in statements if statement.casefold() not in evidence]
        if missing:
            criteria["missing_branch_evidence"].append({"member": name, "operation": title, "missing": missing})
    criteria["diagram_present"] = "application_hierarchy.svg" in new.namelist()
    pairs = [(op["module"], op["title"].casefold()) for op in ops]
    criteria["duplicate_identities"] = len(pairs) - len(set(pairs))
    passed = (all(len(row["matches"]) == 1 for row in criteria["operation_cases"])
        and all(len(ids) == 1 for ids in observed.values())
        and len(components) == len(ref_members) and not criteria["component_reconciliation"]["missing"]
        and not any(criteria[key] for key in ("missing_support", "incorrect_primary", "incorrect_module_pairs",
            "unowned_calculation_members", "gate_regressions", "prior_population_regressions", "invalid_source_bounds",
            "duplicate_identities", "combined_distinct_operations", "combined_dispatch_entries", "lost_maintenance_journeys",
            "missing_branch_evidence"))
        and all(criteria[key] for key in ("calculations_preserved", "accepted_content_preserved",
                                        "legacy_references_preserved", "diagram_present")))
    return {"passed": passed, "checks": criteria, "catalogue_before": legacy, "catalogue_after": ops,
            "executable_responsibilities": components, "superseded_operations": after["operation_aliases"],
            "unmapped_conditional_calls": after["unmapped_conditional_calls"], "ownership_issues": after["ownership_issues"],
            "calculation_contracts": new_contract["modules"], "release_gates": gates}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("baseline", "revised", "source", "fixture", "output"):
        parser.add_argument(key, type=Path)
    parser.add_argument("--calculation-fixture", type=Path, help="Also verify final relationship accuracy and GAP-01 scenarios")
    args = parser.parse_args()
    fixture = json.loads(args.fixture.read_text(encoding="utf-8"))
    with ZipFile(args.baseline) as old, ZipFile(args.revised) as new, ZipFile(args.source) as source:
        report = assess(old, new, source, fixture)
        if args.calculation_fixture:
            report["final_relationship_accuracy"] = final_accuracy(old, new, source, fixture["relationship_accuracy"],
                                                       json.loads(args.calculation_fixture.read_text(encoding="utf-8")))
            report["passed"] = report["passed"] and report["final_relationship_accuracy"]["passed"]
    args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    if not report["passed"]:
        raise SystemExit("One or more ownership, preservation or release checks failed.")


if __name__ == "__main__":
    main()
