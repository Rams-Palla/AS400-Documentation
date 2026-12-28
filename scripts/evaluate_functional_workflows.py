"""Verify packaged workflow paths against independent benchmark choices and source anchors."""
import argparse
from collections import defaultdict, deque
import json
from pathlib import Path
from zipfile import ZipFile

from app.functional_workflows import graph_issues
from scripts.evaluate_operation_ownership import catalogue, has_anchor, read


def walk(graph, choices):
    nodes = {row["id"]: row for row in graph["nodes"]}
    outgoing = defaultdict(list)
    for edge in graph["transitions"]:
        outgoing[edge["source"]].append(edge)
    selected = {int(line): deque(values) for line, values in choices.items()}
    trace, current = [], graph["entry"]
    for _ in range(220):
        node = nodes[current]
        trace.append(node)
        if current == graph["exit"]:
            break
        edges = outgoing[current]
        line = (node["source"] or {}).get("line")
        if len(edges) > 1:
            choice = selected[line].popleft() if line in selected and selected[line] else None
            alternatives = [edge for edge in edges if edge["type"] != "exception"]
            match = [edge for edge in edges if edge["label"] == choice] if choice else [
                edge for edge in alternatives if edge["label"] == "False"] or alternatives[:1]
            if len(match) != 1:
                raise ValueError(f"No unambiguous transition for source line {line} and choice {choice!r}.")
            edge, = match
        else:
            edge, = edges
        current = edge["target"]
    return trace, not any(selected.values()) and trace[-1]["id"] == graph["exit"]


def path_check(case, workflow):
    try:
        trace, finished = walk(workflow["graph"], case.get("choices", {}))
    except (KeyError, ValueError, TypeError) as exc:
        return {"name": case["name"], "workflow": case["title"], "passed": False, "error": str(exc)}
    statements = "\n".join(row["statement"] or "" for row in trace).casefold()
    previous, found = 0, []
    for requirement in case["ordered"]:
        offset = statements.find(requirement.casefold(), previous)
        found.append(offset >= 0)
        if offset >= 0:
            previous = offset + (0 if case.get("same_statement") else len(requirement))
    forbidden = [text for text in case.get("forbidden", []) if text.casefold() in statements]
    missing_lines = sorted(set(case.get("required_lines", [])) - {row["source"]["line"] for row in trace if row["source"]})
    return {"name": case["name"], "workflow": case["title"], "passed": finished and all(found) and not forbidden and not missing_lines,
            "terminated": finished, "missing_or_out_of_order": [case["ordered"][i] for i, ok in enumerate(found) if not ok],
            "unexpected_statements": forbidden, "missing_source_lines": missing_lines,
            "path": [{"line": row["source"]["line"], "statement": row["statement"]}
                                                           for row in trace if row["source"]]}


