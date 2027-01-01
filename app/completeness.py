"""Deterministic coverage accounting for independently reviewed IBM i documentation."""

from collections import defaultdict
import re

from .discovery import PROGRAMS, cl_operational_constructs
from .manual import stable_id


RESPONSIBILITIES = {
    "purpose": ("purpose",), "processing": ("steps",), "decisions": ("branches",),
    "outcomes": ("outputs", "exceptions", "branches"), "data effects": ("affected_data", "lineage"),
    "interfaces": ("inputs", "outputs"), "transactions": ("transaction_boundary",),
    "calculations": ("formula",), "calls": ("steps", "lineage"),
    "build and deployment": ("steps", "configuration"),
    "commitment control": ("steps", "transaction_boundary", "configuration"),
    "journaling": ("steps", "transaction_boundary", "configuration"),
}
SIGNALS = {"logic": "decisions", "branch rule": "decisions", "interface": "interfaces", "record I/O": "data effects",
           "program invocation": "calls", "program call": "calls", "SQL read": "data effects", "SQL insert": "data effects", "SQL update": "data effects", "SQL delete": "data effects"}


def location_index(claims, references):
    by_path = defaultdict(list)
    for claim in claims:
        if claim["section"] not in {"programs", "rules", "batch", "interfaces", "database", "security", "screens"}:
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


def material_signal(fact):
    """Classify observable processing signals without asserting their business meaning."""
    code = fact["statement"].strip().upper()
    kind = fact["category"]
    target = fact.get("target", "").upper()
    if re.match(r"^(DCL-(?:PR|PI|S|C|F|DS)|CTL-OPT|LINKAGE SECTION)\b", code):
        return "declarations", "supporting", target
    if re.match(r"^EXEC\s+SQL\s+(?:COMMIT|ROLLBACK)\b", code):
        return "transactions", "critical", target
    if kind == "IBM i operational command":
        return code.lower(), "critical" if code == "TRANSACTIONS" else "significant", target
    if kind in {"SQL insert", "SQL update", "SQL delete"}:
        return "data effects", "critical", target
    if kind == "record I/O" and re.match(r"^(?:WRITE|UPDATE|DELETE)\b", code):
        return "data effects", "critical", target
    if kind == "branch rule" or kind == "logic" and re.search(r"\b(?:IF|WHEN|ELSEIF|ON-ERROR|ON-EXCP)\b", code):
        return "decisions", "critical" if re.search(r"\b(?:RETURN|ROLLBACK|ESCAPE|LEAVE)\b", code) else "significant", ""
    if kind == "logic" and re.match(r"^RETURN\s*;?\s*$", code):
        return "housekeeping", "non-material", ""
    if kind == "logic" and code.startswith("RETURN"):
        return "outcomes", "significant", ""
    if kind == "calculation":
        return "calculations", "significant", target
    if kind == "batch":
        return "processing", "significant", target
    if kind == "security":
        return "decisions", "critical", target
    if kind in SIGNALS and kind != "logic":
        return SIGNALS[kind], "significant", target
    return None


def functional_blocks(facts):
    """Combine adjacent signals of the same responsibility and target."""
    grouped = defaultdict(set)
    for fact in facts:
        if signal := material_signal(fact):
            grouped[signal].add((fact["start"], fact["end"]))
    blocks = []
    for (area, severity, target), ranges in sorted(grouped.items()):
        adjacent = []
        for start, end in sorted(ranges):
            if adjacent and (start - adjacent[-1][1] > 5 or start - adjacent[0][0] > 22 or area == "decisions"):
                blocks.append((area, severity, target, adjacent))
                adjacent = []
            adjacent.append((start, end))
        if adjacent:
            blocks.append((area, severity, target, adjacent))
    return blocks


def grade_program(purpose, processing, blocks, *, assessed=True):
    material = [block for block in blocks if block["materiality"] in {"critical", "significant"}]
    covered = sum(block["covered"] for block in material)
    ratio = covered / len(material) if material else 1
    missing_critical = any(not block["covered"] for block in material if block["materiality"] == "critical")
    if not assessed:
        status = "Not Assessed"
    elif not purpose or not processing or ratio < .6:
        status = "Incomplete"
    elif missing_critical or ratio < .9:
        status = "Partially Complete"
    elif ratio < .95:
        status = "Substantially Complete"
    else:
        status = "Complete"
    return status, covered, len(material)


