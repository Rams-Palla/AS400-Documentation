"""Correlate IBM i source relationships without relying on application identifiers."""
import re
from collections import deque
from pathlib import PurePosixPath

from .calculation_control import boolean_shape, tokens
from .workflow_prerequisites import possible

DDS_KEY = re.compile(r"\b(C[AF])(\d\d)\(\s*(\d\d)\b", re.I)
INDICATOR = re.compile(r"\*IN(\d\d)\b", re.I)


def linked(document, path):
    return {e["resolved"] for e in document["edges"] if e["path"] == path and e.get("resolved")}


def keyed_iteration(flow, path, declaration, sources):
    """Prove positioning, initial read, loop body, repeated read and EOF exit."""
    nodes = flow.nodes.values()
    reads = re.compile(r"^(setll|reade)\s+(\([^)]*\))\s+([\w$#@]+)$", re.I)
    for position in nodes:
        start = reads.match(position["statement"] or "")
        if not start or start[1].lower() != "setll":
            continue
        operand, file = start[2], start[3]
        if PurePosixPath(declaration).stem.casefold() != file.casefold():
            continue
        declared = next((n for n, text in sources.get(path, {}).items()
                         if re.match(rf"^\s*dcl-f\s+{re.escape(file)}\b.*\bkeyed\b", text, re.I)), None)
        keys = [(n, m[1]) for n, text in sources.get(declaration, {}).items()
                if (m := re.match(r"^.{5}A\s+K\s+([\w$#@]+)\s*$", text, re.I))]
        if not declared or not keys:
            continue
        successor = flow.next[position["id"]]
        if len(successor) != 1:
            continue
        first = successor[0][1]
        pattern = f"reade {operand} {file}".casefold()
        if (first["statement"] or "").casefold() != pattern or len(flow.next[first["id"]]) != 1:
            continue
        loop = flow.next[first["id"]][0][1]
        if (loop.get("condition") or "").casefold().replace(" ", "") != f"not%eof({file})".casefold():
            continue
        body = flow.path(loop, "loop continuation")
        exit_path = flow.path(loop, "loop exit")
        if not body or not exit_path or not any((n["statement"] or "").casefold() == pattern for n in body):
            continue
        if not any(n["id"] == loop["id"] for _, n in flow.next[body[-1]["id"]]):
            continue
        output = [n["statement"] for n in body if re.match(r"^(?:write|call|exfmt|update)\b", n["statement"] or "", re.I)]
        if output:
            return {"workflow": flow.ident, "position": position["id"], "loop": loop["id"], "file": file,
                    "operand": operand, "keys": [key for _, key in keys],
                    "declarations": [{"path": path, "line": declared}, *({"path": declaration, "line": n} for n, _ in keys)],
                    "body": [n["id"] for n in body], "output": output,
                    "exit": [n["id"] for n in exit_path], "initial_read": first["id"]}
    return None


def insert_bindings(snapshot):
    """Extract host names only, leaving protected SQL payloads out of the catalog."""
    if snapshot is None:
        return {}
    from .functional_workflows import UnsupportedFlow, source_statements

    bindings = {}
    for path in snapshot.index():
        kind = snapshot.paths[path]["kind"]
        if kind not in {"RPG", "RPGLE", "SQLRPGLE", "COBOL"}:
            continue
        try:
            statements = source_statements(snapshot.lines(path), kind)
        except UnsupportedFlow:
            continue
        for statement in statements:
            if re.match(r"^EXEC SQL INSERT\b", statement.text, re.I):
                bindings[path, statement.start] = set(re.findall(r":([\w$#@]+)", statement.text.upper()))
    return bindings


def exit_binding(flow, document, sources, text):
    requested = {m[2] for m in re.finditer(r"\b(C[AF]|PF|F)(\d\d?)\b", text, re.I)}
    for guard in flow.nodes.values():
        if not (source := guard["source"]) or not (indicator := INDICATOR.fullmatch(guard.get("condition") or "")):
            continue
        arm = flow.arm(guard)
        if not any((node["statement"] or "").casefold() == "leave" for node in arm):
            continue
        for path in sorted(linked(document, source["path"])):
            if PurePosixPath(path).suffix.casefold() != ".dspf":
                continue
            for line, statement in sources.get(path, {}).items():
                for key in DDS_KEY.finditer(statement):
                    if key[3] == indicator[1] and (not requested or int(key[2]) in {int(n) for n in requested}):
                        return (f"Display key {key[1].upper()}{key[2]} sets indicator {indicator[0]}. "
                                "The RPG condition exits the local input loop.",
                                [guard, *arm], [{"path": path, "line": line, "kind": "display response indicator"}])
    return None