def evaluate(baseline, revised, source, fixture):
    contract = read(revised, "workflow-contracts")
    operations = catalogue(read(revised, "operation-ownership"))
    modules = read(revised, "site-model")["modules"]
    published = {row["title"]: row for row in contract["workflows"]}
    workflows = {row["id"]: row for row in contract["workflows"]}
    cases = [path_check(case, published.get(case["title"], {})) for case in fixture["paths"]]
    transaction_checks = []
    for title in fixture["caller_owned"]:
        row = published[title]
        transaction_checks.append({"workflow": title, "caller_owned": True, "passed": not row["transaction"]["local"] and
            len(row["transaction"]["caller"]) == 1 and all(workflows[link["workflow"]]["transaction"]["local"] and any(
                entry["caller"] == link["path"] and entry["line"] == link["line"] for entry in row["dispatch"])
                for link in row["transaction"]["caller"])})
    for title in fixture["local_transactions"]:
        row = published[title]
        transaction_checks.append({"workflow": title, "caller_owned": False, "passed":
            {activity["type"] for activity in row["transaction"]["local"]} == {"commit", "rollback"} and
            all(activity["path"] == row["path"] for activity in row["transaction"]["local"])})
    structural = []
    files = {row["path"]: row for row in read(revised, "site-model")["files"]}
    for row in workflows.values():
        if not row["graph"]:
            structural.append({"workflow": row["id"], "problem": row["limitations"]})
            continue
        for problem in graph_issues(row["graph"]):
            structural.append({"workflow": row["id"], "problem": problem})
        for node in row["graph"]["nodes"]:
            if not has_anchor(revised, f'{row["page"]}#{node["id"]}'):
                structural.append({"workflow": row["id"], "problem": f'Missing step anchor {node["id"]}'})
            if ref := node["source"]:
                lines = source.read(ref["path"]).decode("utf-8-sig").splitlines()
                if not 1 <= ref["line"] <= ref["end"] <= len(lines) or not has_anchor(revised, f'{files[ref["path"]]["source"]}#L{ref["line"]}'):
                    structural.append({"workflow": row["id"], "problem": f'Invalid source range {ref}'})
            for call in node.get("invocations", []):
                if call["workflow"] and (call["workflow"] not in workflows or workflows[call["workflow"]]["path"] != call["target"]):
                    structural.append({"workflow": row["id"], "problem": f'Incorrect invocation target {call}'})
    for op in operations:
        for ident in op["workflow_ids"]:
            if workflows[ident]["operation"] != op["id"]:
                structural.append({"workflow": ident, "problem": "Incorrect canonical operation association."})
        for dispatch in [row for row in op["dispatch"] if row["caller"] != row["target"]]:
            caller_flow = next((row for row in workflows.values() if row["path"] == dispatch["caller"] and not row["operation"]), None)
            if not caller_flow or not any(item["line"] == dispatch["line"] and item["target"] == dispatch["target"]
                    and item["workflow"] in op["workflow_ids"] for node in caller_flow["graph"]["nodes"] for item in node.get("invocations", [])):
                structural.append({"operation": op["id"], "problem": f'Dispatch does not link to the correct workflow {dispatch}'})
    independent = published[fixture["independent_queries"]]["graph"]
    independent_pass = all(edge["source"] == independent["entry"] and edge["type"] == "independent query"
                           or edge["target"] == independent["exit"] and edge["type"] == "return" for edge in independent["transitions"])
    all_modules = {row["id"] for row in modules} == {row["id"] for row in contract["modules"]
                                                     if row["workflow_ids"] and row["status"] == "evidence qualified"}
    all_operations = {row["id"] for row in operations} == {row["id"] for row in contract["operations"] if row["status"] == "evidence qualified"}
    old_document = read(baseline, "documentation")
    new_document = read(revised, "documentation")
    preserved = all(old_document[key] == new_document[key] for key in
                    ("sections", "traceability", "calculation_documentation", "canonical_operations", "source_coverage_ledger"))
    old_gates = read(baseline, "release-quality")["gate_results"]
    gates = read(revised, "release-quality")["gate_results"]
    regressions = [key for key, item in old_gates.items() if item["status"] == "PASS" and gates[key]["status"] != "PASS"]
    diagram_count = sum(name.startswith("workflow_") and name.endswith(".svg") for name in revised.namelist())
    old_modules = read(baseline, "site-model")["modules"]
    previous_contracts = {row["id"]: row["status"] for row in read(baseline, "output-contract-completeness")["contracts"]}
    before_after = {"module_workflows_before": sum(previous_contracts.get(row["id"] + ":workflow") == "evidence qualified"
                                                   for row in old_modules),
                    "module_workflows_after": sum(row["status"] == "evidence qualified" for row in contract["modules"]),
                    "operation_workflows_before": sum(bool(row["workflows"]) for row in catalogue(read(baseline, "operation-ownership"))),
                    "operation_workflows_after": sum(bool(row["workflow_ids"]) for row in operations)}
    passed = not structural and all_modules and all_operations and preserved and not regressions and independent_pass and diagram_count > 0 and all(
        row["passed"] for row in [*cases, *transaction_checks]) and all(published[name]["graph"] for name in fixture["other_operations"])
    return {"passed": passed, "path_cases": cases, "transaction_cases": transaction_checks,
            "structural_issues": structural, "all_modules_assessed": all_modules, "all_operations_assessed": all_operations,
            "independent_sql_queries": independent_pass, "accepted_semantics_preserved": preserved,
            "global_gate_regressions": regressions, "workflow_count": len(workflows), "diagram_count": diagram_count,
            "before_after": before_after,
            "module_contracts": contract["modules"], "operation_contracts": contract["operations"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("baseline", "revised", "source", "fixture", "output"):
        parser.add_argument(key, type=Path)
    args = parser.parse_args()
    with ZipFile(args.baseline) as baseline, ZipFile(args.revised) as revised, ZipFile(args.source) as source:
        result = evaluate(baseline, revised, source, json.loads(args.fixture.read_text(encoding="utf-8")))
    args.output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    if not result["passed"]:
        raise SystemExit("One or more functional workflow checks failed.")


if __name__ == "__main__":
    main()
