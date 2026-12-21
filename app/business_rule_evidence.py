"""Resolve immediate rule effects from the verified workflow graph."""
import re
from collections import defaultdict

from .functional_workflows import action_value
from .store import digest, encode

RESULT = re.compile(r"""['"]([A-Z][A-Z0-9_-]{2,})['"]""")
DML = re.compile(r"\b(insert\s+into|update|delete\s+from|merge\s+into)\s+([\w/$#@.]+)", re.I)
SQL_STATUS = re.compile(r"\b(?:SQLCODE|SQLSTATE)\b", re.I)
QUOTED = re.compile(r"""['"]([^'"]+)['"]""")


def compact(value):
    return re.sub(r"\s+", "", value or "").casefold()


def dml(statement):
    if match := DML.search(statement or ""):
        return match[1].upper(), match[2].upper()
    return None


def in_range(node, refs):
    return (source := node["source"]) and any(ref["path"] == source["path"] and ref["start"] <= source["line"] <= ref["end"]
                                            for ref in refs)


class FlowEvidence:
    def __init__(self, workflow):
        graph = workflow["graph"]
        self.ident = workflow.get("id")
        self.selectors = {action[1].casefold() for d in workflow.get("dispatch", [])
                          if d.get("condition") and (action := action_value(d["condition"]))}
        self.nodes = {n["id"]: n for n in graph["nodes"]}
        self.next, self.prior = defaultdict(list), defaultdict(list)
        for edge in graph["transitions"]:
            self.next[edge["source"]].append((edge["type"], self.nodes[edge["target"]]))
            self.prior[edge["target"]].append((edge["type"], self.nodes[edge["source"]]))

    def path(self, node, first_edge=None):
        result, visited = [], set()
        while node and node["id"] not in visited:
            visited.add(node["id"])
            if first_edge is None:
                if node["type"] in {"decision", "loop", "end"}:
                    break
                result.append(node)
            choices = [target for edge, target in self.next[node["id"]] if first_edge is None or edge == first_edge]
            node = choices[0] if len(choices) == 1 else None
            first_edge = None
        return result

    def arm(self, guard):
        return self.path(guard, "conditional true")

    def lookup_subject(self, guard):
        prior = self.prior[guard["id"]]
        if len(prior) == 1:
            return {x.casefold() for x in re.findall(r"\b(?:from|join|into|update)\s+([\w/$#@.]+)",
                                                    prior[0][1]["statement"] or "", re.I)}
        return set()

    def prior_operation(self, guard):
        prior = self.prior[guard["id"]]
        if len(prior) != 1:
            return None
        if match := re.match(r"exec\s+sql\s+(insert|commit|update|delete|select|merge)\b",
                             prior[0][1]["statement"] or "", re.I):
            return match[1].casefold()
        return None

    def adjacent_guard(self, guard, refs, action):
        source = guard["source"]
        return source and RESULT.search(action) and any(
            ref["path"] == source["path"] and source["line"] == ref["end"] + 1 for ref in refs
        ) and any(in_range(node, refs) for _, node in self.prior[guard["id"]])


def effects(nodes):
    result = []
    for node in nodes:
        statement = node["statement"] or ""
        if node.get("result"):
            result.append(f"Assigns result {node['result']}.")
        elif node["type"] == "return":
            result.append("Returns from this program.")
        elif node["type"] in {"commit", "rollback"}:
            result.append(f"Executes {node['type'].upper()}.")
        elif node["type"] == "invocation" and statement:
            result.append(f"Executes the call {statement}.")
        elif write := dml(statement):
            result.append(f"Executes {write[0]} on {write[1]}.")
        elif re.match(r"^(?:eval\s+)?[\w$#@*-]+\s*[+\-*/]?=(?!=)", statement, re.I):
            result.append(f"Executes the assignment {statement}.")
        elif re.match(r"^MOVE\s+.+\s+TO\s+[\w-]+", statement, re.I):
            result.append(f"Executes {statement}.")
        elif compact(statement) == "iter":
            result.append("Continues the enclosing loop.")
        elif compact(statement) == "leave":
            result.append("Exits the enclosing loop.")
        elif re.match(r"^(?:next\s+sentence|exit\s+perform)\b", statement, re.I):
            result.append(f"Executes {statement} to transfer local control.")
    return list(dict.fromkeys(result))


