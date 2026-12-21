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
    analysis = origins(flow, guard)
    found = analysis["origins"]
    return flow.nodes[found[0]["origin"]["node"]] if analysis["coverage"]["complete"] and len(found) == 1 else None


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
    """Find reaching SQL definitions on every graph path to a diagnostic.

    The finite worklist state is the current node, its latest SQL operation, and
    the source-derived branch predicates. Revisiting an identical state closes a
    cycle; hitting the exploration bound or a source-less SQL operation is
    reported as unresolved. Paths ending before the diagnostic are counted
    separately and never treated as missing diagnostic origins.
    """
    maximum_states = 20000
    roots = [node for node in flow.nodes.values() if not flow.prior[node["id"]]]
    # State: current node, latest SQL node, predicates on this route, predicates
    # at the latest SQL definition. Predicate sets make loop exploration finite.
    pending = []
    parent = {}
    for node in roots:
        state = (node["id"], None, frozenset(), frozenset())
        if state not in parent:
            parent[state] = None
            pending.append(state)

    def source_path(state):
        chain = []
        while state is not None:
            chain.append(state[0])
            state = parent.get(state)
        return list(reversed(chain))

    visited, reaching, terminals, unresolved = set(), {}, {}, []
    cycle_edges = 0
    paths_examined = 0
    while pending:
        state = pending.pop(0)
        if state in visited:
            continue
        visited.add(state)
        paths_examined += 1
        node_id, latest_sql, conditions, origin_conditions = state
        node = flow.nodes[node_id]
        if operation := subject(node.get("statement")):
            latest_sql, origin_conditions = node_id, conditions
        if node_id == guard["id"]:
            reaching[state] = (latest_sql, conditions, origin_conditions, source_path(state))
            continue
        successors = flow.next[node_id]
        if not successors:
            terminals[state] = (latest_sql, conditions, source_path(state))
            continue
        for edge, following in successors:
            predicate = _branch_condition(edge, node)
            next_conditions = conditions | ({predicate} if predicate else set())
            next_state = (following["id"], latest_sql, frozenset(next_conditions), origin_conditions)
            if next_state in visited:
                cycle_edges += 1
                continue
            if next_state not in parent:
                if len(parent) >= maximum_states:
                    unresolved.append({"reason": "Path-state exploration bound reached.",
                                       "path_nodes": source_path(state), "target": following["id"]})
                    pending.clear()
                    break
                parent[next_state] = state
                pending.append(next_state)

    if not roots:
        unresolved.append({"reason": "The workflow graph has no entry node.", "path_nodes": []})
    by_origin, no_origin, unresolved_paths = {}, [], list(unresolved)
    paths_with_origin = 0
    for state, (origin_id, conditions, origin_conditions, nodes) in reaching.items():
        path_sources = [flow.nodes[ident].get("source") for ident in nodes]
        coordinates = [{"path": source["path"], "line": source["line"], "end": source["end"]}
                       for source in path_sources if source]
        path_record = {"path_conditions": sorted(conditions), "path": coordinates}
        if origin_id is None:
            no_origin.append(path_record)
            continue
        origin = flow.nodes[origin_id]
        parsed = subject(origin.get("statement"))
        source = origin.get("source")
        if not parsed or not source:
            unresolved_paths.append({"reason": "A reaching SQL operation lacks a parsed subject or source coordinate.",
                                     "path_conditions": sorted(conditions), "path": coordinates})
            continue
        paths_with_origin += 1
        operation, targets = parsed
        record = by_origin.setdefault(origin_id, {"origin": {
            "node": origin_id, "operation": operation, "targets": list(targets),
            "path": source["path"], "line": source["line"], "end": source["end"],
            "path_conditions": [], "path_condition_paths": []},
            "diagnostic_path_conditions": [], "reaching_paths": []})
        origin_path = sorted(origin_conditions)
        if origin_path not in record["origin"]["path_condition_paths"]:
            record["origin"]["path_condition_paths"].append(origin_path)
        if sorted(conditions) not in record["diagnostic_path_conditions"]:
            record["diagnostic_path_conditions"].append(sorted(conditions))
        record["reaching_paths"].append(path_record)

    result = []
    for record in by_origin.values():
        variants = record["origin"]["path_condition_paths"]
        common = set(variants[0]).intersection(*(set(path) for path in variants[1:])) if variants else set()
        record["origin"]["path_conditions"] = sorted(common)
        record["origin"]["path_condition_paths"] = sorted(variants)
        record["diagnostic_path_conditions"] = sorted(record["diagnostic_path_conditions"])
        result.append(record)
    result.sort(key=lambda row: (row["origin"]["path"], row["origin"]["line"], row["origin"]["node"]))
    complete = bool(reaching) and not no_origin and not unresolved_paths
    return {"origins": result, "coverage": {
        "complete": complete, "paths_examined": paths_examined,
        "reaching_path_states": len(reaching), "paths_with_origin": paths_with_origin,
        "paths_without_origin": no_origin, "unresolved_paths": unresolved_paths,
        "excluded_terminating_paths": [{"path_conditions": sorted(conditions), "path": [
            {"path": flow.nodes[ident]["source"]["path"], "line": flow.nodes[ident]["source"]["line"],
             "end": flow.nodes[ident]["source"]["end"]}
            for ident in nodes if flow.nodes[ident].get("source")]} for _, (origin, conditions, nodes) in terminals.items()],
        "cycle_edges_examined": cycle_edges}}


def association_status(unresolved, cross_associated, complete_coverage=True):
    """A full PASS requires complete origins and no contradictory outcome links."""
    if cross_associated:
        return "FAIL"
    if unresolved or not complete_coverage:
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
            analysis = origins(flow, guard)
            for resolved in analysis["origins"]:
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
