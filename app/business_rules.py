"""Project accepted A3 rule findings onto the verified source and ownership models."""
import re
from collections import Counter, defaultdict
from html.parser import HTMLParser
from pathlib import PurePosixPath

from .business_rule_evidence import FlowEvidence, RESULT, branch_errors, compact, effects, qualify_decisions
from .discovery import PROGRAMS
from .store import digest, encode


BUSINESS = {"business policy and eligibility", "business calculation and financial",
            "authorization and approval", "data validation", "state transition and lifecycle"}
TECHNICAL = {"interface and integration", "operational and batch control", "technical processing and error handling",
             "data access and reporting selection"}
GENERIC = re.compile(r"^(?:[\w./ -]+ )?(?:(?:implementation|implemented|program|material|business|decision|validation|error handling|and)\s+)*(?:rules|guards|decision table|rule mapping)(?:\s+(?:in|implemented in|enforced by)\s+[\w.]+)?$", re.I)
BROAD_TITLE = re.compile(r"\b(?:rules? implemented by|validation rules|implemented decision rules|result-code mapping|guards? and (?:rc|error) mapping)\b", re.I)
INLINE_CITATION = re.compile(r"\s*\((?:R\d+|(?:lines?|steps?)\s+\d+)[^()\n]*\)", re.I)
SYSTEM_PREDICATE = re.compile(r"(?:\b(?:SQL(?:CODE|STATE)|FILE\s+STATUS)|%(?:ERROR|EOF))\b", re.I)
SQL_NO_DATA = re.compile(r"\bSQLCODE\s*=\s*100\b", re.I)
SYSTEM_HANDLING = re.compile(r"\b(?:SQL\s*(?:error|failure)|(?:read|lookup|select|write|insert|update|delete)\s+(?:fail\w*|errors?)|rollback|I/O error|infrastructure)\b", re.I)
CONTROL_ONLY = re.compile(r"\b(?:submission|job queue|batch control|operator menu|loop exit|function key|journal(?:ing)?)\b", re.I)
APPROVAL = re.compile(r"\b(?:authoriz\w*|approv\w*|access control|permissions?|privileg\w*)\b", re.I)
STATE = re.compile(r"\b(?:lifecycle|state transition|status transition|transition|reopen\w*|terminal state|set\b.{0,30}\bstatus)\b", re.I)
VALIDATION = re.compile(r"\b(?:validat\w*|require[sd]?|mandatory|invalid|format|duplicate|exists?|missing)\b", re.I)


def clean(text):
    return " ".join(INLINE_CITATION.sub("", text or "").split())


def unique(items):
    return list(dict.fromkeys(value for item in items if (value := clean(item))))


def meaningful(text, member_names=()):
    words = re.findall(r"\w+", text or "")
    return len(words) >= 2 and bool(re.search(r"[a-z]{2}", text, re.I)) and not (
        GENERIC.fullmatch(text) or BROAD_TITLE.search(text) or text.casefold() in member_names)


def canonical_title(claims, decisions, members):
    for title in (clean(claim.get("heading")) for claim in claims):
        if meaningful(title, members):
            return title
    for detail in (claim.get("detail") or {} for claim in claims):
        for field in ("purpose", "subfunction"):
            if meaningful(title := clean(detail.get(field)), members):
                return title
    if decisions:
        first = decisions[0]
        return f'{first["condition"]} → {first["action"]}'
    return next((text for claim in claims if meaningful(text := clean(claim["text"]), members)), "")


def classify(claims, evidence, calculations):
    details = [claim.get("detail") or {} for claim in claims]
    kinds = {detail.get("kind") for detail in details}
    semantics = " ".join(clean(value) for claim, detail in zip(claims, details) for value in
                         (claim.get("heading"), detail.get("purpose"), claim["text"]))
    predicates = [b["condition"] for d in details for b in d.get("branches", []) if b.get("condition")]
    system_checks = predicates and all(SYSTEM_PREDICATE.search(p) or SYSTEM_HANDLING.search(p) for p in predicates)
    if not any(ref["role"] == "direct" for ref in evidence):
        return "unresolved", "No directly verified executable source range supports this finding."
    if system_checks and not any(SQL_NO_DATA.search(p) for p in predicates) and (
            SYSTEM_HANDLING.search(semantics) or "control logic" in kinds):
        return "technical processing and error handling", "All described conditions check system or I/O outcomes."
    if "interface" in kinds:
        return "interface and integration", "The accepted finding describes an interface contract."
    if "operational" in {d.get("capability_type") for d in details} or (
            "business policy" not in kinds and CONTROL_ONLY.search(semantics)):
        return "operational and batch control", "The documented behavior controls execution or operations."
    if kinds == {"data lineage"}:
        return "technical processing and error handling", "The finding documents source-to-target mapping."
    if "business policy" in kinds or "business" in {d.get("capability_type") for d in details}:
        if predicates and APPROVAL.search(" ".join([*predicates, *(clean(c.get("heading")) for c in claims)])):
            return "authorization and approval", "The accepted decision describes authority or approval."
        if STATE.search(semantics) or any(d.get("transitions") for d in details):
            return "state transition and lifecycle", "The accepted decision depends on an evidenced state or transition."
        if calculations or any(d.get("formula") for d in details):
            return "business calculation and financial", "The finding has a formula or overlaps a documented calculation."
        if VALIDATION.search(semantics) and predicates:
            return "data validation", "The accepted decision validates a value, record, or input."
        if "business policy" in kinds and predicates:
            return "business policy and eligibility", "The accepted finding identifies a policy condition and resulting action."
    if kinds & {"technical processing", "control logic", "data lineage"}:
        return "technical processing and error handling", "The accepted finding describes a processing mechanism or control."
    return "unresolved", "The source evidence does not establish a business or technical classification at this scope."


def reclassify_keyed_selection(rule):
    """Exclude keyed report mechanics from business-policy counts absent a policy decision."""
    if not (rule.get("keyed_selection") and rule.get("decisions")):
        return False
    if not all(decision.get("condition_status") == "keyed iteration" and
               decision.get("outcome_status") == "source verified" for decision in rule["decisions"]):
        return False
    rule["classification"] = "data access and reporting selection"
    rule["classification_basis"] = (
        "The source verifies keyed record selection and report output; it does not establish a business eligibility policy.")
    rule["scope"], rule["scope_reason"] = rule_scope(rule["classification"], rule["operations"],
        rule["evidence"], rule["evidence"], rule["workflows"], rule["summary"])
    if not rule["capabilities"]:
        rule["capability_status"] = "not applicable"
        rule["capability_reason"] = "The source verifies a reporting selection mechanism without establishing a business capability."
    return True


def overlaps(ref, path, start, end):
    return ref["path"] == path and ref["start"] <= end and start <= ref["end"]


def evidence_for(claims, traces, sources, members, member_url, source_url):
    index = {}
    for claim in claims:
        for ref in traces.get(claim["id"], []):
            if ref["verification"] != "verified snapshot":
                continue
            path = ref["path"]
            for loc in ref.get("locations") or [{"start": ref["start"], "end": ref["end"], "role": "context"}]:
                start, end = loc["start"], loc["end"]
                if not (ref["start"] <= start <= end <= ref["end"] and path in sources
                        and start in sources[path] and end in sources[path]):
                    continue
                role = loc["role"]
                if role == "direct" and members[path]["kind"] not in PROGRAMS:
                    role = "definition"
                key = path, start, end, role
                entry = index.setdefault(key, {"path": path, "start": start, "end": end, "role": role,
                    "member": member_url(path), "first": source_url(path, start), "last": source_url(path, end),
                    "source_excerpt": "\n".join(sources[path].get(n, "") for n in range(start, end + 1)),
                    "findings": []})
                if claim["id"] not in entry["findings"]:
                    entry["findings"].append(claim["id"])
    return list(index.values())


