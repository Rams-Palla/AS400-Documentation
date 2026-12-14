"""Resolve immediate rule effects from the verified workflow graph."""
import re
from collections import defaultdict

from .functional_workflows import action_value
from .store import digest, encode

RESULT = re.compile(r"""['"]([A-Z][A-Z0-9_-]{2,})['"]""")
DML = re.compile(r"\b(insert\s+into|update|delete\s+from|merge\s+into)\s+([\w/$#@.]+)", re.I)
SQL_STATUS = re.compile(r"\b(?:SQLCODE|SQLSTATE)\b", re.I)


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
        elif re.match(r"^(?:iter|leave|next\s+sentence|exit\s+perform)\b", statement, re.I):
            result.append(f"Executes {statement} to transfer local control.")
    return list(dict.fromkeys(result))


def action_matches(action, nodes):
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
    matches = []
    for flow in flows:
        for guard in flow.nodes.values():
            if (value := compact(guard.get("condition"))) and value in condition and (
                    in_range(guard, refs) or flow.adjacent_guard(guard, refs, action)):
                arm = flow.arm(guard)
                if action_matches(action, arm) and effects(arm):
                    subjects = flow.lookup_subject(guard)
                    matches.append((guard, arm, (len(subjects & words), len(subjects & context))))
    best = max((score for _, _, score in matches), default=(0, 0))
    unique = {}
    for guard, arm, score in matches:
        if score == best:
            key = tuple((s["path"], s["line"], n["statement"]) for n in [guard, *arm] if (s := n["source"]))
            unique[key] = guard, arm
    return list(unique.values())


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


def qualify_decisions(ident, decisions, claims, evidence, workflows, sources, source_url):
    refs = [r for r in evidence if r["role"] == "direct"]
    paths = {r["path"] for r in refs}
    flows = [FlowEvidence(w) for w in workflows if w["path"] in paths and w["graph"]]
    decisions = decisions or missing_decisions(ident, claims, flows, refs)
    for decision in decisions:
        relevant = [r for r in refs if set(r["findings"]).intersection(decision["findings"])]
        authored = decision["outcome"]
        action_only = False
        if recovered := decision.pop("_verified", None):
            nodes, arm = recovered
            outcomes = effects(arm)
            action_nodes = arm
        else:
            matches = graph_matches(decision, flows, relevant)
            nodes = [n for guard, arm in matches for n in [guard, *arm]]
            action_nodes = [n for _, arm in matches for n in arm]
            outcomes = effects(action_nodes)
            if not outcomes and not authored:
                nodes = action_nodes = corroborate_action(decision, flows, relevant)
                outcomes = effects(action_nodes)
                action_only = bool(outcomes)
        unsupported = re.search(r"\b(?:not present|unverified|not evidenced|not confirmed)\b", decision["condition"], re.I)
        if outcomes and not unsupported:
            citations = cite_nodes(nodes, relevant, evidence, sources, source_url, decision["findings"])
            decision.update(outcome=" ".join(outcomes), outcome_status="source verified", immediate_effects=outcomes,
                            outcome_reason=("The cited statement verifies the local action. The accepted finding supplies its applicability."
                                            if action_only else "The cited workflow statements show the immediate local effect."),
                            outcome_evidence=citations, evidence_scope="verified workflow statements",
                            evidence=list(dict.fromkeys([*decision["evidence"], *citations])))
        elif authored and relevant and not unsupported:
            decision.update(outcome=authored, outcome_status="accepted finding", immediate_effects=[],
                            outcome_evidence=decision["evidence"],
                            outcome_reason="The accepted finding reports this outcome for the cited range. An exact branch match was not established.")
        else:
            decision.update(outcome="not evidenced", outcome_status="not evidenced", immediate_effects=[], outcome_evidence=[],
                            outcome_reason=("The finding explicitly leaves this branch unverified." if unsupported else
                                            "No verified effect matches both the stated condition and action in the cited source."))
        decision["authored_outcome"] = authored
        decision["caller_effect"] = ("The local return transfers control to the caller. Downstream handling is not established here."
                                     if not unsupported and any(n["type"] == "return" for n in action_nodes) else "not evidenced")
        decision["source_effects"] = sorted({(n["source"]["path"], n["source"]["line"], n.get("result") or n["statement"])
            for n in action_nodes if n["source"] and n["statement"] and n["type"] != "return" and not unsupported and not action_only})
    return decisions
