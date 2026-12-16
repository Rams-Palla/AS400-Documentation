"""Associate SQL diagnostics with the statement whose status they test."""
import re

from .calculation_control import tokens


STATUS = re.compile(r"\b(?:SQLCODE|SQLSTATE)\b", re.I)
SQL = re.compile(r"^exec\s+sql\s+(\w+)", re.I)
TARGETS = re.compile(r"\b(?:from|join|update|into)\s+(?!:)([\w/$#@.]+)", re.I)
DML_OPERATIONS = {"insert", "update", "delete", "merge"}


def subject(statement):
    if not (match := SQL.match(statement or "")):
        return None
    return match[1].lower(), tuple(dict.fromkeys(m.upper() for m in TARGETS.findall(statement)
                                               if m.casefold() not in {"set", "values", "select"}))


def sql_origin(flow, guard):
    """Return one SQL origin only when every reaching path agrees."""
    found = origins(flow, guard)
    return flow.nodes[found[0]["origin"]["node"]] if len(found) == 1 else None


def _branch_condition(edge, node):
    condition = (node.get("condition") or "").strip()
    if not condition or edge not in {"conditional true", "conditional false"}:
        return None
    return condition if edge == "conditional true" else f"NOT ({condition})"


def _path_conditions(flow, origin):
    """Enumerate source-derived branch constraints since the preceding SQL operation."""
    results, visited_paths = set(), set()

    def walk(node, reverse_conditions, visited):
        key = node["id"], tuple(reverse_conditions), frozenset(visited)
        if key in visited_paths:
            return
        visited_paths.add(key)
        predecessors = flow.prior[node["id"]]
        usable = [(edge, prior) for edge, prior in predecessors
                  if prior["id"] not in visited and prior.get("type") not in {"return", "failure"}]
        if not usable:
            results.add(tuple(reversed(reverse_conditions)))
            return
        advanced = False
        for edge, prior in usable:
            condition = _branch_condition(edge, prior)
            constraints = reverse_conditions + ([condition] if condition else [])
            walk(prior, constraints, visited | {node["id"]})
            advanced = True
        if not advanced:
            results.add(tuple(reversed(reverse_conditions)))

    walk(origin, [], set())
    return sorted(results) or [()]


def origins(flow, guard):
    """Resolve all nearest SQL statements reaching a diagnostic, retaining branch paths."""
    found = {}
    visited = set()

    def walk(node, reverse_conditions, path):
        state = node["id"], tuple(reverse_conditions)
        if state in visited or node["id"] in path:
            return
        visited.add(state)
        predecessors = flow.prior[node["id"]]
        if not predecessors:
            return
        for edge, prior in predecessors:
            if prior.get("type") in {"return", "failure"}:
                continue
            condition = _branch_condition(edge, prior)
            conditions = reverse_conditions + ([condition] if condition else [])
            if subject(prior.get("statement")):
                found.setdefault(prior["id"], {"node": prior, "conditions": set()})["conditions"].add(
                    tuple(reversed(conditions)))
            elif STATUS.search(prior.get("condition") or ""):
                # A preceding SQLCODE/SQLSTATE check reaches this diagnostic only on
                # its non-handled edge. Its condition is part of the path proof.
                if edge == "conditional false":
                    walk(prior, conditions, path | {node["id"]})
            else:
                walk(prior, conditions, path | {node["id"]})

    walk(guard, [], set())
    result = []
    for record in found.values():
        origin = record["node"]
        operation, targets = subject(origin["statement"])
        source = origin.get("source")
        if not source:
            continue
        paths = _path_conditions(flow, origin)
        common = set(paths[0]).intersection(*(set(path) for path in paths[1:])) if paths else set()
        variants = [list(path) for path in paths]
        guard_paths = sorted(record["conditions"])
        result.append({"origin": {"node": origin["id"], "operation": operation, "targets": list(targets),
                                  "path": source["path"], "line": source["line"], "end": source["end"],
                                  "path_conditions": [condition for condition in paths[0] if condition in common] if paths else [],
                                  "path_condition_paths": variants},
                       "diagnostic_path_conditions": [list(path) for path in guard_paths]})
    return result


def association_status(unresolved, cross_associated):
    """A full PASS requires complete origins and no contradictory outcome links."""
    if cross_associated:
        return "FAIL"
    if unresolved:
        return "QUALIFIED"
    return "PASS"


def context(flow, guard):
    origin = sql_origin(flow, guard)
    if not origin or not origin["source"]:
        return None
    operation, targets = subject(origin["statement"])
    return {"node": origin["id"], "operation": operation, "targets": list(targets),
            "path": origin["source"]["path"], "line": origin["source"]["line"], "end": origin["source"]["end"]}


def contains_predicate(authored, condition):
    phrase, check = tokens(authored), tokens(condition)
    return bool(check) and any(phrase[i:i + len(check)] == check for i in range(len(phrase) - len(check) + 1))


def condition_label(condition, origin):
    name = origin["operation"].upper()
    if origin["targets"]:
        name += " " + ", ".join(origin["targets"])
    variants = origin.get("path_condition_paths", [])
    if len(variants) > 1 and not origin.get("path_conditions"):
        path = " or ".join("(" + " and ".join(variant) + ")" for variant in variants if variant)
    else:
        path = " and ".join(origin.get("path_conditions", []))
    prefix = f"when {path}, " if path else ""
    return f"{prefix}{condition} after {name}"


def diagnostic_arm(flow, guard):
    arm = []
    for node in flow.arm(guard):
        sql = subject(node["statement"])
        if sql and sql[0] not in {"rollback", "commit"}:
            break
        arm.append(node)
    return arm


def candidates(decision, flows, refs, action_matches, in_range):
    wording = decision["condition"]
    operation_names = set(re.findall(r"\b(?:select|insert|update|delete|merge|commit|rollback)\b", wording.lower()))
    all_writes = bool(re.search(r"\b(?:any|all)\s+DML\b", wording, re.I))
    if re.search(r"\bDML\b", wording, re.I):
        operation_names.update(DML_OPERATIONS)
    known_targets = {target for flow in flows for node in flow.nodes.values()
                     if (sql := subject(node["statement"])) for target in sql[1]}
    def named(text):
        words = set(re.findall(r"[\w$#@.]+", text.upper()))
        return known_targets & words

    targets = named(wording) or named(decision.get("title_context", ""))
    candidates_by_location = {}
    for flow in flows:
        for guard in flow.nodes.values():
            check = guard.get("condition") or ""
            if not STATUS.search(check) or not contains_predicate(wording, check):
                continue
            for resolved in origins(flow, guard):
                scope = resolved["origin"]
                if operation_names and scope["operation"] not in operation_names:
                    continue
                if targets and not targets.intersection(scope["targets"]):
                    continue
                origin = flow.nodes[scope["node"]]
                nearby = guard["source"] and (targets or operation_names) and any(
                    r["path"] == guard["source"]["path"] and 0 < guard["source"]["line"] - r["end"] <= 2 for r in refs)
                whole_write_scope = all_writes and scope["operation"] in DML_OPERATIONS and any(
                    r["path"] == scope["path"] for r in refs)
                if not (in_range(guard, refs) or in_range(origin, refs) or nearby or whole_write_scope):
                    continue
                arm = diagnostic_arm(flow, guard)
                if action_matches(decision["action"], arm):
                    location = scope["path"], scope["line"], guard["source"]["line"], check, tuple(scope["path_conditions"])
                    candidates_by_location.setdefault(location, (flow, guard, arm, scope))
    return [candidates_by_location[key] for key in sorted(candidates_by_location)]
