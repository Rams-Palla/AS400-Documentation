"""Project accepted A3 rule findings onto the verified source and ownership models."""
import re
from collections import Counter, defaultdict
from html.parser import HTMLParser

from .business_rule_evidence import RESULT, compact, qualify_decisions
from .discovery import PROGRAMS
from .store import digest, encode


BUSINESS = {"business policy and eligibility", "business calculation and financial",
            "authorization and approval", "data validation", "state transition and lifecycle"}
TECHNICAL = {"interface and integration", "operational and batch control", "technical processing and error handling"}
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


def overlaps(ref, path, start, end):
    return ref["path"] == path and ref["start"] <= end and start <= ref["end"]


def evidence_for(claims, traces, sources, members, member_url, source_url):
    index = {}
    for claim in claims:
        for ref in traces.get(claim["id"], []):
            if ref["verification"] != "verified snapshot":
                continue
            path = ref["path"]
            for loc in ref.get("locations", []):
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
                "findings": [], "evidence": [], "context": " ".join([clean(claim.get("heading")), clean(claim["text"])])})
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
    return "unresolved ownership", "The executable evidence establishes a business decision, but neither canonical ownership nor shared caller evidence identifies an operation."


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
    result = []
    for ident, legacy in sorted(document.get("rules", {}).items()):
        findings = [claims[key] for key in legacy["claim_ids"]]
        ids = {c["id"] for c in findings}
        evidence = evidence_for(findings, traces, sources, members, member_url, source_url)
        direct = [ref for ref in evidence if ref["role"] == "direct"]
        capable = [claim for claim in findings if any(claim["id"] in ref["findings"] for ref in direct)]
        result_owners, verified_codes = rule_result_sources(capable, evidence, document.get("functional_workflows", []),
                                                           sources, member_url, source_url)
        direct = [ref for ref in evidence if ref["role"] == "direct"]
        flows = document.get("functional_workflows", [])
        decisions = qualify_decisions(ident, decision_rows(ident, capable, evidence), capable, evidence, flows, sources, source_url)
        operations_for_rule = relationship_rows(ids, direct, operations, prerequisite_references, result_owners)
        access, dependencies, codes, workflows, calculations = implementation_context(document, direct, ids, operations_for_rule)
        codes = list({(r["path"], r["line"], r["code"]): r for r in [*verified_codes, *codes]}.values())
        classification, reason = classify(capable, evidence, calculations)
        if not operations_for_rule and classification in BUSINESS and any(
                w["id"] == flow["id"] and not flow["operation"] and flow["graph"] and any(
                    node["type"] == "loop" for node in flow["graph"]["nodes"])
                for w in workflows for flow in flows):
            classification, reason = "operational and batch control", "The verified shared workflow contains an application processing loop without a business-operation assignment."
        title = canonical_title(capable or findings, decisions, member_names)
        fields = detail_fields(capable)
        related_modules = {op["module"] for op in operations_for_rule} or {
            m["id"] for m in modules if direct and ids.intersection(m.get("claims", []))}
        capabilities, capability_status, capability_reason = capability_links(document["features"], operations, operations_for_rule, ids)
        scope, scope_reason = rule_scope(classification, operations_for_rule, direct, evidence, workflows, [f["text"] for f in findings])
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
    return reconcile(result)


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
    return (rule.get("comparison_title", rule["title"]).casefold(), path, argument, target,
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
    left, right = set(a["effects"]), set(b["effects"])
    differences = [{"path": p, "line": n, "effect": value} for p, n, value in sorted(left ^ right)]
    if left and right and differences:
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
                if same_title or lhs.intersection(rhs):
                    candidates.add(tuple(sorted((rule["id"], other["id"]))))
    pairs = {tuple(sorted(aliases.get(item, item) for item in pair)) for pair in candidates}
    by_id = {r["id"]: r for r in canonical}
    return {"schema": "1.0", "entry": "business_rule_index.html", "rules": canonical,
            "aliases": aliases, "consolidations": consolidations,
            "duplicate_candidates": [compare_duplicate(by_id[a], by_id[b]) for a, b in sorted(pairs) if a != b]}


def validate_catalog(catalog, original, assets, sources, module_ids, operation_ids):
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
    entry = page(catalog["entry"])
    if ids | aliases.keys() != set(original) or ids & aliases.keys() or len(ids) != len(rules) or any(
            target not in ids or legacy not in entry.anchors for legacy, target in aliases.items()):
        issues.append("Existing stable rule IDs do not reconcile.")
    orphan, unresolved, incomplete, dispositions, outcome_gaps, capability_gaps = [], [], [], [], [], []
    outcomes = Counter()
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
            outcomes[status] += 1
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
            if not set(decision["evidence"]) <= {ref["first"] for ref in direct} or any(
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
    pending = [r for r in catalog["duplicate_candidates"] if r["disposition"] == "SME review required"]
    distinct = [r for r in catalog["duplicate_candidates"] if r["disposition"].startswith("retained with distinct")]
    material_open = bool(orphan or capability_gaps or any(r["material_business_rule"] for r in outcome_gaps) or pending
                         or any(r["classification"] in BUSINESS and not r["decisions"] for r in rules))
    return {"status": "FAIL" if issues else "PASS" if rules else "NOT APPLICABLE", "counts": {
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
        "capability_mapping": {"confirmed_business": sum(r["classification"] in BUSINESS and r["capability_status"] == "confirmed"
                                                       for r in rules), "unresolved": capability_gaps},
        "orphan_dispositions": dispositions,
        "duplicate_dispositions": {"consolidated": catalog["consolidations"], "distinct": distinct, "sme_review": pending},
        "unresolved": unresolved, "orphans": orphan, "incomplete": incomplete,
        "duplicates": catalog["duplicate_candidates"], "errors": issues}