def returned_values(flow, sources, callee, statement):
    passed = re.search(r"\(([\w$#@]+(?::[\w$#@]+)*)\)", statement or "")
    if not passed:
        return []
    parameters = passed[1].upper().split(":")
    lines = sources.get(callee, {})
    body = "\n".join(lines.values())
    declarations = re.search(r"\bdcl-pi\b[^;\n]*;?(.*?)\bend-pi\b", body, re.I | re.S)
    names = re.findall(r"\b([\w$#@]+)\s+\w+\s*\(", declarations[1], re.I) if declarations else []
    if len(names) != len(parameters):
        return []
    mapped = []
    for name, parameter in zip(names, parameters):
        assignments = [(line, m[1]) for line, text in lines.items()
                       for m in re.finditer(rf"\b{re.escape(name)}\s*=\s*('[^']+')", text, re.I)]
        if len({value for _, value in assignments}) > 1:
            mapped.append((parameter, assignments))
    return mapped


def trace_result(flow, start, variable, value):
    queue = deque((n, value) for _, n in flow.next[start["id"]])
    visited, reached = set(), {}
    while queue:
        node, value = queue.popleft()
        key = node["id"], value
        if key in visited:
            continue
        visited.add(key)
        reached[node["id"]] = node
        parts = tokens(node["statement"] or "")
        if len(parts) == 3 and parts[:2] == (variable, "="):
            value = parts[2] if parts[2].startswith("'") else None
        allowed = possible(boolean_shape(node["condition"]), (variable, value)) if value and node.get("condition") else {True, False}
        queue.extend((target, value) for label, target in flow.next[node["id"]]
                     if (label != "conditional true" or True in allowed) and (label != "conditional false" or False in allowed))
    return list(reached.values())


def returned_guard(flow, document, sources, decision):
    condition, action = decision["condition"], decision["action"]
    propagated = re.search(r"\bpropagate\s+([\w$#@]+)\b", action, re.I)
    if not propagated:
        return None
    variable = propagated[1].upper()
    for call in flow.nodes.values():
        for invocation in call.get("invocations", []):
            target = invocation.get("target")
            if not target or PurePosixPath(target).stem.casefold() not in condition.casefold():
                continue
            for field, assignments in returned_values(flow, sources, target, call["statement"]):
                if field != variable:
                    continue
                subsequent = [n for _, n in flow.next[call["id"]]]
                checks = [n for n in subsequent if tokens(n.get("condition") or "")[:2] == (variable, "=")]
                if len(checks) != 1 or len(parts := tokens(checks[0]["condition"])) < 3 or not parts[2].startswith("'"):
                    continue
                success = parts[2]
                failures = [(line, value) for line, value in assignments if value != success]
                if not failures:
                    continue
                paths = [trace_result(flow, call, variable, value) for _, value in failures]
                dispatch = {(d["line"], d["target"]) for w in document.get("functional_workflows", [])
                            for d in w["dispatch"] if d["caller"] == call["source"]["path"]}
                if not dispatch or any((i["line"], i["target"]) in dispatch for path in paths for n in path for i in n.get("invocations", [])):
                    continue
                rollback = {n["id"]: n for p in paths for n in p if n["type"] == "rollback"}
                bindings = document.get("_insert_bindings", {})
                records = {n["id"]: n for p in paths for n in p if (s := n["source"]) and (
                    variable in bindings.get((s["path"], s["line"]), set()) or
                    re.search(rf"^exec sql insert\b.*:{re.escape(variable)}\b", n["statement"] or "", re.I))}
                if not rollback or not records or not all(any(n["type"] == "rollback" for n in p) for p in paths):
                    continue
                guards = {n["id"]: n for p in paths for n in p if variable in tokens(n.get("condition") or "")}
                return ("The caller skips operation dispatch and follows its rollback path. A subsequent result-record INSERT "
                        f"binds {variable} when that path is reached. Earlier returns and later SQL failures can affect what is recorded.",
                        [call, *guards.values(), *rollback.values(), *records.values()],
                        [{"path": target, "line": line, "kind": "callee result assignment"} for line, _ in failures])
    return None


def approval_outcome(flow, decision, refs):
    """Group SQL lookup and subsequent validation of the same returned result."""
    from .business_rule_evidence import RESULT, in_range

    requested = set(RESULT.findall(decision["action"]))
    if len(requested) != 1 or not re.search(r"\b(?:read|select|lookup)\b", decision["action"], re.I):
        return None
    for lookup in flow.nodes.values():
        statement = lookup["statement"] or ""
        if not in_range(lookup, refs) or not (table := re.search(r"\bFROM\s+([\w/$#@]+)", statement, re.I)):
            continue
        if not re.search(rf"\b{re.escape(table[1])}\b", decision["action"], re.I):
            continue
        following = [node for _, node in flow.next[lookup["id"]]]
        if len(following) != 1:
            continue
        first = following[0]
        valid = [node for label, node in flow.next[first["id"]] if label == "conditional false" and node.get("condition")]
        if len(valid) != 1:
            continue
        second = valid[0]
        arms = [flow.arm(guard) for guard in (first, second)]
        if any(requested != {n["result"] for n in arm if n.get("result")} for arm in arms):
            continue
        success = flow.path(second, "conditional false")
        if not any(n["type"] == "return" for n in success):
            continue
        result = next(iter(requested))
        return (f"The lookup failure guard ({first['condition']}) and the subsequent validation guard ({second['condition']}) "
                f"each assign {result} before returning. When both guards are false, the routine returns without either assignment.",
                [lookup, first, second, *arms[0], *arms[1], *success], [])
    return None
