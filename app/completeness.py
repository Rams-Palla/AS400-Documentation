"""Deterministic coverage accounting for independently reviewed IBM i documentation."""

from collections import defaultdict

from .discovery import PROGRAMS
from .manual import stable_id


RESPONSIBILITIES = {
    "purpose": ("purpose",), "processing": ("steps",), "decisions": ("branches",),
    "outcomes": ("outputs", "exceptions", "branches"), "data effects": ("affected_data", "lineage"),
    "interfaces": ("inputs", "outputs"), "transactions": ("transaction_boundary",),
    "calculations": ("formula",), "calls": ("steps", "lineage"),
}
SIGNALS = {"logic": "decisions", "branch rule": "decisions", "interface": "interfaces", "record I/O": "data effects",
           "program invocation": "calls", "program call": "calls", "SQL read": "data effects", "SQL insert": "data effects", "SQL update": "data effects", "SQL delete": "data effects"}


def location_index(claims, references):
    by_path = defaultdict(list)
    for claim in claims:
        if claim["section"] not in {"programs", "rules", "batch", "interfaces"}:
            continue
        detail = claim.get("detail") or {}
        if claim.get("semantic_review") not in {None, "supported", "not validated"}:
            continue
        for location in detail.get("evidence_locations", []):
            ref = references.get(location["evidence_id"])
            if (ref and location["role"] == "direct" and location["evidence_id"] in claim["evidence"]
                    and ref["start"] <= location["start"] <= location["end"] <= ref["end"]):
                by_path[ref["path"]].append((claim, location["start"], location["end"]))
    return by_path


def coverage_ledger(discovery, sources, claims):
    references = {key: ref for key in {key for claim in claims for key in claim["evidence"]}
                  if (ref := sources.resolve(key))}
    authored = location_index(claims, references)
    signals = defaultdict(dict)
    for fact in discovery["facts"]:
        if fact["category"] not in SIGNALS:
            continue
        area = SIGNALS[fact["category"]]
        if area == "calls" and fact["statement"].lstrip().upper().startswith("DCL-PR"):
            area = "interfaces"
        if fact["category"] == "logic":
            wording = fact["statement"].upper()
            if wording.lstrip().startswith(("COMMIT", "ROLLBACK", "EXEC SQL COMMIT", "EXEC SQL ROLLBACK")):
                area = "transactions"
            elif wording.lstrip().startswith("RETURN"):
                area = "outcomes"
        signals[fact["path"]].setdefault((fact["start"], area), fact["end"])
    incoming, outgoing = defaultdict(set), defaultdict(set)
    for edge in discovery["edges"]:
        if edge["category"] in {"program call", "program invocation"} and edge.get("resolved"):
            incoming[edge["resolved"]].add(edge["path"])
            outgoing[edge["path"]].add(edge["resolved"])
    result = []
    for path in sources.index():
        if sources.paths[path]["kind"] not in PROGRAMS:
            continue
        located = authored[path]
        program = [row for row, _, _ in located if row["section"] == "programs"]
        required = {"purpose", "processing", *(area for _, area in signals[path])}
        observed = {key for row, _, _ in located for key, fields in RESPONSIBILITIES.items()
                    if any((row.get("detail") or {}).get(field) for field in fields)}
        gaps = [{"line": start, "end": end, "responsibility": area} for (start, area), end in signals[path].items()
                if not any(a <= start <= b and (area not in {"decisions", "outcomes"} or b - a <= 3)
                           and any((claim.get("detail") or {}).get(field) for field in RESPONSIBILITIES[area])
                           for claim, a, b in located)]
        critical_reasons = []
        if len(incoming[path]) >= 2:
            critical_reasons.append("Multiple resolved callers")
        if len(outgoing[path]) >= 3 and "decisions" in required:
            critical_reasons.append("Decision-driven orchestration")
        if {"data effects", "transactions"} <= required:
            critical_reasons.append("Data access and transaction control")
        critical = bool(critical_reasons)
        result.append({"path": path, "id": stable_id("coverage", path), "critical_candidate": critical, "critical_reasons": critical_reasons,
                       "walkthrough_claims": list(dict.fromkeys(row["id"] for row in program)),
                       "rule_claims": list(dict.fromkeys(row["id"] for row, _, _ in located if row["section"] == "rules")),
                       "applicable_responsibilities": sorted(required), "covered_responsibilities": sorted(required & observed),
                       "missing_responsibilities": sorted(required - observed), "unresolved_locations": gaps,
                       "structurally_complete": bool(program) and not (required - observed or gaps)})
    return result

def contract_status(requirements, direct_details, *, present=False, signals=()):
    """Separate structural presence, applicability and source-backed completeness."""
    if any(all(detail.get(field) for field in requirements) for detail in direct_details):
        return "evidence qualified", "evidenced", []
    if not present and not signals:
        return "missing evidence", "undetermined", list(requirements)
    missing = sorted({field for field in requirements if not any(detail.get(field) for detail in direct_details)})
    return ("incomplete" if present else "missing evidence"), "evidenced", missing
