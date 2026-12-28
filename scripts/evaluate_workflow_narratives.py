"""Audit final functional narratives against the saved workflow graph and benchmark outcomes."""
import argparse
import json
import re
from pathlib import Path
from zipfile import ZipFile

from app.store import digest, encode
from app.workflow_narratives import asserted_outcome_text, numbered_steps, validate_narrative
from scripts.evaluate_operation_ownership import read


def narrative_text(note, field):
    if field == "trigger":
        return note[field]
    return " ".join(value for row in note[field] for key, value in row.items()
                    if key in {"text", "entry", "outcome", "title", "owner", "kind"} and isinstance(value, str))


def assess(old, new, fixture):
    before, after = (read(archive, "workflow-contracts") for archive in (old, new))
    old_workflows = {row["id"]: row for row in before["workflows"]}
    workflows = {row["id"]: row for row in after["workflows"]}
    checked, regressions = [], []
    for key, workflow in workflows.items():
        note = workflow.get("narrative")
        errors = []
        if not note:
            errors.append("The applicable workflow has no accepted narrative.")
        else:
            lookup = {node["id"]: number for number, node in numbered_steps(workflow).items()}
            try:
                proposed = {**note, **{group: [{**row, "steps": [lookup[ident] for ident in row["steps"]]}
                            for row in note[group]] for group in ("stages", "prerequisites", "outcomes", "transactions")}}
                errors.extend(validate_narrative(workflow, proposed))
            except KeyError:
                errors.append("Narrative cites a step outside its workflow.")
            if digest(encode(workflow["graph"])) != note["graph_sha256"]:
                errors.append("Narrative is bound to a different graph.")
            page = new.read(workflow["page"])
            if b"Functional Processing Workflow" not in page or b"Processing steps and source evidence" not in page:
                errors.append("The functional section or its detailed technical view is absent.")
            for field, patterns in fixture.get(workflow["title"], {}).items():
                if field == "forbidden":
                    for section, forbidden in patterns.items():
                        errors.extend(f"Unsupported benchmark {section} explanation: {pattern}." for pattern in forbidden
                                      if any(re.search(pattern, text, re.I) for text in
                                             ([note[section]] if section == "trigger" else [asserted_outcome_text(row["text"])
                                                                                           for row in note[section]])))
                    continue
                for pattern in patterns:
                    if not re.search(pattern, narrative_text(note, field), re.I):
                        errors.append(f"Expected benchmark {field} explanation missing: {pattern}.")
        if not note or errors:
            checked.append({"workflow": workflow["title"], "accepted": bool(note), "errors": errors})
        def relationship_signature(item):
            caller = item.get("caller_path", item.get("caller"))
            line = item.get("caller_line", item.get("line"))
            target = item.get("target_path", item.get("path"))
            condition = item.get("condition")
            return (caller, line, target, condition,
                    item.get("condition_path", caller if condition else None), item.get("condition_line"),
                    item.get("relationship_role", item.get("role")), item.get("basis"))
        relation_changed = (key not in old_workflows or
            sorted((relationship_signature(row) for row in workflow["prerequisites"]), key=str) !=
            sorted((relationship_signature(row) for row in old_workflows[key]["prerequisites"]), key=str))
        if key not in old_workflows or relation_changed or any(workflow[field] != old_workflows[key][field] for field in
                ("path", "operation", "module", "graph", "dispatch", "transaction")):
            regressions.append(key)
    if old_workflows.keys() != workflows.keys():
        regressions.append("Changed workflow identities.")
    diagram_paths = [path for path in old.namelist() if path.startswith("workflow_") and path.endswith((".dot", ".svg"))]
    diagrams_preserved = all(path in new.namelist() and old.read(path) == new.read(path) for path in diagram_paths)
    baseline, revised = (read(archive, "documentation") for archive in (old, new))
    semantic_fields = ("sections", "traceability", "calculation_documentation", "canonical_operations", "source_coverage_ledger")
    semantics_preserved = all(baseline[key] == revised[key] for key in semantic_fields)
    gates = read(new, "release-quality")["gate_results"]
    prior_gates = read(old, "release-quality")["gate_results"]
    gate_regressions = [key for key, row in prior_gates.items() if row["status"] == "PASS" and gates[key]["status"] != "PASS"]
    accepted = sum(bool(row.get("narrative")) for row in workflows.values())
    return {"passed": not checked and not regressions and diagrams_preserved and semantics_preserved and not gate_regressions,
            "applicable_workflows": len(workflows), "qualified_narratives": accepted, "issues": checked,
            "control_graph_regressions": regressions, "diagrams_preserved": diagrams_preserved,
            "accepted_semantics_preserved": semantics_preserved, "gate_regressions": gate_regressions,
            "release_gates": gates}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("baseline", "revised", "fixture", "output"):
        parser.add_argument(key, type=Path)
    args = parser.parse_args()
    with ZipFile(args.baseline) as old, ZipFile(args.revised) as new:
        result = assess(old, new, json.loads(args.fixture.read_text(encoding="utf-8")))
    args.output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    if not result["passed"]:
        raise SystemExit("One or more functional workflow narrative checks failed.")


if __name__ == "__main__":
    main()