def decision_rows(ident, claims, evidence):
    decisions = {}
    for claim in claims:
        for row in (claim.get("detail") or {}).get("branches", []):
            condition, action, outcome = (clean(row.get(key)) for key in ("condition", "action", "outcome"))
            if not condition or not action:
                continue
            key = condition, action, outcome
            entry = decisions.setdefault(key, {"id": ident + "-decision-" + digest(encode(key))[:16],
                "condition": condition, "action": action, "outcome": outcome or None,
                "findings": [], "evidence": [], "title_context": clean(claim.get("heading")),
                "context": " ".join([clean(claim.get("heading")), clean(claim["text"])])})
            entry["findings"].append(claim["id"])
            text = " ".join(row.get(k) or "" for k in ("condition", "action", "outcome"))
            spans = [(int(a), int(b or a)) for a, b in re.findall(r"(?:R\d+:\s*(?:lines?\s+)?|\blines?\s+)(\d+)\s*(?:[-–—]\s*(\d+))?", text, re.I)]
            cited = [ref for ref in evidence if ref["role"] == "direct" and claim["id"] in ref["findings"]]
            hits = [ref for ref in cited if any(ref["start"] <= a <= b <= ref["end"] for a, b in spans)]
            entry["evidence"].extend(ref["first"] for ref in (hits if hits and len({x["path"] for x in hits}) == 1 else cited))
    for entry in decisions.values():
        entry["findings"] = list(dict.fromkeys(entry["findings"]))
        entry["evidence"] = list(dict.fromkeys(entry["evidence"]))
        entry["evidence_scope"] = "verified finding span" if entry["evidence"] else "not evidenced"
    return list(decisions.values())


def rule_result_sources(claims, evidence, workflows, sources, member_url, source_url):
    """Corroborate a cited result assignment immediately outside an accepted range."""
    located, conditions = defaultdict(dict), {}
    actual = defaultdict(set)
    for flow in workflows:
        for node in (flow["graph"] or {}).get("nodes", []):
            if (source := node["source"]) and node.get("condition"):
                conditions[source["path"], source["line"]] = node["condition"]
            if (source := node["source"]) and (code := node.get("result")):
                path, line = source["path"], source["line"]
                located[path, code][line] = source
                if flow["operation"]:
                    actual[path, code].add(flow["operation"])
    supports = defaultdict(set)
    verified = {}
    for claim in claims:
        text = " ".join([claim["text"], *((claim.get("detail") or {}).get("outputs", []))])
        codes = set(re.findall(r"""['"]([A-Z][A-Z0-9_]{2,})['"]""", text))
        refs = [ref for ref in evidence if ref["role"] == "direct" and claim["id"] in ref["findings"]]
        for path in sorted({ref["path"] for ref in refs}):
            for code in sorted(codes):
                matches = located.get((path, code), {})
                if len(matches) != 1:
                    continue
                line = next(iter(matches))
                near = any(r["path"] == path and r["start"] - 2 <= line <= r["end"] + 2 for r in refs)
                if not near or line not in sources[path]:
                    continue
                supports[path].update(actual[path, code])
                verified[path, line, code] = {"code": code, "condition": conditions.get((path, line)),
                                             "path": path, "line": line, "url": source_url(path, line)}
                if not any(overlaps(ref, path, line, line) for ref in refs):
                    evidence.append({"path": path, "start": line, "end": line, "role": "direct",
                        "member": member_url(path), "first": source_url(path, line), "last": source_url(path, line),
                        "source_excerpt": sources[path][line], "findings": [claim["id"]],
                        "basis": f"Verified workflow source assigns the result {code} stated in the accepted finding."})
    return supports, list(verified.values())


def relationship_rows(claim_ids, direct, operations, prerequisite_references, result_owners):
    links = []
    for op in operations:
        role = None
        restricted = set(result_owners).intersection(op["implementing_source_members"])
        if claim_ids.intersection(op["findings"]) and (not restricted or any(op["id"] in result_owners[p] for p in restricted)):
            role = "direct ownership evidence"
        elif any(overlaps(ref, source["path"], source["line"], source["line"])
                 for ref in direct for source in prerequisite_references[op["id"]]):
            role = "shared caller checks"
        elif direct:
            for rel in [*op.get("relationships", []), *op.get("program_dependencies", [])]:
                if (rel.get("scope") == "shared prerequisite" or rel["role"] in
                        {"calculation dependency", "supporting validation"}) and any(
                            r["path"] == rel["path"] for r in direct):
                    role = rel["role"]
                    break
        if role:
            links.append({"id": op["id"], "module": op["module_id"], "title": op["title"], "url": op["location"],
                          "relationship": role, "workflows": op.get("workflow_ids", [])})
    return links


def implementation_context(document, direct, claim_ids, operation_links):
    def contains(path, line, end=None):
        return any(overlaps(ref, path, line, end or line) for ref in direct)

    accesses = [{"path": row["target_path"], "operation": row["operation"], "line": row["line"],
                 "program": row["program"]} for row in document["data_access"] if row["target_path"]
                and contains(row["program"], row["line"])]
    dependencies = [{"path": row["resolved"], "kind": row["category"], "caller": row["path"], "line": row["line"]}
                    for row in document["edges"] if row.get("resolved") and row.get("line") and
                    contains(row["path"], row["line"])]
    results = [{"code": r["code"], "condition": r["condition"], "path": r["path"], "line": r["result_line"]}
               for r in document["developer_maintenance"]["troubleshooting"]
               if claim_ids.intersection(r["rules"]) and contains(r["path"], r["result_line"])]
    implementations = {ref["path"] for ref in direct}
    workflows = []
    for flow in document.get("functional_workflows", []):
        same_owner = any(op["id"] == flow["operation"] for op in operation_links)
        if flow["path"] in implementations and (same_owner or not flow["operation"] or not operation_links):
            if not flow["graph"] or not any(
                    (s := n["source"]) and contains(s["path"], s["line"], s["end"]) for n in flow["graph"]["nodes"]):
                continue
            workflows.append({"id": flow["id"], "title": flow["title"], "url": flow["id"] + ".html",
                              "transaction": flow["transaction"]})
    calculations = [row for row in document.get("calculation_sites", [])
                    if contains(row["path"], row["line"], row.get("end"))]
    return accesses, dependencies, results, workflows, calculations


DETAIL_FIELDS = {"intent": "purpose", "applicability": "trigger", "preconditions": "preconditions", "inputs": "inputs",
                 "processing": "steps", "formulas": "formula", "outputs": "outputs", "exceptions": "exceptions",
                 "affected_data": "affected_data", "transitions": "transitions", "transaction_notes": "transaction_boundary"}
DETAIL_LABELS = {"intent": "Business intent", "applicability": "Applicability", "preconditions": "Preconditions",
                 "inputs": "Inputs", "processing": "Processing", "formulas": "Formulas and limits", "outputs": "Outcomes",
                 "exceptions": "Exceptions", "affected_data": "Affected data", "transitions": "Status transitions",
                 "transaction_notes": "Transaction notes"}


def detail_fields(claims):
    fields = defaultdict(list)
    for claim in claims:
        detail = claim.get("detail") or {}
        for target, field in DETAIL_FIELDS.items():
            values = detail.get(field)
            if isinstance(values, str):
                fields[target].append(values)
            elif target == "transitions" and values:
                fields[target].extend(" → ".join(value for k in ("condition", "action", "outcome")
                                                if (value := clean(row.get(k)))) for row in values)
            elif values:
                fields[target].extend(values)
    return {field: unique(fields[field]) for field in DETAIL_FIELDS}


def capability_links(features, operations, links, findings):
    capabilities = [{"id": f["id"], "name": f["name"], "basis": "accepted business feature",
                     "operations": [op["id"] for op in links]}
                    for f in features if f["kind"] == "business" and f["name"].casefold() != "functionality unresolved"
                    and findings.intersection(f["rules"])]
    if capabilities:
        return capabilities, "confirmed", "The rule belongs to an accepted, named business feature."
    by_id = {o["id"]: o for o in operations}
    for link in links:
        owner = by_id[link["id"]]
        if link["relationship"] == "shared caller checks" or not owner.get("purpose"):
            continue
        supporting = [f for f in features if f["kind"] == "business" and f["name"].casefold() != "functionality unresolved"
                      and set(owner["findings"]).intersection(f["units"])]
        if len(supporting) == 1:
            feature = supporting[0]
            capability = {"id": feature["id"], "name": feature["name"], "basis": "accepted feature on the implementing operation"}
        else:
            capability = {"id": owner["id"] + "-capability", "name": clean(owner["purpose"][0]),
                          "basis": "accepted functional purpose of the source-linked operation"}
        if meaningful(capability["name"]):
            capabilities.append({**capability, "operations": [owner["id"]]})
    if capabilities:
        return capabilities, "confirmed", "Capability derived from verified operation ownership and accepted functional metadata."
    reason = ("The evidenced caller control spans multiple operations and no single accepted business feature identifies its purpose."
              if links else "No accepted business feature can be connected to this finding through a verified canonical operation.")
    return [], "unresolved", reason