def action_matches(action, nodes):
    statements = " ".join(n["statement"] or "" for n in nodes)
    quoted = {value.casefold() for value in QUOTED.findall(action)}
    if quoted and not quoted <= {value.casefold() for value in QUOTED.findall(statements)}:
        return False
    for keyword, matcher in (("rollback", lambda n: n["type"] == "rollback"),
                             ("iter", lambda n: compact(n["statement"]) == "iter")):
        if re.search(rf"\b{keyword}\b", action, re.I) and not any(matcher(n) for n in nodes):
            return False
    codes = set(RESULT.findall(action))
    results = {n["result"] for n in nodes if n.get("result")}
    if codes and results:
        return bool(codes & results)
    if (write := dml(action)) and any(dml(n["statement"]) == write for n in nodes):
        return True
    proposed = compact(action)
    for node in nodes:
        statement = compact(node["statement"])
        if statement and ("=" in statement or node["type"] in {"commit", "rollback", "invocation"}) and statement in proposed:
            return True
    return bool(not codes and re.search(r"\breturn\b", action, re.I) and any(n["type"] == "return" for n in nodes))


def graph_matches(decision, flows, refs):
    condition = compact(decision["condition"])
    action = decision["action"]
    words = set(re.findall(r"[\w/$#@.]+", decision["condition"].casefold()))
    context = set(re.findall(r"[\w/$#@.]+", decision.get("context", "").casefold()))
    source_ops = set(re.findall(r"\b(?:insert|commit|update|delete|select|merge)\b", decision["condition"].casefold()))
    matches = []
    for flow in flows:
        for guard in flow.nodes.values():
            nearby = guard["source"] and source_ops and QUOTED.search(action) and flow.prior_operation(guard) in source_ops and any(
                r["path"] == guard["source"]["path"] and 0 < guard["source"]["line"] - r["end"] <= 2 for r in refs)
            if (value := compact(guard.get("condition"))) and value in condition and (
                    in_range(guard, refs) or flow.adjacent_guard(guard, refs, action) or nearby):
                arm = flow.arm(guard)
                if source_ops and (operation := flow.prior_operation(guard)) and operation not in source_ops:
                    continue
                if action_matches(action, arm) and effects(arm):
                    subjects = flow.lookup_subject(guard)
                    matches.append((flow, guard, arm, (len(subjects & words), len(subjects & context))))
    best = max((score for _, _, _, score in matches), default=(0, 0))
    unique = {}
    for flow, guard, arm, score in matches:
        if score == best:
            key = tuple((s["path"], s["line"], n["statement"]) for n in [guard, *arm] if (s := n["source"]))
            unique[key] = flow, guard, arm
    outcomes = {tuple(effects(arm)) for _, _, arm in unique.values()}
    return list(unique.values()) if len(outcomes) == 1 else []


def default_arm(flow, marker, condition):
    """Match the default arm of an exhaustively evidenced equality selector."""
    match = re.fullmatch(r"\s*([\w$#@]+)\s+not\s+in\s*\(([^)]+)\)\s*", condition, re.I)
    if not match or compact(marker["statement"]) != "other":
        return []
    names, values = {match[1].casefold()}, {v.casefold() for v in QUOTED.findall(match[2])}
    for node in flow.nodes.values():
        lookup = re.match(r"^exec sql select (.+?) into (.+?) from\b", node["statement"] or "", re.I)
        if lookup:
            names.update(host.strip().lstrip(":").casefold() for column, host in zip(
                lookup[1].split(","), lookup[2].split(",")) if column.strip().casefold() == match[1].casefold())
    actual = defaultdict(set)
    node = marker
    visited = set()
    while node["id"] not in visited:
        visited.add(node["id"])
        prior = [n for edge, n in flow.prior[node["id"]] if edge == "conditional false"]
        if len(prior) != 1 or not (selector := action_value(prior[0].get("condition") or "")):
            break
        actual[selector[0].casefold()].update(v.casefold() for v in QUOTED.findall(selector[1]))
        node = prior[0]
    return flow.path(marker) if any(actual[name] == values for name in names) and values else []


def cite_nodes(nodes, refs, evidence, sources, source_url, findings):
    anchors = []
    for node in nodes:
        if not (s := node["source"]):
            continue
        path, line, end = s["path"], s["line"], s["end"]
        parent = next((r for r in refs if r["path"] == path), None)
        if not parent or not all(n in sources.get(path, {}) for n in range(line, end + 1)):
            continue
        first, last = source_url(path, line), source_url(path, end)
        anchors.append(first)
        if not any(r["first"] == first and r["end"] >= end and r["role"] == "direct" for r in evidence):
            evidence.append({"path": path, "start": line, "end": end, "role": "direct", "member": parent["member"],
                "first": first, "last": last, "source_excerpt": "\n".join(sources[path][n] for n in range(line, end + 1)),
                "findings": findings, "basis": "Direct statement on the verified workflow path."})
    return list(dict.fromkeys(anchors))


