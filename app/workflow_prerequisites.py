"""Qualify published prerequisites against source-backed caller controls."""
import re
from collections import defaultdict
from pathlib import PurePosixPath

from .calculation_control import boolean_shape, tokens
from .functional_workflows import action_outcome, action_value
from .store import digest, encode


def member(path):
    return PurePosixPath(path).stem


def source_nodes(workflow):
    return sorted((n for n in workflow["graph"]["nodes"] if n["source"]),
                  key=lambda n: (n["source"]["line"], n["ordinal"] or 0))


def possible(shape, action):
    if "condition" in shape:
        known = action_outcome(shape["condition"], action)
        return {True, False} if known is None else {known}
    parts = [possible(part, action) for part in shape["operands"]]
    if shape["operator"] == "NOT":
        return {not value for value in parts[0]}
    if shape["operator"] == "AND":
        return {value for value in (True, False) if (all if value else any)(value in part for part in parts)}
    return {value for value in (True, False) if (any if value else all)(value in part for part in parts)}


def result_checks(nodes):
    decisions = {n["source"]["line"]: n["condition"] for n in nodes if n.get("condition")}
    return [{"condition": decisions[n["source"]["line"]], "result": n["result"], "source": n["source"]}
            for n in nodes if n.get("result") and n["source"]["line"] in decisions]


def refs(nodes):
    return [dict(path=path, line=line) for path, line in dict.fromkeys(
        (n["source"]["path"], boundary) for n in nodes
        for boundary in (n["source"]["line"], n["source"]["end"]))]


SQL_LOOKUP = re.compile(r"^EXEC SQL SELECT (.*?) INTO (.*?) FROM ([\w.$#@/]+)", re.I)


def lookups(nodes):
    for node in nodes:
        if match := SQL_LOOKUP.match(node["statement"] or ""):
            columns, hosts, table = match.groups()
            columns = [part.strip().upper() for part in columns.split(",")]
            hosts = re.findall(r":([\w$#@]+)", hosts.upper())
            if len(columns) == len(hosts):
                yield node, dict(zip(hosts, columns)), table


def guard_flag(check):
    parts = tokens(check["condition"])
    return (parts[0], parts[2]) if len(parts) == 3 and parts[1] == "<>" and parts[2].startswith("'") else None


def partitions(condition, host, codes):
    shape = boolean_shape(condition)
    results = {frozenset(possible(shape, (host, code))) for code in codes}
    return results == {frozenset({True}), frozenset({False})}


def state_literal(shape, selector):
    if condition := shape.get("condition"):
        rule = guard_flag({"condition": condition})
        return [rule[1]] if rule and rule[0] != selector else []
    return [literal for operand in shape["operands"] for literal in state_literal(operand, selector)]