def rule_scope(classification, operations, direct, evidence, workflows, summary):
    if classification == "unresolved":
        if direct:
            reason = "Executable evidence is present, but it does not establish a business or control classification at the cited scope."
        elif evidence:
            reason = "The finding is supported by context or declarations without a verified executable decision range."
        elif any(re.search(r"\b(?:no material|no business)\b", text, re.I) for text in summary):
            reason = "The original finding reports absence of a business decision and supplies no directly verified rule evidence."
        else:
            reason = "The proposed behavior lacks executable source evidence and requires source review before publication as a confirmed rule."
        return "unresolved review", reason
    if operations:
        return "operation", "The operation links identify direct implementation or a verified supporting relationship."
    if classification == "interface and integration":
        return "application interface", "The evidence documents an interface or dispatch declaration shared at application level."
    if classification == "operational and batch control":
        return "application operations", "The evidence controls application entry, job execution, or environment administration."
    if classification == "technical processing and error handling":
        return "shared technical control", "The source governs technical processing without an evidenced business-operation assignment."
    if classification == "data access and reporting selection":
        return "shared technical control", "The source proves data selection and reporting behavior without establishing a business eligibility policy."
    return "unresolved ownership", "The executable evidence establishes a business decision, but neither canonical ownership nor shared caller evidence identifies an operation."


def related_rule_controls(ident, findings, evidence, document, sources, member_url, source_url):
    from .business_rule_evidence import cite_nodes
    from .rule_correlations import exit_binding, linked

    paths = {ref["path"] for ref in evidence}
    workflows = [w for w in document.get("functional_workflows", []) if w["graph"] and w["path"] in paths]
    text = " ".join(f'{c.get("heading") or ""} {c["text"]}' for c in findings)
    ids = [c["id"] for c in findings]
    records, classification = [], None
    for workflow in workflows:
        flow = FlowEvidence(workflow)
        if not any(e["role"] == "direct" for e in evidence) and re.search(r"\b(?:C[AF]|PF|F)\d\d?\b", text, re.I):
            if binding := exit_binding(flow, document, sources, text):
                summary, nodes, external = binding
                citations = cite_nodes(nodes, evidence, evidence, sources, source_url, ids)
                for ref in external:
                    path, line = ref["path"], ref["line"]
                    first = source_url(path, line)
                    evidence.append({"path": path, "start": line, "end": line, "role": "corroborating",
                        "member": member_url(path), "first": first, "last": first, "source_excerpt": sources[path][line],
                        "findings": ids, "basis": ref["kind"]})
                    citations.append(first)
                records.append((nodes[0]["condition"], "Leave the input loop", summary, citations, external))
                classification = "operational and batch control"
                break
        if not any(e["role"] == "direct" for e in evidence) and re.search(r"\bvalidat\w*\b", text, re.I):
            incoming = [(w, n) for w in workflows if w["path"] != workflow["path"] for n in w["graph"]["nodes"]
                        if any(x["target"] == workflow["path"] for x in n.get("invocations", []))]
            if not incoming:
                continue
            for guard in flow.nodes.values():
                if not guard.get("condition"):
                    continue
                arm = flow.arm(guard)
                moves = [n for n in arm if re.match(r"^MOVE\s+['\"]", n["statement"] or "", re.I)]
                if not moves:
                    continue
                call = incoming[0][1]
                citations = cite_nodes([call, guard, *moves, *(n for n in arm if n["type"] == "return")],
                                       evidence, evidence, sources, source_url, ids)
                external = [{"path": call["source"]["path"], "line": call["source"]["line"], "kind": "bound validation call"}]
                for path in sorted(linked(document, workflow["path"])):
                    for line, statement in sources.get(path, {}).items():
                        if re.match(r"^\s*(?:01|05)\s+", statement) and any(
                                token in statement for token in re.findall(r"\b[\w]+-[\w-]+\b", guard["condition"])):
                            first = source_url(path, line)
                            if not any(e["first"] == first for e in evidence):
                                evidence.append({"path": path, "start": line, "end": line, "role": "corroborating",
                                    "member": member_url(path), "first": first, "last": first, "source_excerpt": statement,
                                    "findings": ids, "basis": "fixed-width input declaration"})
                            external.append({"path": path, "line": line, "kind": "fixed-width input declaration"})
                            citations.append(first)
                records.append((guard["condition"], " ".join(n["statement"] for n in moves), " ".join(effects(arm)), citations, external))
            if records:
                classification = "data validation"
                break
    return ([{"id": ident + "-decision-" + digest(encode([condition, action]))[:16],
             "condition": condition, "action": action, "outcome": outcome, "findings": ids, "evidence": citations,
             "outcome_evidence": citations, "cross_member_evidence": external,
             "outcome_reason": "Executable statements and the linked member establish this local behavior.",
             "outcome_status": "source verified", "condition_status": "cross-member correlation",
             "caller_effect": "not evidenced", "authored_outcome": None,
             "source_effects": [], "branch_paths": []}
             for condition, action, outcome, citations, external in records], classification)