def guarded_writes(flow, refs):
    writes = sorted((n for n in flow.nodes.values() if in_range(n, refs) and dml(n["statement"])),
                    key=lambda n: n["source"]["line"])
    if len(writes) != 2:
        return []
    first, last = writes
    after_first, after_last, preceding = flow.next[first["id"]], flow.next[last["id"]], flow.prior[first["id"]]
    if len(after_first) != 1 or len(after_last) != 1 or len(preceding) != 1 or preceding[0][0] != "conditional false":
        return []
    first_check, last_check = after_first[0][1], after_last[0][1]
    if not (all(SQL_STATUS.search(n.get("condition") or "") for n in (first_check, last_check))
            and ("conditional false", last) in flow.next[first_check["id"]]):
        return []
    antecedent = preceding[0][1]
    success = flow.path(last_check, "conditional false")
    result = [(f'The guard {antecedent["condition"]} is false and neither write takes its SQL failure branch',
               " → ".join(n["statement"] for n in writes), [antecedent, first, first_check, last, last_check, *success],
               [first, last, *success])]
    for write, guard in ((first, first_check), (last, last_check)):
        arm = flow.arm(guard)
        result.append((f'After {" ".join(dml(write["statement"]))}, {guard["condition"]}',
                       " ".join(n["statement"] for n in arm if n["statement"]), [write, guard, *arm], arm))
    return result


def missing_decisions(ident, claims, flows, refs):
    output = {}
    for claim in claims:
        detail = claim.get("detail") or {}
        text = " ".join([claim["text"], *detail.get("steps", [])])
        local = [r for r in refs if claim["id"] in r["findings"]]
        for flow in flows:
            records = guarded_writes(flow, local)
            for guard in flow.nodes.values():
                condition = guard.get("condition")
                if not condition or not in_range(guard, local) or compact(condition) not in compact(text):
                    continue
                arm = flow.arm(guard)
                if set(RESULT.findall(text)) & {n["result"] for n in arm if n.get("result")}:
                    records.append((condition, " ".join(n["statement"] for n in arm if n["statement"]), [guard, *arm], arm))
            for condition, action, nodes, arm in records:
                if action and effects(arm):
                    key = condition, action
                    output.setdefault(key, {"id": ident + "-decision-" + digest(encode(key))[:16], "condition": condition,
                        "action": action, "outcome": None, "findings": [claim["id"]], "evidence": [], "_verified": (nodes, arm)})
    return list(output.values())


def corroborate_action(decision, flows, refs):
    """Match a cited action without inferring the predicate that brings execution there."""
    action = decision["action"]
    codes = set(RESULT.findall(action))
    write = dml(action)
    negate = re.fullmatch(r"negate\s+([\w$#@]+)", action, re.I)
    found = {}
    literals = {s.casefold() for s in re.findall(r"'[^']+'", decision["condition"])}
    specialized = [flow for flow in flows if flow.selectors & literals]
    for flow in specialized or flows:
        for node in flow.nodes.values():
            if not in_range(node, refs):
                continue
            statement = node["statement"] or ""
            value = node.get("result")
            if not value and re.fullmatch(r"""[\w$#@*]+\s*=\s*['"][\w-]+['"]""", statement, re.I):
                quoted = RESULT.findall(statement)
                value = quoted[0] if quoted else None
            if value in codes or (write and dml(statement) == write) or (
                    negate and compact(statement) == compact(f"{negate[1]}=-{negate[1]}")):
                source = node["source"]
                found[source["path"], source["line"], statement] = (flow, node)
    matches = list(found.values())
    nodes = [node for _, node in matches]
    if write or negate:
        return nodes if len(nodes) == 1 else []
    # Multiple assigned values can be grounded independently. Repeated assignments
    # of the same value do not establish which of those branches the finding means.
    matched = [next(iter(RESULT.findall(n["statement"] or "")), "") for n in nodes]
    if nodes and len(matched) == len(set(matched)) and codes <= set(matched):
        return nodes + [n for flow, node in matches for n in flow.path(node)[1:] if n["type"] == "return"]
    return []


