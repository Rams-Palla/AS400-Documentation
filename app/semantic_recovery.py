"""Limited, source-compatible continuation of an existing documentation revision."""
from collections import Counter, defaultdict
from pathlib import Path
from zipfile import ZipFile

from .agents import SourceClaim
from .completeness import coverage_ledger
from .store import digest, encode

RECOVERABLE = {"programs", "rules", "batch", "interfaces", "security", "database", "screens"}
MAX_ARTIFACT = 24 * 1024 * 1024


def previous_document(bundle, source_digest):
    import json
    if Path(bundle).stat().st_size > MAX_ARTIFACT:
        raise ValueError("Recovery ZIP exceeds the document size limit.")
    with ZipFile(bundle) as archived:
        if archived.getinfo("documentation.json").file_size > MAX_ARTIFACT:
            raise ValueError("Recovery document exceeds the document size limit.")
        manifest = json.loads(archived.read("bundle-manifest.json"))
        raw = archived.read("documentation.json")
    document = json.loads(raw)
    expected = next((row["sha256"] for row in manifest["files"] if row["path"] == "documentation.json"), None)
    if document["source_sha256"] != source_digest or manifest["source_sha256"] != source_digest or digest(raw) != expected:
        raise ValueError("Recovery bundle does not match the unchanged source and manifest.")
    return document


def positions(row, sources):
    observed = []
    for location in (row.get("detail") or {}).get("evidence_locations", []):
        if location["role"] != "direct" or location["evidence_id"] not in row["evidence"]:
            continue
        ref = sources.resolve(location["evidence_id"])
        if ref and ref["start"] <= location["start"] <= location["end"] <= ref["end"] and location["end"] - location["start"] < 24:
            observed.append((ref["path"], location["start"], location["end"]))
    return tuple(sorted(set(observed)))


def carry_previous(current, old_document, sources):
    """Retain verified exact citations for omitted locations and flag overlaps for review."""
    if not old_document:
        return [], {"accepted": 0, "overlapping": 0}
    if old_document["source_sha256"] != sources.archive_sha256:
        raise ValueError("The earlier draft documents a different source snapshot.")
    current_by_path = defaultdict(list)
    exact = {(row["section"], " ".join(row["text"].casefold().split())) for row in current}
    for row in current:
        for path, start, end in positions(row, sources):
            current_by_path[path, row["section"]].append((start, end))
    traces = {row["claim_id"]: row["evidence"] for row in old_document["traceability"]}
    inventory = {row["path"]: row["sha256"] for row in old_document["inventory"]}
    restore = []
    counts = Counter()
    for section in old_document["sections"]:
        for row in section["claims"]:
            if row["section"] not in RECOVERABLE or row.get("semantic_review") not in {"supported", "not validated"}:
                continue
            key = row["section"], " ".join(row["text"].casefold().split())
            if key in exact:
                continue
            refs = traces.get(row["id"], [])
            if not refs or any(ref.get("verification") != "verified snapshot"
                or not (current_ref := sources.resolve(ref["id"])) or current_ref["path"] != ref["path"]
                or current_ref["sha256"] != inventory.get(ref["path"]) for ref in refs):
                counts["unverifiable"] += 1
                continue
            direct = positions(row, sources)
            if not direct:
                continue
            if all(any(left <= start <= end <= right and right - left <= end - start
                for left, right in current_by_path[path, row["section"]]) for path, start, end in direct):
                counts["already_covered"] += 1
                continue
            if contradicts(row, current, sources):
                counts["conflicting"] += 1
                continue
            claim = SourceClaim.model_validate({field: row[field] for field in SourceClaim.model_fields if field in row})
            exact.add(key)
            restore.append({**claim.model_dump(), "id": "preserved-" + digest(encode([key, direct]))[:24],
                            "origin": "previous unchanged-source draft"})
    return restore, {"accepted": len(restore), **dict(counts)}


def repair_direct_mapping(retained, proposed, sources):
    """Use an exact-text, same-member refinement to repair an existing citation."""
    if proposed.get("certainty") != "observed" or not positions(proposed, sources):
        return None
    relevant_paths = {ref["path"] for key in retained["evidence"] if (ref := sources.resolve(key))}
    if not relevant_paths or any(path not in relevant_paths for path, _, _ in positions(proposed, sources)):
        return None
    detail = retained.get("detail") or {}
    current = proposed.get("detail") or {}
    if not detail or proposed.get("certainty") != retained.get("certainty"):
        return None
    # Refine locations only. Do not rewrite the assertion or its prior qualifications.
    locations = [*detail.get("evidence_locations", []),
                 *(loc for loc in current.get("evidence_locations", []) if loc["role"] == "direct")]
    return {**retained, "evidence": list(dict.fromkeys([*retained["evidence"], *proposed["evidence"]])),
            "detail": {**detail, "evidence_locations": locations}}


def score(discovery, sources, claims):
    ledger = coverage_ledger(discovery, sources, claims)
    return {
        "critical_covered": sum(block["covered"] for row in ledger for block in row["functional_blocks"]
                                if block["materiality"] == "critical"),
        "material_covered": sum(row["material_covered"] for row in ledger),
        "direct_findings": sum(bool(positions(row, sources)) for row in claims if row["section"] != "inventory"),
    }


def contradicts(candidate, existing, sources):
    """Reject explicit clashes at the same directly cited implementation."""
    def normalize(value):
        return "".join((value or "").casefold().split())

    detail = candidate.get("detail") or {}
    proposed = {normalize(branch["condition"]): normalize(branch.get("outcome"))
                for branch in detail.get("branches", []) if branch.get("outcome")}
    source_refs = positions(candidate, sources)
    for row in existing:
        if row["section"] != candidate["section"] or not any(
                path == prior and begin <= end2 and start2 <= end for path, begin, end in source_refs
                for prior, start2, end2 in positions(row, sources)):
            continue
        observed = row.get("detail") or {}
        if detail.get("formula") and observed.get("formula") and source_refs == positions(row, sources):
            if normalize(detail["formula"]) != normalize(observed["formula"]):
                return True
        for branch in observed.get("branches", []):
            if (condition := normalize(branch["condition"])) in proposed and branch.get("outcome"):
                if proposed[condition] != normalize(branch["outcome"]):
                    return True
    return False