def authorization(by_action, caller, authorizer, link):
    """Recognize action-set and amount-limit guards over request and actor lookups."""
    nodes = source_nodes(authorizer)
    queries = list(lookups(nodes))
    checks = result_checks(nodes)
    pairs = [(a, b) for i, a in enumerate(queries) for b in queries[i + 1:] if a[1:] == b[1:]]
    if len(pairs) != 1:
        return None
    users = pairs[0]
    user_hosts, user_table = users[0][1:]
    request = next((q for q in queries if q[0]["source"]["line"] < users[0][0]["source"]["line"]), None)
    if not request:
        return None
    read_request, request_hosts, request_table = request
    action_codes = [action[1] for action in by_action]
    decisions = [n for n in nodes if n.get("condition")]
    financial = [(n, host) for n in decisions for host in request_hosts
                 if partitions(n["condition"], host, action_codes)]
    if len(financial) != 1:
        return None
    policy, selector = financial[0]
    limits = [(n, guard) for n in decisions
              if (guard := re.search(r"%ABS\(\s*(\w+)\s*\)\s*>\s*(\w+)", n["condition"], re.I))
              and any(possible(boolean_shape(n["condition"]), (selector, code)) == {False} for code in action_codes)]
    if len(limits) != 1:
        return None
    limit, guard = limits[0]
    flags = [(c, flag) for c in checks if (flag := guard_flag(c)) and flag[0] in user_hosts
             and users[0][0]["source"]["line"] < c["source"]["line"] < limit["source"]["line"]]
    if len(flags) != 2:
        return None
    (active_check, active), (finance_check, finance) = flags
    approval_checks = [c for c in checks if c["source"]["line"] > limit["source"]["line"]]
    lookup_checks = [c for c in checks if c["source"]["line"] < active_check["source"]["line"]]
    amount, ceiling = (value.upper() for value in guard.groups())
    if amount not in request_hosts or ceiling not in user_hosts:
        return None
    financial_actions = [code for code in action_codes if True in possible(boolean_shape(policy["condition"]), (selector, code))]
    approval_actions = [code for code in financial_actions if True in possible(boolean_shape(limit["condition"]), (selector, code))]
    call = next((n for n in source_nodes(caller) if n["source"]["line"] == link["line"] and any(
        item["target"] == authorizer["path"] for item in n.get("invocations", []))), None)
    if not call:
        return None
    financial_actions = [code.strip("'") for code in financial_actions]
    approval_actions = [code.strip("'") for code in approval_actions]
    financial_flag = user_hosts[finance[0]]
    required_flag = f"{financial_flag}={finance[1]}"
    limit_column = user_hosts[ceiling]
    details = {
        "financial_actions": financial_actions,
        "additional_approval_actions": approval_actions,
        "account_flag": f"{user_hosts[active[0]]}={active[1]}",
        "financial_flag": financial_flag, "required_flag": required_flag, "limit_column": limit_column,
        "financial_condition": policy["condition"], "amount_condition": limit["condition"], "rejections": checks,
        "text": (f"The routine reads {', '.join(request_hosts.values())} from {request_table}, then "
                 f"{', '.join(user_hosts.values())} for the actor from {user_table}. "
                 f"Lookup guards return {', '.join(dict.fromkeys(c['result'] for c in lookup_checks))}. "
                 f"The first account flag guard returns {active_check['result']}. Actions {', '.join(financial_actions)} "
                 f"require {required_flag} or return {finance_check['result']}. For {', '.join(approval_actions)}, when the "
                 f"absolute request amount exceeds the actor's {limit_column}, the additional guards are "
                 + "; ".join(f"{check['condition']} returns {check['result']}" for check in approval_checks) + "."),
        "sources": refs([n for n in nodes if read_request["source"]["line"] <= n["source"]["line"] <=
                         max(c["source"]["end"] for c in checks)]),
    }
    return details, call


def record_controls(caller, call, dispatches, selector):
    nodes = source_nodes(caller)
    before_dispatch = [n for n in nodes if call["source"]["line"] < n["source"]["line"] < min(dispatches)]
    queries = list(lookups(before_dispatch))
    if len(queries) != 1:
        return None
    lookup, fields, table = queries[0]
    gates = [n for n in before_dispatch if n.get("condition") and n["source"]["line"] < lookup["source"]["line"]]
    checks = result_checks(before_dispatch)
    states = [c for c in checks if state_literal(boolean_shape(c["condition"]), selector)
              and set(tokens(c["condition"])).intersection(fields)]
    absence = [c for c in checks if tokens(c["condition"]) == ("SQLCODE", "=", "100")]
    mismatch = [c for c in checks if len(parts := tokens(c["condition"])) == 3 and parts[1] == "<>"
                and sum(p in fields for p in (parts[0], parts[2])) == 1 and not parts[2].startswith("'")]
    if len(gates) != 1 or not states or len(absence) != 1 or len(mismatch) != 1:
        return None
    gate = gates[0]
    return {"condition": gate["condition"], "checks": checks, "states": states,
            "sources": refs(before_dispatch),
            "absence": absence[0]["result"], "mismatch": mismatch[0]["result"],
            "text": (f"After validation, the caller reads {', '.join(fields.values())} from {table}. "
                     f"A missing record returns {absence[0]['result']}. The comparison {mismatch[0]['condition']} "
                     f"returns {mismatch[0]['result']}. The selected action determines the applicable state guard.")}