def qualify_decisions(ident, decisions, claims, evidence, workflows, sources, source_url, document=None, member_url=None):
    from .rule_correlations import approval_outcome, exit_binding, returned_guard
    from .business_rule_sql import candidates, condition_label

    refs = [r for r in evidence if r["role"] == "direct"]
    paths = {r["path"] for r in refs}
    flows = [FlowEvidence(w) for w in workflows if w["path"] in paths and w["graph"]]
    decisions = decisions or missing_decisions(ident, claims, flows, refs)
    expanded = []
    for decision in decisions:
        if not SQL_STATUS.search(decision["condition"]):
            expanded.append(decision)
            continue
        relevant = [r for r in refs if set(r["findings"]).intersection(decision["findings"])]
        matches = candidates(decision, flows, relevant, action_matches, in_range)
        if not matches:
            expanded.append(decision)
            continue
        for index, (flow, guard, arm, scope) in enumerate(matches):
            identifier = decision["id"] if index == 0 else decision["id"] + "-" + digest(encode(scope))[:12]
            expanded.append({**decision, "id": identifier, "authored_condition": decision["condition"],
                "condition": condition_label(guard["condition"], scope), "evidence": [], "sql_origin": scope,
                "_sql_branch": (flow, guard, arm)})
    decisions = expanded
    for decision in decisions:
        relevant = [r for r in refs if set(r["findings"]).intersection(decision["findings"])]
        authored = decision["outcome"]
        action_only = False
        condition_status = "replayed branch"
        decision["branch_paths"] = []
        recovered = decision.pop("_verified", None)
        if branch := decision.pop("_sql_branch", None):
            flow, guard, arm = branch
            nodes, action_nodes = [flow.nodes[decision["sql_origin"]["node"]], guard, *arm], arm
            outcomes = effects(arm)
            decision["branch_paths"] = [{"workflow": flow.ident, "guard": guard["id"], "effects": [n["id"] for n in arm]}]
        elif recovered and not SQL_STATUS.search(decision["condition"]):
            condition_status = "connected workflow statements"
            nodes, arm = recovered
            outcomes = effects(arm)
            action_nodes = arm
        else:
            matches = [] if SQL_STATUS.search(decision["condition"]) else graph_matches(decision, flows, relevant)
            nodes = [n for _, guard, arm in matches for n in [guard, *arm]]
            action_nodes = [n for _, _, arm in matches for n in arm]
            decision["branch_paths"] = [{"workflow": flow.ident, "guard": guard["id"], "effects": [n["id"] for n in arm]}
                                        for flow, guard, arm in matches if flow.ident]
            outcomes = effects(action_nodes)
            if not outcomes:
                for flow in flows:
                    for marker in flow.nodes.values():
                        if in_range(marker, relevant) and (arm := default_arm(flow, marker, decision["condition"])) and (
                                action_matches(decision["action"], arm)):
                            nodes = action_nodes = arm
                            outcomes = effects(arm)
                            decision["branch_paths"] = [{"workflow": flow.ident, "guard": marker["id"], "edge": "default",
                                                         "effects": [n["id"] for n in arm]}]
                            break
                    if outcomes:
                        break
            if not outcomes and not authored and not SQL_STATUS.search(decision["condition"]):
                nodes = action_nodes = corroborate_action(decision, flows, relevant)
                outcomes = effects(action_nodes)
                action_only = bool(outcomes)
                if action_only:
                    condition_status = "direct action only"
        unsupported = re.search(r"\b(?:not present|unverified|not evidenced|not confirmed)\b", decision["condition"], re.I)
        related = None
        if document and (unsupported or not outcomes):
            for flow in flows:
                related = (exit_binding(flow, document, sources, decision["condition"]) if unsupported else
                           approval_outcome(flow, decision, relevant) or returned_guard(flow, document, sources, decision))
                if related:
                    break
        if related:
            summary, nodes, external = related
            outcomes, unsupported, action_only = [summary], False, False
            decision["branch_paths"] = []
            decision["cross_member_evidence"] = external
            condition_status = "cross-member correlation" if external else "connected workflow statements"
            if any(ref["kind"] == "display response indicator" for ref in external):
                decision["authored_condition"] = decision["condition"]
                decision["condition"] = next(n["condition"] for n in nodes if n.get("condition"))
                action_nodes = nodes
            for ref in external:
                path, line = ref["path"], ref["line"]
                first = source_url(path, line)
                if not any(e["first"] == first for e in evidence):
                    evidence.append({"path": path, "start": line, "end": line, "role": "corroborating",
                        "member": member_url(path), "first": first, "last": first, "source_excerpt": sources[path][line],
                        "findings": decision["findings"], "basis": ref["kind"]})
        if outcomes and not unsupported:
            citations = cite_nodes(nodes, relevant, evidence, sources, source_url, decision["findings"])
            if related:
                citations += [source_url(ref["path"], ref["line"]) for ref in external]
            decision.update(outcome=" ".join(outcomes), outcome_status="source verified", immediate_effects=outcomes,
                            condition_status=condition_status,
                            outcome_reason=("The cited statement verifies the local action. The accepted finding supplies its applicability."
                                            if action_only else "The cited workflow statements show the immediate local effect."),
                            outcome_evidence=citations, evidence_scope="verified workflow statements",
                            evidence=list(dict.fromkeys([*decision["evidence"], *citations])))
        elif authored and relevant and not unsupported:
            decision.update(outcome=authored, outcome_status="accepted finding", immediate_effects=[],
                            condition_status="accepted finding",
                            outcome_evidence=decision["evidence"],
                            outcome_reason="The accepted finding reports this outcome for the cited range. An exact branch match was not established.")
        else:
            decision.update(outcome="not evidenced", outcome_status="not evidenced", immediate_effects=[], outcome_evidence=[],
                            condition_status="not evidenced",
                            outcome_reason=("The finding explicitly leaves this branch unverified." if unsupported else
                                            "No verified effect matches both the stated condition and action in the cited source."))
        decision["authored_outcome"] = authored
        decision["caller_effect"] = ("The local return transfers control to the caller. Downstream handling is not established here."
                                     if not unsupported and any(n["type"] == "return" for n in action_nodes) else "not evidenced")
        decision["source_effects"] = sorted({(n["source"]["path"], n["source"]["line"], n.get("result") or n["statement"])
            for n in action_nodes if n["source"] and n["statement"] and n["type"] != "return" and not unsupported and not action_only})
    return decisions