def coverage_ledger(discovery, sources, claims):
    references = {key: ref for key in {key for claim in claims for key in claim["evidence"]}
                  if (ref := sources.resolve(key))}
    authored = location_index(claims, references)
    observations = defaultdict(list)
    for fact in discovery["facts"]:
        observations[fact["path"]].append(fact)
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
        # A broad or contextual citation cannot establish a program responsibility.
        program = [row for row, start, end in located
                   if row["section"] == "programs" and end - start < 24]
        purpose = any((row.get("detail") or {}).get("purpose") for row in program)
        processing = any((row.get("detail") or {}).get("steps") for row in program)
        blocks, gaps, informational = [], [], []
        facts = observations[path]
        if sources.paths[path]["kind"] == "CL":
            facts = [*facts, *({"category": "IBM i operational command", "start": start, "end": end,
                               "statement": area, "target": command}
                              for start, end, command, area in cl_operational_constructs(sources.lines(path)))]
        for area, severity, target, ranges in functional_blocks(facts):
            start, end = ranges[0][0], max(end for _, end in ranges)
            fields = RESPONSIBILITIES.get(area, ())
            matches = [(claim, a, b) for claim, a, b in located if b - a < 24
                       and any((claim.get("detail") or {}).get(field) for field in fields)
                       and any(a <= last and first <= b for first, last in ranges)]
            confirmed = bool(matches)
            if severity == "critical":
                confirmed = all(any(a <= last and first <= b for _, a, b in matches) for first, last in ranges)
            block = {"id": stable_id("material-block", path, area, target, start, end), "responsibility": area,
                     "materiality": severity, "target": target or None, "start": start, "end": end,
                     "source_ranges": ranges, "covered": confirmed,
                     "claims": list(dict.fromkeys(claim["id"] for claim, _, _ in matches))}
            blocks.append(block)
            if not confirmed:
                destination = gaps if severity in {"critical", "significant"} else informational
                destination.append({"line": start, "end": end, "responsibility": area, "materiality": severity})
        applicable = {"purpose", "processing"} | {b["responsibility"] for b in blocks
                                                  if b["materiality"] in {"critical", "significant"}}
        covered = ({"purpose"} if purpose else set()) | ({"processing"} if processing else set())
        covered.update(area for area in applicable - {"purpose", "processing"} if
                       all(b["covered"] for b in blocks if b["responsibility"] == area and
                           b["materiality"] in {"critical", "significant"}))
        state, satisfied, denominator = grade_program(purpose, processing, blocks, assessed=bool(sources.spans(path)))
        critical_reasons = sorted({b["responsibility"] for b in blocks if b["materiality"] == "critical"})
        if len(incoming[path]) >= 2 or len(outgoing[path]) >= 3:
            critical_reasons.append("Source-observed call centrality")
        result.append({"path": path, "id": stable_id("coverage", path),
                       "critical_candidate": bool(critical_reasons), "critical_reasons": critical_reasons,
                       "walkthrough_claims": list(dict.fromkeys(row["id"] for row in program)),
                       "rule_claims": list(dict.fromkeys(row["id"] for row, _, _ in located if row["section"] == "rules")),
                       "applicable_responsibilities": sorted(applicable), "covered_responsibilities": sorted(covered),
                       "missing_responsibilities": sorted(applicable - covered), "unresolved_locations": gaps,
                       "nonmaterial_locations": informational, "functional_blocks": blocks, "classification": state,
                       "material_covered": satisfied, "material_applicable": denominator,
                       "structurally_complete": state == "Complete", "independent_validation": "not validated"})
    return result


def contract_status(requirements, direct_details, *, present=False, signals=()):
    """Separate structural presence, applicability and source-backed completeness."""
    if any(all(detail.get(field) for field in requirements) for detail in direct_details):
        return "evidence qualified", "evidenced", []
    if not present and not signals:
        return "missing evidence", "undetermined", list(requirements)
    missing = sorted({field for field in requirements if not any(detail.get(field) for detail in direct_details)})
    return ("incomplete" if present else "missing evidence"), "evidenced", missing

def contract_assessment(status, applicability, *, present, structural, signals, direct, excluded=False):
    """Keep narrative, source availability and validation distinct in report rows."""
    return {
        "applicability": "not applicable" if excluded else "applicable" if applicability == "evidenced" else "undetermined",
        "content_completeness": "not applicable" if excluded else "evidence qualified" if status == "evidence qualified"
        else "incomplete" if present else "missing authored content",
        "evidence_availability": "direct" if direct else "source signals available" if signals or structural else
        "partial" if present else "unknown",
        "validation_status": "evidence qualified" if status == "evidence qualified" else "not validated",
        "independent_semantic_validation": "not validated",
    }