def project_preconditions(workflows, snapshot):
    shared = {w["path"]: w for w in workflows if not w["operation"] and w["graph"]}
    implementations = {w["path"]: w for w in workflows if w["graph"]}
    groups = defaultdict(dict)
    for workflow in workflows:
        for link in workflow["prerequisites"]:
            if link["role"] != "authorization dependency" or not workflow["graph"]:
                continue
            dispatches = [d for d in workflow["dispatch"] if d["caller"] == link["caller"]]
            if len(dispatches) == 1 and (action := action_value(dispatches[0]["condition"])):
                groups[link["caller"], link["path"], link["line"]][action] = (workflow, link, dispatches[0])
    projected, definitions = {}, defaultdict(list)
    for (source, target, line), actions in groups.items():
        caller, authorizer = shared.get(source), implementations.get(target)
        if not caller or not authorizer:
            continue
        selector = next(iter(actions))[0]
        _, link, _ = next(iter(actions.values()))
        for workflow in workflows:
            if not workflow["operation"] or not workflow["graph"]:
                continue
            for dispatch in workflow["dispatch"]:
                if dispatch["caller"] == source and dispatch["line"] > line:
                    action = action_value(dispatch["condition"])
                    if action and action[0] == selector:
                        actions.setdefault(action, (workflow, link, dispatch))
        auth = authorization(actions, caller, authorizer, link)
        if not auth:
            continue
        policy, call = auth
        claim = record_controls(caller, call, [d["line"] for _, _, d in actions.values()], selector)
        if claim:
            skips = [action[1].strip("'") for action in actions
                     if possible(boolean_shape(claim["condition"]), action) == {False}]
            if skips:
                claim["text"] += " The caller skips these shared checks for " + ", ".join(skips) + "."
        auth_id = f'{authorizer["id"]}_authorization_rules'
        caller_id = f'{caller["id"]}_caller_checks_{line}'
        if not any(row["id"] == auth_id for row in definitions[authorizer["id"]]):
            definitions[authorizer["id"]].append({"id": auth_id, **policy})
        nodes = source_nodes(caller)
        requests = [query for query in lookups(nodes) if query[0]["source"]["line"] < line][-1:]
        date_nodes = [n for n in nodes if requests and requests[-1][0]["source"]["line"] < n["source"]["line"] < line]
        dates = [n for n in date_nodes if "%DATE(" in n["statement"].upper()]
        date = [n for n in date_nodes if dates and n["source"]["line"] >= dates[0]["source"]["line"]]
        dispatch_line = min(d["line"] for _, _, d in actions.values())
        dispatch_guard = [n for n in nodes if line < n["source"]["line"] < dispatch_line
                          and tokens(n.get("condition") or "") == tokens(link["condition"])]
        sequence = f"When {link['condition']}, {member(source)} calls {member(target)} before dispatch."
        if requests and date:
            sequence = (f"The caller retrieves the request context from {requests[-1][2]} "
                        "and parses and validates its event date. " + sequence)
        definitions[caller["id"]].append({"id": caller_id, "text": sequence + (
            " " + claim["text"] if claim else "") + (
            f" Dispatch is gated by {dispatch_guard[-1]['condition']}." if dispatch_guard else ""),
            "sources": refs([q[0] for q in requests] + date + [call] + dispatch_guard) + (claim["sources"] if claim else []),
            "authorization": f'{authorizer["id"]}.html#{auth_id}', "record_control": claim, "claim_control": claim})
        for action, (workflow, _, dispatch) in actions.items():
            code = action[1].strip("'")
            finance = code in policy["financial_actions"]
            approval = code in policy["additional_approval_actions"]
            authorization_text = (
                f"{member(source)} calls {member(target)} when {link['condition']} before dispatching {code}. "
                f"The account lookup and flag check apply. The required flag is {policy['account_flag']}. "
                + (f"This financial action requires {policy['required_flag']}. " if finance else
                   f"This action is outside the financial action set, so {policy['financial_flag']} is read without a financial authorization requirement. ")
                + (f"The additional amount-limit and lookup checks apply when the absolute request amount exceeds the actor's {policy['limit_column']}."
                   if approval else "The additional amount-limit and lookup checks apply only to "
                   + ", ".join(policy["additional_approval_actions"]) + f", so {code} skips it."))
            call_ref = {"path": source, "line": line}
            base = {"owner": "caller", "steps": [], "caller_sources": [call_ref], "action": code,
                    "orchestration": f'{caller["id"]}.html#{caller_id}'}
            rows = [{**base, "id": workflow["id"] + "_authorization", "kind": "authorization",
                     "text": authorization_text, "active_actor_required": True, "financial_required": finance,
                     "additional_approval_applicable": approval, "canonical_source": call_ref,
                    "authorization": f'{authorizer["id"]}.html#{auth_id}', "sources": [call_ref]}]
            if claim:
                applies = True in possible(boolean_shape(claim["condition"]), action)
                if not applies:
                    state, result, literal = None, None, None
                    explanation = f"{member(source)} skips its shared record existence, comparison and state checks for {code}."
                else:
                    candidates = [c for c in claim["states"] if True in possible(boolean_shape(c["condition"]), action)]
                    if len(candidates) != 1:
                        continue
                    result = candidates[0]["result"]
                    literals = state_literal(boolean_shape(candidates[0]["condition"]), action[0])
                    if len(literals) != 1:
                        continue
                    literal = literals[0].strip("'")
                    state = result[3:].lower() if re.fullmatch(r"NOT[A-Z]+", result) else literal
                    explanation = (f"Before dispatching {code}, {member(source)} requires an existing record ({claim['absence']}), "
                                   f"a matching comparison value ({claim['mismatch']}), and state {literal} ({result}).")
                rows.append({**base, "id": workflow["id"] + "_caller_claim", "kind": "claim",
                             "text": explanation, "applies": applies, "existence_required": applies,
                             "version_match_required": applies, "required_state": state, "state_result": result,
                             "required_state_value": literal,
                             "caller_sources": [{"path": source, "line": dispatch["line"]}],
                             "sources": claim["sources"]})
            projected[workflow["id"]] = rows
    return {"preconditions": projected, "shared": dict(definitions), "invocation": invocation_context(shared, snapshot)}