def branch_errors(decision, workflows, source_url):
    """Replay published proof against the graph, including polarity and effect coordinates."""
    paths = decision.get("branch_paths", [])
    if not paths or decision.get("outcome_status") != "source verified":
        return []
    effects_seen = []
    anchors = set()
    for proof in paths:
        flow = workflows.get(proof["workflow"])
        guard = flow.nodes.get(proof["guard"]) if flow else None
        if guard and proof.get("edge") == "default":
            arm = default_arm(flow, guard, decision["condition"])
            if not arm or [node["id"] for node in arm] != proof["effects"] or not action_matches(decision["action"], arm):
                return ["The proof does not resolve to the default selector arm."]
            for node in arm:
                if source := node["source"]:
                    anchors.add(source_url(source["path"], source["line"]))
            effects_seen.extend(effects(arm))
            continue
        if not guard or not compact(guard.get("condition")) or compact(guard["condition"]) not in compact(decision["condition"]):
            return ["The proof does not resolve to the stated guard."]
        named_operations = set(re.findall(r"\b(?:insert|commit|update|delete|select|merge)\b", decision["condition"].casefold()))
        if named_operations and (operation := flow.prior_operation(guard)) and operation not in named_operations:
            return ["The guard follows a different SQL operation than the stated condition."]
        if SQL_STATUS.search(guard["condition"]):
            from .business_rule_sql import diagnostic_arm

            arm = diagnostic_arm(flow, guard)
        else:
            arm = flow.arm(guard)
        if [node["id"] for node in arm] != proof["effects"] or not action_matches(decision["action"], arm):
            return ["The proof contains an effect from outside the selected branch."]
        nodes = [guard, *arm]
        if SQL_STATUS.search(guard["condition"]):
            from .business_rule_sql import condition_label, origins

            analysis = origins(flow, guard)
            if not analysis["coverage"]["complete"]:
                return ["The SQL diagnostic has a reaching path without a verified origin."]
            actual = [row["origin"] for row in analysis["origins"]
                      if row["origin"] == decision.get("sql_origin")]
            matching_paths = [path for row in analysis["origins"] if row["origin"] == decision.get("sql_origin")
                              for path in row["reaching_paths"]]
            if (not actual or not matching_paths or
                    condition_label(guard["condition"], actual[0]) != decision["condition"]):
                return ["The diagnostic is attached to a different SQL statement."]
            nodes.insert(0, flow.nodes[actual[0]["node"]])
        for node in nodes:
            if source := node["source"]:
                anchors.add(source_url(source["path"], source["line"]))
        effects_seen.extend(effects(arm))
    if set(decision["outcome_evidence"]) != anchors or decision["outcome"] != " ".join(dict.fromkeys(effects_seen)):
        return ["Published outcome or exact effect anchors differ from the replayed branch."]
    return []