def build_catalog(document, modules, operations, sources, members, member_url, source_url, finding_links):
    claims = {c["id"]: c for section in document["sections"] for c in section["claims"]}
    traces = {t["claim_id"]: t["evidence"] for t in document["traceability"]}
    module_index = {m["id"]: m for m in modules}
    prerequisites = document.get("workflow_prerequisites", {}).get("preconditions", {})
    prerequisite_references = defaultdict(list)
    for flow in document.get("functional_workflows", []):
        for record in prerequisites.get(flow["id"], []):
            prerequisite_references[flow["operation"]].extend(record["sources"])
    member_names = {row["member"].casefold() for row in members.values()}
    result, observations = [], []
    for ident, legacy in sorted(document.get("rules", {}).items()):
        findings = [claims[key] for key in legacy["claim_ids"]]
        ids = {c["id"] for c in findings}
        evidence = evidence_for(findings, traces, sources, members, member_url, source_url)
        if not any(ref["role"] == "direct" for ref in evidence) and all(
                re.search(r"\bno\s+(?:material\s+)?business\s+(?:decision|rule)", c["text"], re.I) for c in findings):
            observations.append({"id": ident, "title": canonical_title(findings, [], member_names),
                "scope": "program responsibility observation", "text": [c["text"] for c in findings],
                "findings": [{"id": c["id"], "url": finding_links.get(c["id"])} for c in findings], "evidence": evidence})
            continue
        related, qualified_class = related_rule_controls(ident, findings, evidence, document, sources, member_url, source_url)
        direct = [ref for ref in evidence if ref["role"] == "direct"]
        capable = [claim for claim in findings if any(claim["id"] in ref["findings"] for ref in direct)]
        result_owners, verified_codes = rule_result_sources(capable, evidence, document.get("functional_workflows", []),
                                                           sources, member_url, source_url)
        direct = [ref for ref in evidence if ref["role"] == "direct"]
        flows = document.get("functional_workflows", [])
        decisions = related or qualify_decisions(ident, decision_rows(ident, capable, evidence), capable,
                                               evidence, flows, sources, source_url, document, member_url)
        operations_for_rule = relationship_rows(ids, direct, operations, prerequisite_references, result_owners)
        access, dependencies, codes, workflows, calculations = implementation_context(document, direct, ids, operations_for_rule)
        codes = list({(r["path"], r["line"], r["code"]): r for r in [*verified_codes, *codes]}.values())
        classification, reason = classify(capable, evidence, calculations)
        if qualified_class:
            classification, reason = qualified_class, "Verified executable control is corroborated by a source-linked member."
        elif classification == "unresolved" and any(d["outcome_status"] == "source verified" for d in decisions):
            if all(SYSTEM_PREDICATE.search(d["condition"]) and not SQL_NO_DATA.search(d["condition"]) for d in decisions):
                classification, reason = "technical processing and error handling", "Verified conditions check SQL execution outcomes."
            else:
                classification, reason = "data validation", "Executable predicates and their verified local effects establish validation."
        elif classification == "unresolved":
            from .rule_correlations import linked

            controls = {"title": "", "classification": "data validation", "evidence": evidence, "operations": operations_for_rule}
            key = keyed_selection_key(controls)
            if key and any(PurePosixPath(r["path"]).stem.upper() == key[3] and r["path"] in linked(document, key[1])
                           and re.search(r"\bK\s+\w+\s*$", r["source_excerpt"], re.M) for r in evidence):
                classification, reason = ("data access and reporting selection",
                                          "The source verifies keyed record selection and reporting output; it does not establish business eligibility policy.")
        if not operations_for_rule and classification in BUSINESS and any(
                w["id"] == flow["id"] and not flow["operation"] and flow["graph"] and any(
                    node["type"] == "loop" for node in flow["graph"]["nodes"])
                for w in workflows for flow in flows):
            classification, reason = "operational and batch control", "The verified shared workflow contains an application processing loop without a business-operation assignment."
        title = canonical_title(capable or findings, decisions, member_names)
        if related and qualified_class == "operational and batch control" and re.search(r"\bunverified\b", title, re.I):
            title = f'Exit the input loop when {related[0]["condition"]} is set'
        fields = detail_fields(capable)
        related_modules = {op["module"] for op in operations_for_rule} or {
            m["id"] for m in modules if direct and ids.intersection(m.get("claims", []))}
        capabilities, capability_status, capability_reason = capability_links(document["features"], operations, operations_for_rule, ids)
        scope, scope_reason = rule_scope(classification, operations_for_rule, direct, evidence, workflows, [f["text"] for f in findings])
        if classification in BUSINESS and len(operations_for_rule) > 1 and all(
                op["relationship"] == "shared caller checks" for op in operations_for_rule):
            scope, scope_reason = "cross-cutting control", "Shared caller guards govern dispatch for the linked operations."
            capability_status, capability_reason = "confirmed", scope_reason
            capabilities = [{"id": ident + "-shared-capability", "name": "Shared caller controls", "basis": scope_reason,
                             "operations": [o["id"] for o in operations_for_rule]}]
        if classification not in BUSINESS and not capabilities:
            capability_status, capability_reason = "not applicable", "A business capability is not required for this scope."
        limitations = unique(value for c in capable for value in (c.get("detail") or {}).get("limitations", []))
        missing = []
        if not direct:
            missing.append("No verified executable finding span. See the preserved original finding for review.")
        if scope in {"unresolved ownership", "unresolved review"}:
            missing.append(scope_reason)
        if capability_status == "unresolved":
            missing.append(capability_reason)
        if not title:
            title = "Rule title awaiting source-supported review"
            missing.append("A meaningful rule title requires review.")
        if classification in BUSINESS and not decisions:
            missing.append("The accepted finding does not isolate a condition and resulting action.")
        statuses = {key: "documented in accepted finding" if values else "not evidenced" for key, values in fields.items()}
        for key, values in (("decision_logic", decisions), ("data_model", access), ("workflow", workflows),
                            ("return_codes", codes), ("calculation_sites", calculations), ("operations", operations_for_rule)):
            statuses[key] = "evidenced" if values else "not evidenced"
        if classification in {"operational and batch control", "technical processing and error handling"} and not calculations:
            statuses["calculation_sites"] = "not applicable to the documented control"
        result.append({"id": ident, "title": title, "url": f"business_rule_index.html#{ident}",
            "comparison_title": next((c["heading"] for c in findings if c.get("heading")), title),
            "classification": classification, "classification_basis": reason,
            "scope": scope, "scope_reason": scope_reason, "capability_status": capability_status, "capability_reason": capability_reason,
            "evidence_status": "direct finding evidence" if direct else "unresolved",
            "qualification": "Assembly checks source coordinates and links. Interpretation comes from accepted A3 findings.",
            "summary": unique(c["text"] for c in capable), **fields, "field_status": statuses, "decisions": decisions,
            "domains": unique((c.get("detail") or {}).get("domain") for c in capable),
            "modules": [{"id": key, "name": module_index[key]["name"], "url": module_index[key]["page"]}
                        for key in sorted(related_modules) if key in module_index],
            "capabilities": capabilities, "operations": operations_for_rule, "workflows": workflows,
            "implementations": [{"path": p, "url": member_url(p)} for p in sorted({r["path"] for r in direct})],
            "evidence": evidence, "dependencies": [{**d, "url": member_url(d["path"])} for d in dependencies],
            "data_model": [{**access, "url": member_url(access["path"])} for access in access],
            "return_codes": [{**r, "url": source_url(r["path"], r["line"])} for r in codes],
            "calculation_sites": [{"id": r["id"], "expression": r["expression"], "path": r["path"],
                                   "source": source_url(r["path"], r["line"])} for r in calculations],
            "findings": [{"id": c["id"], "url": finding_links.get(c["id"])} for c in findings],
            "limitations": limitations, "review_findings": missing})
    catalog = reconcile(result)
    keyed_aliases = verify_keyed_rules(catalog["rules"], document, sources, member_url, source_url)
    for rule in catalog["rules"]:
        reclassify_keyed_selection(rule)
    decision_aliases, dispositions = canonical_decisions(catalog["rules"])
    by_id = {rule["id"]: rule for rule in catalog["rules"]}
    owner = {decision["id"]: rule["id"] for rule in catalog["rules"] for decision in rule["decisions"]}
    for pair in catalog["duplicate_candidates"]:
        a, b = pair["ids"]
        if any(owner.get(ref["id"]) == target for source, target in ((a, b), (b, a))
               for ref in by_id[source]["decision_references"]):
            pair.update(disposition="linked to canonical child decisions",
                        basis="The broader rule references the shared source decision anchors instead of publishing duplicate decisions.")
    return {**catalog, "program_observations": observations, "decision_aliases": {**keyed_aliases, **decision_aliases},
            "decision_dispositions": [*dispositions, *({"removed": a, "canonical": b, "reason": "Replaced by verified keyed iteration."}
                                                       for a, b in keyed_aliases.items())]}


def verify_keyed_rules(rules, document, sources, member_url, source_url):
    from .business_rule_evidence import cite_nodes
    from .rule_correlations import keyed_iteration, linked

    aliases = {}
    workflows = [FlowEvidence(w) for w in document.get("functional_workflows", []) if w["graph"]]
    for rule in rules:
        if not (key := keyed_selection_key(rule)):
            continue
        path = key[1]
        proof = next(((flow, evidence) for flow in workflows for declaration in sorted(linked(document, path))
                      if (evidence := keyed_iteration(flow, path, declaration, sources))), None)
        if not proof:
            continue
        flow, contract = proof
        rule["keyed_selection"] = contract
        findings = [f["id"] for f in rule["findings"]]
        anchors = cite_nodes([flow.nodes[id] for id in [contract["position"], contract["initial_read"], contract["loop"],
                            *contract["body"], *contract["exit"]]], rule["evidence"], rule["evidence"], sources, source_url, findings)
        for source in contract["declarations"]:
            p, n = source["path"], source["line"]
            url = source_url(p, n)
            if not any(ref["first"] == url for ref in rule["evidence"]):
                rule["evidence"].append({"path": p, "start": n, "end": n, "role": "corroborating", "first": url,
                    "last": url, "member": member_url(p), "source_excerpt": sources[p][n], "findings": findings})
            anchors.append(url)
        old = rule["decisions"]
        records = [
            (f'{contract["operand"]} supplied for DDS key {", ".join(contract["keys"])} and a matching record is available',
             f'Position {contract["file"]} with SETLL and read matching records with READE.',
             f'While the file reports no EOF, process the current record ({", ".join(contract["output"])}), read again, and recheck EOF.'),
            (f'{contract["file"]} reports EOF after the initial or repeated read', "Take the loop exit.",
             "The current read produces no additional loop-body processing.")
        ]
        rule["decisions"] = [{"id": f'{rule["id"]}-keyed-{n}', "condition": condition, "action": action, "outcome": outcome,
            "outcome_status": "source verified", "condition_status": "keyed iteration",
            "outcome_reason": "The keyed declaration, DDS definition and loop edges establish this selection.",
            "caller_effect": "not evidenced", "evidence": list(dict.fromkeys(anchors)), "outcome_evidence": list(dict.fromkeys(anchors)),
            "source_effects": [], "branch_paths": [], "findings": findings}
            for n, (condition, action, outcome) in enumerate(records)]
        for d in old:
            exit_case = re.search(r"\b(?:immediately|no|end|termination)\b", d["condition"] + " " + d["outcome"], re.I)
            aliases[d["id"]] = rule["decisions"][bool(exit_case)]["id"]
        rule["review_findings"] = [r for r in rule["review_findings"] if not re.search(r"condition and", r)]
    return aliases