SUBMISSION = re.compile(r"\bSBMJOB\s+CMD\((CALL\s+PGM\([\w/$#@]+\))\).*\bJOBQ\(([\w/$#@]+)\)", re.I)
SCHEDULE_COMMAND = re.compile(r"^\s*(?:ADDJOBSCDE|CHGJOBSCDE)\b", re.I)


def invocation_context(shared, snapshot):
    notes = [(path, snapshot.lines(path)) for path in snapshot.index()
             if PurePosixPath(path).suffix.lower() in {".md", ".txt"}]
    results = {}
    for submitter in shared.values():
        for node in source_nodes(submitter):
            if not (command := SUBMISSION.search(node["statement"] or "")):
                continue
            direct, queue = command.groups()
            for invocation in node.get("invocations", []):
                target = shared.get(invocation["target"])
                if not target:
                    continue
                prefix = PurePosixPath(target["path"]).parts[0]
                docs = [(path, i, line) for path, lines in notes if PurePosixPath(path).parts[0] == prefix
                        for i, line in enumerate(lines, 1)]
                direct_notes = [{"path": path, "line": i} for path, i, line in docs if direct.casefold() in line.casefold()]
                scheduler_notes = [ref for w in shared.values() for n in source_nodes(w)
                                   if SCHEDULE_COMMAND.search(n["statement"] or "") and
                                   direct.casefold() in n["statement"].casefold() for ref in refs([n])]
                wrapper = member(submitter["path"])
                results[target["id"]] = {
                    "direct": {"mode": "synchronous", "command": direct, "sources": direct_notes or refs([node])},
                    "submission": {"mode": "asynchronous", "workflow": submitter["id"], "queue": queue,
                                   "sources": refs([node])},
                    "scheduler": {"implemented": bool(scheduler_notes), "runtime_configuration_verified": False,
                                  "sources": scheduler_notes},
                    "text": (f"Run {direct} directly for synchronous execution, or use {wrapper} to submit it "
                             f"asynchronously to {queue}. " + ("A job schedule command is present. " if scheduler_notes else
                             "No job schedule command was found in the ingested workflows. ") + "The automated "
                             f"schedule and runtime initiation configuration are unverified."),
                }
    return results


