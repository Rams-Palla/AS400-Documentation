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
    """Walk back through the false arms of an SQL diagnostic chain only."""
    seen = set()
    node = guard
    while node["id"] not in seen:
        seen.add(node["id"])
        predecessors = flow.prior[node["id"]]
        if len(predecessors) != 1:
            return None
        edge, predecessor = predecessors[0]
        if edge in {"sequential", "invocation", "transaction completion"} and subject(predecessor["statement"]):
            return predecessor
        if edge != "conditional false" or not STATUS.search(predecessor.get("condition") or ""):
            return None
        node = predecessor
    return None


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
    return f"{condition} after {name}"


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
            scope = context(flow, guard)
            if not scope or operation_names and scope["operation"] not in operation_names:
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
                location = scope["path"], scope["line"], guard["source"]["line"], check
                candidates_by_location.setdefault(location, (flow, guard, arm, scope))
    return [candidates_by_location[key] for key in sorted(candidates_by_location)]