def atomic_result_key(rule):
    if len(rule["decisions"]) != 1 or rule["classification"] == "unresolved":
        return None
    decision = rule["decisions"][0]
    codes = set(RESULT.findall(decision["action"]))
    verified = [tuple(r) for r in decision.get("source_effects", []) if r[2] in codes]
    coordinates = set(verified) or {(r["path"], r["line"], r["code"]) for r in rule["return_codes"] if r["code"] in codes}
    if len(coordinates) != 1 or not re.search(r"\breturn\b", decision["action"], re.I):
        return None
    return (rule.get("comparison_title", rule["title"]).casefold(), next(iter(coordinates)),
            tuple(sorted(op["id"] for op in rule["operations"])))


def keyed_selection_key(rule):
    """Identify the same IBM i keyed selection through identical SETLL and READE evidence."""
    direct = [r for r in rule["evidence"] if r["role"] == "direct"]
    if not direct or rule["classification"] == "unresolved":
        return None
    statements = set()
    for ref in direct:
        for offset, line in enumerate(ref["source_excerpt"].splitlines()):
            for match in re.finditer(r"""\b(setll|reade)\s*(\([^;\n]+\))\s+([\w$#@]+)""", line, re.I):
                statements.add((ref["path"], ref["start"] + offset, match[1].upper(), compact(match[2]), match[3].upper()))
    keys = {(path, argument, target) for path, _, _, argument, target in statements}
    if len(keys) != 1 or {x[2] for x in statements} != {"SETLL", "READE"}:
        return None
    path, argument, target = next(iter(keys))
    return ("keyed selection", path, argument, target,
            tuple(sorted((line, opcode) for _, line, opcode, _, _ in statements)),
            tuple(sorted(op["id"] for op in rule["operations"])))


def merge_atomic_rule(target, source):
    list_fields = (*DETAIL_FIELDS, "summary", "decisions", "domains", "modules", "capabilities", "operations",
                   "workflows", "implementations", "evidence", "dependencies", "data_model", "return_codes",
                   "calculation_sites", "findings", "limitations", "review_findings")
    for key in list_fields:
        values = {encode(value): value for value in [*target[key], *source[key]]}
        target[key] = list(values.values())
    for key, value in source["field_status"].items():
        if target["field_status"][key] == "not evidenced" and value != "not evidenced":
            target["field_status"][key] = value
    if target.get("capability_status") != "confirmed" and source.get("capability_status") == "confirmed":
        target["capability_status"] = source["capability_status"]
        target["capability_reason"] = source["capability_reason"]


def compare_duplicate(first, second):
    def profile(rule):
        scope = [op["id"] for op in rule["operations"]]
        return {"conditions": sorted({d["condition"] for d in rule["decisions"]}),
                "triggers": rule["applicability"], "operations": scope,
                "outcomes": sorted({d["outcome"] for d in rule["decisions"]}),
                "affected_data": rule["affected_data"], "members": [r["path"] for r in rule["implementations"]],
                "evidence": [r["first"] for r in rule["evidence"] if r["role"] == "direct"],
                "effects": sorted({tuple(x) for d in rule["decisions"] for x in d.get("source_effects", [])})}

    a, b = profile(first), profile(second)
    sql_a = {(d["sql_origin"]["operation"], tuple(d["sql_origin"]["targets"])) for d in first["decisions"] if d.get("sql_origin")}
    sql_b = {(d["sql_origin"]["operation"], tuple(d["sql_origin"]["targets"])) for d in second["decisions"] if d.get("sql_origin")}
    left, right = set(a["effects"]), set(b["effects"])
    differences = [{"path": p, "line": n, "effect": value} for p, n, value in sorted(left ^ right)]
    if sql_a and sql_b and not sql_a.intersection(sql_b):
        disposition = "retained with distinct verified effects"
        basis = "The diagnostics follow different SQL statements and data sources. The diagnostic predicates do not identify the same decision."
    elif left and right and differences:
        disposition = "retained with distinct verified effects"
        basis = "The evidenced branch assignments or executable effects differ; the differing source statements are recorded."
    elif set(a["operations"]) != set(b["operations"]) and a["operations"] and b["operations"]:
        disposition = "retained with distinct operation scope"
        basis = "The verified owning or supporting operation links differ."
    else:
        disposition = "SME review required"
        basis = ("The evidence establishes overlap, but does not establish identical applicability and outcomes or a distinct verified branch. "
                 "Both IDs and their findings are retained for review.")
    return {"ids": [first["id"], second["id"]], "disposition": disposition, "basis": basis,
            "verified_effect_differences": differences, "comparison": {first["id"]: a, second["id"]: b}}


def same_decision_scope(first, second):
    """Identify equivalent decisions and narrower accounts of a verified decision."""
    def controls(rule):
        nontechnical = set()
        authored = set()
        branch_lines = set()
        for decision in rule["decisions"]:
            condition = decision["condition"]
            if SYSTEM_PREDICATE.search(condition) and not SQL_NO_DATA.search(condition):
                continue
            anchors = {tuple(effect) for effect in decision["source_effects"]}
            nontechnical.update(anchors)
            branch_lines.update((path, line) for path, line, _ in anchors)
            if decision["outcome_status"] != "not evidenced":
                quoted = set(RESULT.findall(decision["action"])) | set(RESULT.findall(decision["outcome"]))
                authored.update((compact(condition).replace("(", "").replace(")", ""), v) for v in quoted)
        return nontechnical, branch_lines, authored

    def scopes(rule):
        return {r["path"] for r in rule["implementations"]}, {op["id"] for op in rule["operations"]}

    paths, operations = scopes(first)
    others, other_operations = scopes(second)
    if not paths.intersection(others) or operations != other_operations:
        return None
    a, ab, ac = controls(first)
    b, bb, bc = controls(second)
    shared, lines, authored = a & b, ab & bb, ac & bc
    if shared and (a <= b or b <= a):
        same_heading = first.get("comparison_title") == second.get("comparison_title")
        exact_default = all(any(p.get("edge") == "default" and
                                {tuple(effect) for effect in d["source_effects"]}.intersection(shared)
                                for d in r["decisions"] for p in d.get("branch_paths", [])) for r in (first, second))
        if len(lines) >= 2 or (a == b and operations and len(shared) >= 1 and
                              (same_heading or exact_default or all(len(r["decisions"]) <= 3 for r in (first, second)))):
            return "Same verified non-technical branch effects and operation scope. Additional SQL branches or explanatory detail are retained.", sorted(lines)
        if same_heading and operations:
            return "Same named decision and verified branch effect in the same operation.", sorted(lines)
    if len(authored) >= 2 and (ac <= bc or bc <= ac):
        return ("The overlapping executable scopes report the same predicates and assigned values. "
                "The narrower or differently worded account is retained as evidence."), []
    direct_a = [ref for ref in first["evidence"] if ref["role"] == "direct"]
    direct_b = [ref for ref in second["evidence"] if ref["role"] == "direct"]
    overlap = sorted({(a_ref["path"], max(a_ref["start"], b_ref["start"]),
                       min(a_ref["end"], b_ref["end"]))
                      for a_ref in direct_a for b_ref in direct_b
                      if a_ref["path"] == b_ref["path"] and
                      max(a_ref["start"], b_ref["start"]) <= min(a_ref["end"], b_ref["end"])})
    summaries_a = set(re.findall(r"\w+", " ".join(first["summary"]).casefold()))
    summaries_b = set(re.findall(r"\w+", " ".join(second["summary"]).casefold()))
    summary_similarity = len(summaries_a & summaries_b) / len(summaries_a | summaries_b) if summaries_a | summaries_b else 0
    if (first.get("comparison_title") == second.get("comparison_title") and operations and
            paths == others and overlap and summaries_a != summaries_b and summary_similarity >= 0.35):
        return ("Same titled rule, exact operation and implementation scope, and overlapping verified source range. "
                "The canonical record retains both findings and all verified details."), overlap
    return None


def decision_signature(decision):
    sql = decision.get("sql_origin")
    effects = tuple(tuple(effect) for effect in decision.get("source_effects", []))
    if sql:
        return ("sql", sql["path"], sql["line"], compact(decision["condition"]), effects)
    if effects and decision.get("branch_paths"):
        return ("branch", compact(decision["condition"]), effects)
    return None


def within_rule_signature(decision):
    signature = decision_signature(decision)
    if signature is not None:
        return signature
    if decision["outcome_status"] == "accepted finding" and decision["outcome_evidence"]:
        return ("finding", compact(decision["condition"]), compact(decision["action"]), compact(decision["outcome"]),
                tuple(sorted(decision["outcome_evidence"])))
    return None