def effective_narratives(narratives, projection):
    result = dict(narratives)
    for ident, rows in projection["preconditions"].items():
        if ident in result:
            note = result[ident]
            result[ident] = {**note, "prerequisites": [*rows, *(r for r in note["prerequisites"] if r["owner"] == "local")]}
    for ident, context in projection["invocation"].items():
        if ident in result:
            note = result[ident]
            result[ident] = {**note, "trigger": context["text"], "prerequisites": [
                r for r in note["prerequisites"] if not re.search(r"\binvok\w+\b.*\b(operator|scheduler)\b", r["text"], re.I)]}
    return result


def publication(workflow, narrative, projection):
    """Use the same prerequisite and trigger objects in both machine-readable outputs."""
    ident = workflow["id"]
    rows = (narrative or {}).get("prerequisites", [])
    local = [{**row, "id": f'{ident}_local_check_{index}'} if "id" not in row else row
             for index, row in enumerate(rows, 1)]
    return {"preconditions": local, "invocation_context": projection["invocation"].get(ident),
            "shared_preconditions": projection["shared"].get(ident, [])}


def validate_publication(projection, contracts, site_workflows, assets, citation):
    """Validate the finished output, including text and links as parsed from the HTML."""
    from html.parser import HTMLParser

    class EvidenceHTML(HTMLParser):
        def __init__(self, data):
            super().__init__()
            self.elements, self.links, self.ids = {}, set(), set()
            self.current = None
            self.feed(data.decode("utf-8"))

        def handle_starttag(self, tag, attrs):
            attributes = dict(attrs)
            if ident := attributes.get("id"):
                self.ids.add(ident)
            if tag == "p" and ident:
                self.current = ident
                self.elements[ident] = ""
            if tag == "a" and (href := attributes.get("href")):
                self.links.add(href)

        def handle_endtag(self, tag):
            if tag == "p":
                self.current = None

        def handle_data(self, text):
            if self.current:
                self.elements[self.current] += text

    indexed = {row["id"]: row for row in site_workflows}
    html = {w["page"]: EvidenceHTML(assets.get(w["page"], b"")) for w in contracts}
    expected_workflows = set(projection["preconditions"]) | set(projection["invocation"]) | set(projection["shared"])
    errors = []
    if len(indexed) != len(contracts) or not expected_workflows <= indexed.keys():
        errors.append("Workflow identity coverage")

    def verify_page(page, record, text, links=()):
        rendered = html[page]
        sources = [citation(ref["path"], ref["line"]) for ref in record.get("sources", [])]
        if rendered.elements.get(record["id"]) != text:
            errors.append(f"{record['id']}: rendered wording")
        for target in [*links, *sources]:
            if not target or target not in rendered.links:
                errors.append(f"{record['id']}: missing rendered evidence link {target}")
            elif "#" in target:
                target_page, anchor = target.split("#", 1)
                if target_page in html and anchor not in html[target_page].ids:
                    errors.append(f"{record['id']}: unresolved workflow evidence link {target}")

    for workflow in contracts:
        ident, page = workflow["id"], workflow["page"]
        rows = workflow["preconditions"]
        narrative = workflow.get("narrative", {})
        shared = workflow["shared_preconditions"]
        context = workflow["invocation_context"]
        if any(indexed.get(ident, {}).get(field) != workflow[field]
               for field in ("preconditions", "invocation_context", "shared_preconditions")):
            errors.append(f"{ident}: site and canonical prerequisite parity")
        if narrative.get("prerequisites", []) != rows:
            errors.append(f"{ident}: narrative and canonical prerequisite parity")
        expected = projection["preconditions"].get(ident, [])
        if expected and [row for row in rows if row["owner"] == "caller"] != expected:
            errors.append(f"{ident}: caller applicability and authorization coverage")
        if expected and any(row["kind"] == "authorization" and not any(
                raw["role"] == "authorization dependency"
                and (raw["caller"], raw["line"]) == (row["canonical_source"]["path"], row["canonical_source"]["line"])
                for raw in workflow["prerequisites"]) for row in expected):
            errors.append(f"{ident}: missing canonical caller relationship")
        if shared != projection["shared"].get(ident, []) or context != projection["invocation"].get(ident):
            errors.append(f"{ident}: shared or invocation source parity")
        graph = workflow["graph"] or {"nodes": [], "transitions": []}
        steps = {node["id"]: node for node in graph["nodes"] if node["source"]}
        available = html[page].ids
        if narrative:
            if (digest(encode(workflow["graph"])) != narrative["graph_sha256"] or ident + "_functional" not in available
                    or any(step not in steps or step not in available for section in
                           ("prerequisites", "stages", "outcomes", "transactions")
                           for item in narrative[section] for step in item["steps"])):
                errors.append(f"{ident}: workflow graph hash, narrative, or step reference")
        elif ident in expected_workflows:
            errors.append(f"{ident}: missing narrative")
        for row in rows:
            if row["owner"] == "local" and (not any(
                steps[step]["type"] == "decision" for step in row["steps"] if step in steps) or
                re.search(r"\b(operator|scheduler|invocation)\b", row["text"], re.I)):
                errors.append(f"{ident}: unsupported local prerequisite")
            verify_page(page, row, f'{row["owner"].capitalize()} · {row["text"]}',
                        [row[key] for key in ("orchestration", "authorization") if row.get(key)])
        for row in shared:
            verify_page(page, row, row["text"], [row["authorization"]] if row.get("authorization") else [])
        if context:
            if narrative.get("trigger") != context["text"] or workflow["triggers"] != [context["text"]]:
                errors.append(f"{ident}: invocation context is inconsistent with the trigger")
            if re.search(r"\b(?:typically|scheduled|nightly|operator)\b", narrative.get("trigger", ""), re.I):
                errors.append(f"{ident}: unsupported invocation schedule")
            verify_page(page, {"id": ident + "_invocation", "sources": [
                ref for key in ("direct", "submission", "scheduler") for ref in context[key]["sources"]]},
                context["text"], [context["submission"]["workflow"] + ".html"])
    counts = {"workflows": len(contracts), "narratives": sum(bool(w.get("narrative")) for w in contracts),
              "diagrams": sum(name.endswith(".dot") and name.startswith("workflow_") for name in assets),
              "nodes": sum(len((w["graph"] or {}).get("nodes", [])) for w in contracts),
              "transitions": sum(len((w["graph"] or {}).get("transitions", [])) for w in contracts),
              "caller_authorization": sum(any(r["kind"] == "authorization" for r in rows)
                                          for rows in projection["preconditions"].values()),
              "caller_claim_checks": sum(r.get("applies", False) for rows in projection["preconditions"].values() for r in rows),
              "caller_claim_exceptions": sum(r.get("applies") is False for rows in projection["preconditions"].values() for r in rows),
              "invocation_contexts": len(projection["invocation"])}
    return {"status": "FAIL" if errors else "PASS", "counts": counts, "errors": errors}
