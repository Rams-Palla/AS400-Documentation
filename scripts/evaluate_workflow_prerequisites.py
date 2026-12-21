"""Compare the published caller-check contract and preserved artifacts with the CLMAPP baseline."""
import argparse
import json
import re
from pathlib import Path
from zipfile import ZipFile

from app.workflow_prerequisites import validate_publication
from scripts.evaluate_operation_ownership import read


FINANCIAL = {"RA", "PQ", "PI", "PV", "RC"}
APPROVAL = {"RA", "PQ"}
ACTIONS = FINANCIAL | {"AS", "RG", "NT", "DO", "DC", "CL", "RO"}


def caller_errors(workflows):
    errors = []
    actions = []
    for workflow in workflows:
        records = {r["kind"]: r for r in workflow["preconditions"] if r.get("kind") in {"authorization", "claim"}}
        if not records:
            continue
        auth, claim = records.get("authorization", {}), records.get("claim", {})
        code = auth.get("action")
        actions.append(code)
        expected_auth = (True, code in FINANCIAL, code in APPROVAL)
        actual_auth = tuple(auth.get(k) for k in ("active_actor_required", "financial_required", "additional_approval_applicable"))
        expected_state = {"RG": (None, None, None), "RO": ("closed", "NOTCLOSED", "C")}.get(code, ("open", "NOTOPEN", "O"))
        expected_claim = (code, code != "RG", code != "RG", code != "RG", *expected_state)
        actual_claim = tuple(claim.get(k) for k in (
            "action", "applies", "existence_required", "version_match_required", "required_state", "state_result",
            "required_state_value"))
        caller_path, caller_line = auth.get("caller_path"), auth.get("caller_line")
        if (actual_auth != expected_auth or auth.get("canonical_source", {}).get("line") != 54
                or auth.get("canonical_source", {}).get("path") != caller_path or caller_line != 54
                or not auth.get("target_path") or auth.get("relationship_role") != "authorization dependency"
                or not any(ref.get("path") == caller_path and ref.get("line") == caller_line
                           for ref in auth.get("sources", []))):
            errors.append(f"{workflow['title']}: incorrect authorization checks")
        if actual_claim != expected_claim or not {55, 56, 57, 59, 60, 61} <= {s["line"] for s in claim.get("sources", [])}:
            errors.append(f"{workflow['title']}: incorrect caller claim checks")
    if len(actions) != len(ACTIONS) or set(actions) != ACTIONS:
        errors.append("Dispatched action coverage")
    return errors


def invocation_errors(workflow):
    context = workflow.get("invocation_context") or {}
    direct, submission, scheduler = (context.get(key, {}) for key in ("direct", "submission", "scheduler"))
    if (direct.get("command") != "CALL PGM(CLMSYN/CLMNIGHT)" or direct.get("mode") != "synchronous"
            or submission.get("mode") != "asynchronous" or submission.get("queue") != "QGPL/QBATCH"
            or {s["line"] for s in submission.get("sources", [])} != {2, 3}
            or not any(s["path"].endswith("/operations/RUNBOOK.md") and s["line"] == 15 for s in direct.get("sources", []))
            or scheduler.get("implemented") is not False or scheduler.get("runtime_configuration_verified") is not False
            or workflow["preconditions"]):
        return ["CLMNIGHT invocation paths, timing, or prerequisite classification"]
    return []