def canonical_decisions(rules):
    """Retain one executable decision per scope, linking overlapping summaries."""
    aliases, dispositions, index = {}, [], defaultdict(list)
    for rule in rules:
        kept = {}
        rule["decision_references"] = []
        for decision in rule["decisions"]:
            signature = within_rule_signature(decision)
            if signature is not None and signature in kept:
                primary = kept[signature]
                aliases[decision["id"]] = primary["id"]
                primary["findings"] = sorted(set(primary["findings"]) | set(decision["findings"]))
                primary["evidence"] = list(dict.fromkeys([*primary["evidence"], *decision["evidence"]]))
                dispositions.append({"removed": decision["id"], "canonical": primary["id"], "reason": "Same source branch and immediate effects within the rule."})
            else:
                kept[signature if signature is not None else decision["id"]] = decision
        rule["decisions"] = list(kept.values())
        scope = tuple(sorted(o["id"] for o in rule["operations"]))
        if scope:
            for signature, decision in kept.items():
                if isinstance(signature, tuple) and signature[0] != "finding":
                    index[scope, signature].append((len(kept), rule["id"], rule, decision))
    for rows in index.values():
        if len(rows) < 2:
            continue
        rows.sort(key=lambda row: row[:2])
        primary = rows[0][3]
        for _, _, rule, duplicate in rows[1:]:
            rule["decisions"].remove(duplicate)
            rule["decision_references"].append({"id": primary["id"], "condition": primary["condition"]})
            aliases[duplicate["id"]] = primary["id"]
            dispositions.append({"removed": duplicate["id"], "canonical": primary["id"],
                                 "reason": "The operation summary links to the same executable decision in its narrower rule."})
    for alias, target in list(aliases.items()):
        while target in aliases:
            target = aliases[target]
        aliases[alias] = target
    return aliases, dispositions


def reconcile(rules):
    """Merge one-result decisions at the same verified assignment and review other overlaps."""
    index, seen = defaultdict(list), {}
    aliases, canonical = {}, []
    consolidations = []
    for rule in rules:
        for ref in rule["evidence"]:
            if ref["role"] == "direct":
                index[ref["path"]].append((ref["start"], ref["end"], rule))
        atomic, keyed = atomic_result_key(rule), keyed_selection_key(rule)
        key = ("atomic", atomic) if atomic else ("keyed", keyed) if keyed else None
        if key is not None and key in seen:
            primary = seen[key]
            aliases[rule["id"]] = primary["id"]
            detail = ({"basis": "Same titled single decision, verified result assignment and operation scope.",
                       "path": atomic[1][0], "line": atomic[1][1], "result": atomic[1][2]} if atomic else
                      {"basis": "Same titled keyed selection, with identical SETLL and READE statements, operand, and operation scope.",
                       "path": keyed[1], "selector": keyed[2], "file": keyed[3], "statements": keyed[4]})
            consolidations.append({"alias": rule["id"], "canonical": primary["id"], **detail})
            merge_atomic_rule(primary, rule)
        else:
            canonical.append(rule)
            if key is not None:
                seen[key] = rule
    candidates = set()
    for spans in index.values():
        spans.sort(key=lambda item: (item[0], item[1], item[2]["id"]))
        for position, (_, end, rule) in enumerate(spans):
            for first, _, other in spans[position + 1:]:
                if first > end:
                    break
                if rule["id"] == other["id"]:
                    continue
                same_title = rule.get("comparison_title", rule["title"]).casefold() == other.get("comparison_title", other["title"]).casefold()
                lhs = {(compact(d["condition"]), compact(d["action"])) for d in rule["decisions"]}
                rhs = {(compact(d["condition"]), compact(d["action"])) for d in other["decisions"]}
                exact_a = {k for d in rule["decisions"] if (k := decision_signature(d))}
                exact_b = {k for d in other["decisions"] if (k := decision_signature(d))}
                sql_a = {compact(d["condition"].split(" after ", 1)[0]) for d in rule["decisions"] if d.get("sql_origin")}
                sql_b = {compact(d["condition"].split(" after ", 1)[0]) for d in other["decisions"] if d.get("sql_origin")}
                related_sql = sql_a.intersection(sql_b) and {o["id"] for o in rule["operations"]}.intersection(
                    o["id"] for o in other["operations"])
                if same_title or lhs.intersection(rhs) or exact_a.intersection(exact_b) or related_sql:
                    candidates.add(tuple(sorted((rule["id"], other["id"]))))
    by_id = {r["id"]: r for r in canonical}
    def resolve(ident):
        while ident in aliases:
            ident = aliases[ident]
        return ident

    for first, second in sorted(candidates):
        first, second = sorted((resolve(first), resolve(second)))
        if first == second:
            continue
        a, b = by_id[first], by_id[second]
        exact_a = {decision_signature(d) for d in a["decisions"]}
        exact_b = {decision_signature(d) for d in b["decisions"]}
        if exact_a and None not in exact_a and exact_a == exact_b and {o["id"] for o in a["operations"]} == {
                o["id"] for o in b["operations"]}:
            match = ("Same complete decision signatures, SQL origins and operation scope.", [])
        elif (exact_a - {None}) < (exact_b - {None}) or (exact_b - {None}) < (exact_a - {None}):
            match = None
        else:
            match = same_decision_scope(a, b)
        if match:
            basis, coordinates = match
            aliases[second] = first
            consolidations.append({"alias": second, "canonical": first, "basis": basis, "effect_coordinates": coordinates})
            merge_atomic_rule(by_id[first], by_id.pop(second))
    aliases = {alias: resolve(alias) for alias in aliases}
    for row in consolidations:
        row["canonical"] = aliases[row["alias"]]
    pairs = {tuple(sorted(aliases.get(item, item) for item in pair)) for pair in candidates}
    return {"schema": "1.1", "entry": "business_rule_index.html", "rules": list(by_id.values()),
            "aliases": aliases, "consolidations": consolidations,
            "duplicate_candidates": [compare_duplicate(by_id[a], by_id[b]) for a, b in sorted(pairs) if a != b]}