def compare(baseline, revised):
    before, after = (read(z, "workflow-contracts")["workflows"] for z in (baseline, revised))
    report = read(revised, "workflow-prerequisite-validation")
    site = read(revised, "site-model")
    documented = {row["path"]: row["source"] for row in site["files"]}
    source_lines = {row["path"]: {int(line) for line in re.findall(
        rb'id="L(\d+)"', revised.read(row["source"]))} for row in site["files"]
        if row.get("source") in revised.namelist()}
    projection = {"preconditions": {w["id"]: [r for r in w["preconditions"] if r.get("kind") in {"authorization", "claim"}]
                                    for w in after},
                  "shared": {w["id"]: w["shared_preconditions"] for w in after if w["shared_preconditions"]},
                  "invocation": {w["id"]: w["invocation_context"] for w in after if w["invocation_context"]}}
    projection["preconditions"] = {k: rows for k, rows in projection["preconditions"].items() if rows}
    projection["recognition"] = report.get("recognition", {"status": "NOT OBSERVED", "counts": {
        "source_discovered": 0, "recognized": 0, "partially_recognized": 0, "unresolved": 0}, "records": []})
    html_result = validate_publication(projection, after, site["functional_workflows"],
                                       {p: revised.read(p) if p.endswith(".html") and p.startswith("workflow_") else b""
                                        for p in revised.namelist()},
                                       lambda path, line: f"{documented[path]}#L{line}"
                                       if line in source_lines.get(path, set()) and documented.get(path) else None,
                                       source_lines=source_lines)
    errors = caller_errors(after) + html_result["errors"]
    orchestration = [d for w in after for d in w["shared_preconditions"] if "claim_control" in d]
    auth = [d for w in after for d in w["shared_preconditions"] if "financial_actions" in d]
    if (len(orchestration) != 1 or not {46, 50, 52, 54, 55, 64} <= {s["line"] for s in orchestration[0]["sources"]}
            or len(auth) != 1 or set(auth[0]["financial_actions"]) != FINANCIAL
            or set(auth[0]["additional_approval_actions"]) != APPROVAL):
        errors.append("Shared orchestration and Authorize Action source coverage")
    batch = next(w for w in after if w["path"].endswith("/CLMNIGHT.CLLE"))
    errors += invocation_errors(batch)
    counts = report["counts"]
    established_counts = {"workflows": 30, "narratives": 30, "diagrams": 48, "nodes": 770, "transitions": 933,
                          "caller_authorization": 12, "caller_claim_checks": 11, "caller_claim_exceptions": 1,
                          "invocation_contexts": 1}
    recognition_counts = {key: counts.get(key) for key in (
        "prerequisite_relationships", "prerequisites_recognized", "prerequisites_partially_recognized",
        "prerequisites_unresolved")}
    recognition_is_consistent = (
        all(isinstance(value, int) and value >= 0 for value in recognition_counts.values())
        and recognition_counts["prerequisite_relationships"] == sum(
            recognition_counts[key] for key in ("prerequisites_recognized", "prerequisites_partially_recognized",
                                                 "prerequisites_unresolved")))
    if (report["status"] != "PASS" or any(counts.get(key) != value for key, value in established_counts.items())
            or not recognition_is_consistent or html_result != report):
        errors.append("Dedicated prerequisite validation report")
    graphs = ("graph", "dispatch", "transaction", "path", "operation", "module")
    old_by_id = {w["id"]: w for w in before}
    if old_by_id.keys() != {w["id"] for w in after} or any(
            any(w[field] != old_by_id[w["id"]][field] for field in graphs) for w in after):
        errors.append("Workflow graph or relationship changed")
    def relationship_signature(row):
        caller_path = row.get("caller_path", row.get("caller"))
        caller_line = row.get("caller_line", row.get("line"))
        target_path = row.get("target_path", row.get("path"))
        condition = row.get("condition")
        return (caller_path, caller_line, target_path, condition,
                row.get("condition_path", caller_path if condition else None), row.get("condition_line"),
                row.get("relationship_role", row.get("role")), row.get("basis"))
    if old_by_id.keys() == {w["id"] for w in after} and any(
            sorted(relationship_signature(item) for item in w.get("prerequisites", [])) !=
            sorted(relationship_signature(item) for item in old_by_id[w["id"]].get("prerequisites", []))
            for w in after):
        errors.append("Prerequisite relationship caller/target semantics changed")
    for w in after:
        prior = old_by_id.get(w["id"], {}).get("narrative", {})
        if any(w["narrative"].get(k) != prior.get(k) for k in ("stages", "outcomes", "transactions", "graph_sha256")):
            errors.append(f"{w['title']}: accepted functional narrative changed outside prerequisite and trigger")
    diagrams = {p for p in baseline.namelist() if p.startswith("workflow_") and p.endswith((".dot", ".svg"))}
    if len(diagrams) != 96 or any(p not in revised.namelist() or baseline.read(p) != revised.read(p) for p in diagrams):
        errors.append("Workflow diagram assets changed")
    for name in ("calculation-contracts.json", "operation-ownership.json"):
        if baseline.read(name) != revised.read(name):
            errors.append(f"{name} changed")
    old_doc, new_doc = (read(z, "documentation") for z in (baseline, revised))
    preserved = ("sections", "traceability", "canonical_operations", "calculation_documentation", "source_coverage_ledger",
                 "edges", "developer_maintenance")
    if any(old_doc[k] != new_doc[k] for k in preserved):
        errors.append("Accepted semantic, dependency, source, or maintenance evidence changed")
    release = read(revised, "release-quality")
    gates = release["gate_results"]
    prior_gates = read(baseline, "release-quality")["gate_results"]
    if (len(gates) != 15 or gates.keys() != prior_gates.keys() or release["blocking_deficiencies"]
            or any(g["status"] != "PASS" or g["target"] != prior_gates[k]["target"] for k, g in gates.items())
            or any(gates[k] != prior_gates[k] for k in (
                "documentation_coverage", "program_responsibilities", "critical_candidate_responsibilities",
                "material_blocks", "critical_material_blocks", "program_rule_direct_evidence", "critical_rule_evidence",
                "critical_rule_maintenance_journeys"))):
        errors.append("Global release gate regression")
    before_after = [{"title": w["title"], "before_canonical_relationships": len(old_by_id[w["id"]]["prerequisites"]),
                      "before_narrative_prerequisites": len(old_by_id[w["id"]]["narrative"]["prerequisites"]),
                      "after_canonical_preconditions": len(w["preconditions"]),
                      "after_narrative_preconditions": len(w["narrative"]["prerequisites"])}
                    for w in after if w["preconditions"] or w["invocation_context"]]
    return {"passed": not errors, "errors": errors, "counts": report["counts"], "before_after": before_after, "release_gates": gates}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for argument in ("baseline", "revised", "output"):
        parser.add_argument(argument, type=Path)
    args = parser.parse_args()
    with ZipFile(args.baseline) as baseline, ZipFile(args.revised) as revised:
        result = compare(baseline, revised)
    args.output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    if not result["passed"]:
        raise SystemExit("Workflow prerequisite regression checks failed.")


if __name__ == "__main__":
    main()