def validate_catalog(catalog, original, assets, sources, module_ids, operation_ids, workflows=(), source_url=None):
    class Markup(HTMLParser):
        def __init__(self, raw):
            super().__init__()
            self.anchors, self.links, self.fields = set(), set(), {}
            self.active = None
            self.feed(raw.decode("utf-8"))

        def handle_starttag(self, tag, attributes):
            attrs = dict(attributes)
            if attrs.get("id"):
                self.anchors.add(attrs["id"])
            if attrs.get("data-rule-field"):
                self.active = attrs["data-rule-field"]
                self.fields[self.active] = ""
            if tag == "a" and attrs.get("href"):
                self.links.add(attrs["href"])

        def handle_endtag(self, tag):
            if tag in {"p", "h3", "dd"}:
                self.active = None

        def handle_data(self, text):
            if self.active:
                self.fields[self.active] += text

    parsed = {}

    def page(path):
        if path not in parsed:
            parsed[path] = Markup(assets.get(path, b""))
        return parsed[path]

    def resolves(url):
        path, _, anchor = url.partition("#")
        return path in assets and (not anchor or anchor in page(path).anchors)

    issues = []
    rules = catalog["rules"]
    ids = {r["id"] for r in rules}
    aliases = catalog["aliases"]
    observations = catalog.get("program_observations", [])
    observation_ids = {r["id"] for r in observations}
    flow_evidence = {w["id"]: FlowEvidence(w) for w in workflows if w["graph"]}
    verified_anchors = {(p, n): source_url(p, n) for p, lines in sources.items() for n in lines} if source_url else {}
    branch_issues, branch_count, cross_count = [], 0, 0
    entry = page(catalog["entry"])
    current_decisions = {d["id"] for r in rules for d in r["decisions"]}
    published_ids = {field.removesuffix("-condition") for field in entry.fields if field.endswith("-condition")}
    if source_url and current_decisions != published_ids:
        issues.append("Rendered decision anchors do not reconcile with the catalog.")
    if any(old not in entry.anchors or new not in current_decisions or old in current_decisions
           for old, new in catalog.get("decision_aliases", {}).items()):
        issues.append("A historical decision alias does not resolve.")
    from .business_rule_sql import STATUS, association_status, diagnostic_arm, origins, subject

    sql_replayed = 0
    sql_index, statement_index, no_origin = {}, {}, {}
    for flow in flow_evidence.values():
        for guard in flow.nodes.values():
            if not (source := guard["source"]):
                continue
            if parsed_sql := subject(guard["statement"]):
                statement_index[source["path"], source["line"]] = {
                    "path": source["path"], "line": source["line"], "end": source["end"],
                    "operation": parsed_sql[0], "targets": list(parsed_sql[1])}
            if STATUS.search(guard.get("condition") or ""):
                analysis = origins(flow, guard)
                resolved = analysis["origins"]
                key = source["path"], source["line"], guard["condition"]
                arm = diagnostic_arm(flow, guard)
                diagnostic = sql_index.setdefault(key, {"path": source["path"], "guard_line": source["line"],
                    "condition": guard["condition"], "origins": [], "coverage_instances": [],
                    "results": sorted({n["result"] for n in arm if n.get("result")}),
                    "effects": [{"line": n["source"]["line"], "statement": n["statement"]}
                                for n in arm if n["source"] and n["statement"]]})
                diagnostic["coverage_instances"].append({"workflow": flow.ident, **analysis["coverage"]})
                if not analysis["coverage"]["complete"]:
                    no_origin[key] = {"path": source["path"], "line": source["line"],
                        "condition": guard["condition"], "coverage": analysis["coverage"],
                        "reason": ("One or more reaching graph paths have no applicable SQL operation or remain unresolved."
                                   if analysis["coverage"]["reaching_path_states"] else
                                   "No entry-to-diagnostic path was established on the verified graph.")}
                for row in resolved:
                    association = {"statement": row["origin"],
                                   "diagnostic_path_conditions": row["diagnostic_path_conditions"],
                                   "reaching_paths": row["reaching_paths"]}
                    source_identity = (row["origin"]["path"], row["origin"]["line"], row["origin"]["operation"],
                                       tuple(row["origin"]["targets"]), tuple(row["origin"]["path_conditions"]))
                    existing_identities = {(item["statement"]["path"], item["statement"]["line"],
                                             item["statement"]["operation"], tuple(item["statement"]["targets"]),
                                             tuple(item["statement"]["path_conditions"]))
                                            for item in diagnostic["origins"]}
                    if source_identity not in existing_identities:
                        diagnostic["origins"].append(association)
    keyed_replayed = 0
    if ids | aliases.keys() | observation_ids != set(original) or ids & (aliases.keys() | observation_ids) or len(ids) != len(rules) or any(
            target not in ids or legacy not in entry.anchors for legacy, target in aliases.items()):
        issues.append("Existing stable rule IDs do not reconcile.")
    if any(o["id"] not in entry.anchors or not o["evidence"] or any(
            not resolves(ref["first"]) or not resolves(ref["member"]) for ref in o["evidence"]) for o in observations):
        issues.append("A program responsibility observation lacks its stable reference or source.")
    orphan, unresolved, incomplete, dispositions, outcome_gaps, capability_gaps = [], [], [], [], [], []
    outcomes, conditions = Counter(), Counter()
    for rule in rules:
        ident, classification = rule["id"], rule["classification"]
        if not meaningful(rule["title"]) or not resolves(rule["url"]):
            issues.append(f"{ident}: missing meaningful title or stable HTML anchor.")
        if classification not in BUSINESS | TECHNICAL | {"unresolved"} or not rule["classification_basis"]:
            issues.append(f"{ident}: missing classification or its basis.")
        if classification == "unresolved":
            unresolved.append(ident)
        if rule["review_findings"]:
            incomplete.append({"id": ident, "findings": rule["review_findings"]})
        if not rule["operations"]:
            result = {"id": ident, "title": rule["title"], "scope": rule["scope"], "reason": rule["scope_reason"]}
            dispositions.append(result)
            if rule["scope"] == "unresolved ownership":
                orphan.append(result)
            if not rule["scope_reason"] or rule["scope"] not in {
                    "unresolved ownership", "unresolved review", "shared technical control", "application operations", "application interface"}:
                issues.append(f"{ident}: record without an operation lacks a specific scope.")
        if rule["capability_status"] == "unresolved":
            capability_gaps.append({"id": ident, "title": rule["title"], "reason": rule["capability_reason"]})
        if (not rule["capability_reason"] or (rule["capability_status"] == "confirmed") != bool(rule["capabilities"])
                or any(cap["name"].casefold() == "functionality unresolved" or not cap["basis"]
                       or not set(cap["operations"]) <= {o["id"] for o in rule["operations"]} for cap in rule["capabilities"])):
            issues.append(f"{ident}: capability confirmation conflicts with the source-backed operation links.")
        if any(m["id"] not in module_ids for m in rule["modules"]) or any(
                op["id"] not in operation_ids or op["module"] not in {m["id"] for m in rule["modules"]}
                for op in rule["operations"]):
            issues.append(f"{ident}: operation and module ownership conflict.")
        direct = [r for r in rule["evidence"] if r["role"] == "direct"]
        signatures = [key for d in rule["decisions"] if (key := within_rule_signature(d))]
        if len(signatures) != len(set(signatures)):
            issues.append(f"{ident}: repeated executable decision signature.")
        own_ids = {d["id"] for d in rule["decisions"]}
        if any(ref["id"] not in current_decisions - own_ids or
               f'{catalog["entry"]}#{ref["id"]}' not in entry.links for ref in rule.get("decision_references", [])):
            issues.append(f"{ident}: summary does not link to its canonical decisions.")
        if keyed := rule.get("keyed_selection"):
            from .rule_correlations import keyed_iteration

            workflow = flow_evidence.get(keyed["workflow"])
            actual = keyed_iteration(workflow, keyed["declarations"][0]["path"],
                                     keyed["declarations"][1]["path"], sources) if workflow else None
            if actual != keyed or any(not all(verified_anchors.get((ref["path"], ref["line"])) in d["outcome_evidence"]
                                              for ref in keyed["declarations"]) for d in rule["decisions"]):
                issues.append(f"{ident}: keyed selection proof differs from declared file or loop.")
            else:
                keyed_replayed += 1
        if classification in BUSINESS and (not direct or (rule["decisions"] and all(
               SYSTEM_PREDICATE.search(d["condition"]) and not SQL_NO_DATA.search(d["condition"])
               for d in rule["decisions"]) and
                SYSTEM_HANDLING.search(" ".join(rule["summary"])))):
            issues.append(f"{ident}: policy classification lacks a business decision supported by source.")
        if any(ref["start"] > ref["end"] or not all(n in sources.get(ref["path"], {}) for n in
               range(ref["start"], ref["end"] + 1)) or not all(resolves(ref[k]) and ref[k] in entry.links
               for k in ("first", "last", "member")) for ref in rule["evidence"]):
            issues.append(f"{ident}: invalid or missing rendered source range.")
        expected_fields = {"title": rule["title"], "classification": classification, "scope": rule["scope"],
                           "scope-reason": rule["scope_reason"], "capability-reason": rule["capability_reason"],
                           **{key: " · ".join(rule[key]) for key in DETAIL_FIELDS if rule[key]},
                           **{f"summary-{i}": text for i, text in enumerate(rule["summary"])}}
        for key, label in expected_fields.items():
            if entry.fields.get(f"{ident}-{key}") != label:
                issues.append(f"{ident}: HTML differs from the catalog {key}.")
        for decision in rule["decisions"]:
            status = decision.get("outcome_status")
            if decision.get("sql_origin") and decision.get("branch_paths"):
                sql_replayed += 1
            elif status == "source verified" and SYSTEM_PREDICATE.search(decision["condition"]):
                issues.append(f'{decision["id"]}: verified SQL predicate lacks statement provenance.')
            outcomes[status] += 1
            conditions[decision.get("condition_status", status)] += 1
            if status == "not evidenced":
                outcome_gaps.append({"rule": ident, "title": rule["title"], "decision": decision["id"],
                                     "condition": decision["condition"], "reason": decision["outcome_reason"],
                                     "material_business_rule": classification in BUSINESS})
            if (not decision.get("outcome") or not decision.get("outcome_reason") or not decision.get("caller_effect")
                    or status not in {"source verified", "accepted finding", "not evidenced"}
                    or (status == "not evidenced") != (decision["outcome"] == "not evidenced")
                    or (status != "not evidenced" and not decision["outcome_evidence"])
                    or not set(decision["outcome_evidence"]) <= set(decision["evidence"])):
                issues.append(f'{ident}: decision outcome or immediate effect lacks explicit evidence status.')
            if decision.get("branch_paths") and source_url:
                branch_count += 1
                branch_issues.extend({"decision": decision["id"], "reason": error} for error in branch_errors(
                    decision, flow_evidence, lambda p, n: verified_anchors.get((p, n))))
            if cross := decision.get("cross_member_evidence"):
                cross_count += 1
                if any(verified_anchors.get((ref["path"], ref["line"])) not in decision["outcome_evidence"] for ref in cross):
                    issues.append(f'{ident}: missing linked-member citation for a correlated decision.')
            if not set(decision["evidence"]) <= {ref["first"] for ref in rule["evidence"]
                                               if ref["role"] in {"direct", "corroborating", "runtime"}} or any(
                entry.fields.get(f'{decision["id"]}-{key}') != decision[key]
                for key in ("condition", "action", "outcome", "outcome_reason", "caller_effect")):
                issues.append(f'{ident}: decision text or evidence differs from HTML.')
        for record in [*rule["modules"], *rule["operations"], *rule["workflows"], *rule["implementations"], *rule["data_model"],
                       *rule["dependencies"], *rule["return_codes"], *(f for f in rule["findings"] if f["url"])]:
            if not resolves(record["url"]) or record["url"] not in entry.links:
                issues.append(f'{ident}: unresolved catalog link {record["url"]}.')
        for record in [*rule["modules"], *rule["operations"], *rule["workflows"], *rule["implementations"]]:
            if rule["url"] not in page(record["url"].split("#", 1)[0]).links:
                issues.append(f'{ident}: missing reverse rule link on {record["url"]}.')
    pairs = set()
    for candidate in catalog["duplicate_candidates"]:
        pair = tuple(candidate["ids"])
        if len(set(pair)) != 2 or pair != tuple(sorted(pair)) or pair in pairs or not set(pair) <= ids or not candidate["basis"]:
            issues.append("A duplicate candidate lacks valid IDs or a review disposition.")
        pairs.add(pair)
    counts = Counter(r["classification"] for r in rules)
    handled = {(path, line) for path, line, _ in sql_index}
    sql_cross_associated = sum("diagnostic is attached" in item["reason"] for item in branch_issues)
    if branch_issues:
        issues.append("At least one decision outcome fails deterministic branch replay.")
    pending = [r for r in catalog["duplicate_candidates"] if r["disposition"] == "SME review required"]
    distinct = [r for r in catalog["duplicate_candidates"] if r["disposition"].startswith("retained with distinct")]
    material_open = bool(no_origin or orphan or capability_gaps or any(r["material_business_rule"] for r in outcome_gaps) or pending
                         or any(r["classification"] in BUSINESS and not (r["decisions"] or r.get("decision_references")) for r in rules))
    return {"status": "FAIL" if issues else "QUALIFIED" if no_origin else "PASS" if rules else "NOT APPLICABLE", "counts": {
        "total": len(rules), "business_policy_family": sum(counts[k] for k in BUSINESS),
        "technical_and_control": sum(counts[k] for k in TECHNICAL), "unresolved": len(unresolved),
        "orphans": len(orphan), "duplicate_candidates": len(catalog["duplicate_candidates"]),
        "consolidated_existing_ids": len(aliases),
        "direct_evidence": sum(r["evidence_status"] == "direct finding evidence" for r in rules),
        "documented_business_decisions": sum(r["classification"] in BUSINESS and bool(r["decisions"]) for r in rules),
        "classification": dict(sorted(counts.items()))},
        "structural_status": "FAIL" if issues else "PASS" if rules else "NOT APPLICABLE",
        "content_completeness": "open" if material_open or issues else "qualified for independent review",
        "acceptance_status": "open",
        "acceptance_reason": ("Material or structural review items remain." if material_open or issues else
                              "Independent review and SME disposition are pending."),
        "decision_outcomes": {"total": sum(outcomes.values()), "counts": dict(outcomes), "not_evidenced": outcome_gaps},
        "condition_to_effect": {"status": "FAIL" if branch_issues else "PASS", "replayed_decisions": branch_count,
                                "cross_member_decisions": cross_count, "qualification": dict(conditions),
                                "errors": branch_issues},
        "sql_statement_association": {
            "status": association_status(bool(no_origin) or any("SQL predicate lacks" in issue for issue in issues),
                                          sql_cross_associated,
                                          all(all(instance["complete"] for instance in row["coverage_instances"])
                                              for row in sql_index.values())),
            "qualification": ("All SQL diagnostics have verified statement origins and path conditions."
                              if not no_origin and all(all(instance["complete"] for instance in row["coverage_instances"])
                                                       for row in sql_index.values()) else
                              "One or more feasible paths are unassociated or unresolved; this report is not a full PASS."),
            "total_sql_statements": len(statement_index),
            "total_sql_diagnostics": len(sql_index),
            "fully_covered_diagnostics": sum(bool(row["coverage_instances"]) and all(
                instance["complete"] for instance in row["coverage_instances"]) for row in sql_index.values()),
            "single_origin_associations": sum(len(row["origins"]) == 1 for row in sql_index.values()),
            "multi_origin_path_conditioned_associations": sum(len(row["origins"]) > 1 for row in sql_index.values()),
            "paths_examined": sum(instance["paths_examined"] for row in sql_index.values()
                                  for instance in row["coverage_instances"]),
            "reaching_path_states": sum(instance["reaching_path_states"] for row in sql_index.values()
                                         for instance in row["coverage_instances"]),
            "paths_with_verified_origins": sum(instance["paths_with_origin"] for row in sql_index.values()
                                                for instance in row["coverage_instances"]),
            "paths_without_applicable_origins": sum(len(instance["paths_without_origin"])
                                                     for row in sql_index.values() for instance in row["coverage_instances"]),
            "unresolved_paths": sum(len(instance["unresolved_paths"])
                                     for row in sql_index.values() for instance in row["coverage_instances"]),
            "excluded_terminating_paths": sum(len(instance["excluded_terminating_paths"])
                                               for row in sql_index.values() for instance in row["coverage_instances"]),
            "path_metric_semantics": {
                "aggregation": "Counters are summed per diagnostic coverage instance. Their populations differ and may overlap; do not add them together.",
                "paths_examined": "Unique finite control-flow analysis states dequeued across diagnostic instances, including states that terminate before or reach the diagnostic.",
                "reaching_path_states": "Distinct analysis states that reach a diagnostic guard, whether or not a SQL origin is available.",
                "paths_with_verified_origins": "Reaching diagnostic states with a parsed, source-backed SQL origin; a subset of reaching_path_states.",
                "excluded_terminating_paths": "Terminal states that ended before reaching a diagnostic guard, counted per diagnostic instance.",
            },
            "cycle_edges_examined": sum(instance["cycle_edges_examined"] for row in sql_index.values()
                                         for instance in row["coverage_instances"]),
            "unresolved_diagnostic_count": len(no_origin),
            "incorrect_or_cross_associated_outcomes": sql_cross_associated,
            "replayed_decisions": sql_replayed,
            "indexed_diagnostics": [{**value, "origins": sorted(value["origins"],
                key=lambda item: (item["statement"]["path"], item["statement"]["line"],
                                 item["statement"]["path_conditions"]))} for value in sql_index.values()],
            "statements": [{**value, "diagnostic_evidenced": key in handled}
                           for key, value in statement_index.items()],
            "unresolved_diagnostics": list(no_origin.values())},
        "keyed_selection": {"replayed_rules": keyed_replayed},
        "decision_dispositions": catalog.get("decision_dispositions", []),
        "program_observations": [{"id": r["id"], "title": r["title"], "scope": r["scope"]} for r in observations],
        "cross_cutting_controls": [{"id": r["id"], "operations": [o["id"] for o in r["operations"]]}
                                   for r in rules if r["scope"] == "cross-cutting control"],
        "capability_mapping": {"confirmed_business": sum(r["classification"] in BUSINESS and r["capability_status"] == "confirmed"
                                                       for r in rules), "unresolved": capability_gaps},
        "orphan_dispositions": dispositions,
        "duplicate_dispositions": {"consolidated": catalog["consolidations"], "distinct": distinct, "sme_review": pending},
        "unresolved": unresolved, "orphans": orphan, "incomplete": incomplete,
        "duplicates": catalog["duplicate_candidates"], "errors": issues}
