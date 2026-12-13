"""Limited, source-compatible continuation of an existing documentation revision."""
from collections import Counter, defaultdict
from pathlib import Path
import re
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


def assertion_key(row):
    return row["section"], " ".join(row["text"].casefold().rstrip(".").split())


def carry_previous(current, old_document, sources):
    """Retain verified exact citations for omitted locations and flag overlaps for review."""
    if not old_document:
        return [], {"accepted": 0, "overlapping": 0}
    if old_document["source_sha256"] != sources.archive_sha256:
        raise ValueError("The earlier draft documents a different source snapshot.")
    current_by_path = defaultdict(list)
    exact = {assertion_key(row) for row in current}
    associated = {pair[role] for pair in old_document.get("feature_associations", []) for role in ("rule", "program")}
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
            key = assertion_key(row)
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
            if row["id"] not in associated and all(any(left <= start <= end <= right and right - left <= end - start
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


def recover_associations(current, pairs, old_document, sources):
    if old_document["source_sha256"] != sources.archive_sha256:
        raise ValueError("Historical associations require the same source snapshot.")
    previous = {row["id"]: row for section in old_document["sections"] for row in section["claims"]}
    by_identity = defaultdict(list)
    for row in current:
        by_identity[assertion_key(row)].append(row)
    existing = {(link["program"], link["rule"]) for link in pairs}
    audit = []
    for old in old_document.get("feature_associations", []):
        resolved = {}
        for role in ("program", "rule"):
            prior_claim = previous[old[role]]
            options = [row for row in by_identity[assertion_key(prior_claim)]
                       if positions(row, sources) == positions(prior_claim, sources)
                       and not contradicts(row, [prior_claim], sources)]
            if len(options) == 1 and positions(options[0], sources):
                resolved[role] = options[0]
        status = "unresolved identity or evidence"
        if len(resolved) == 2:
            program, rule = resolved["program"], resolved["rule"]
            key = program["id"], rule["id"]
            direct = {role: positions(claim, sources) for role, claim in resolved.items()}
            verified_locations = [{**ref, "supports": [
                role for role, locations in direct.items() if any(
                    path == ref["path"] and start <= ref["start"] <= ref["end"] <= end
                    for path, start, end in locations)]} for ref in old["source"]]
            verified = bool(verified_locations) and all(ref["supports"] for ref in verified_locations) and {
                role for ref in verified_locations for role in ref["supports"]} == {"program", "rule"}
            if verified:
                status = "preserved" if key in existing else "restored"
                if status == "restored":
                    pairs.append({"program": key[0], "rule": key[1], "source": verified_locations,
                                  "provenance": "compatible historical assertion and verified source"})
                    existing.add(key)
        audit.append({"program": old["program"], "rule": old["rule"], "status": status})
    return audit


def repair_direct_mapping(retained, proposed, sources):
    """Use an exact-text, same-member refinement to repair an existing citation."""
    if proposed.get("certainty") != "observed" or not positions(proposed, sources):
        return None
    relevant_paths = {ref["path"] for key in retained["evidence"] if (ref := sources.resolve(key))}
    if not relevant_paths or any(path not in relevant_paths for path, _, _ in positions(proposed, sources)):
        return None
    detail = retained.get("detail") or {}
    current = proposed.get("detail") or {}
    if proposed.get("certainty") != retained.get("certainty"):
        return None
    proposed_locations = [loc for loc in current.get("evidence_locations", [])
                          if loc["role"] == "direct" and loc["evidence_id"] in proposed["evidence"]
                          and (ref := sources.resolve(loc["evidence_id"])) and ref["path"] in relevant_paths
                          and ref["start"] <= loc["start"] <= loc["end"] <= ref["end"]
                          and loc["end"] - loc["start"] < 24]
    locations = [*detail.get("evidence_locations", []),
                 *proposed_locations]
    mapped = {key: value for key, value in current.items() if key != "replaces_claim"} if not detail else detail
    new_refs = [loc["evidence_id"] for loc in locations if loc["role"] == "direct"]
    return {**retained, "evidence": list(dict.fromkeys([*retained["evidence"], *new_refs])),
            "detail": {**mapped, "evidence_locations": locations}}


def repair_historical_mappings(claims, previous, sources):
    """Reuse unambiguous exact-assertion evidence from a verified same-source draft."""
    if previous["source_sha256"] != sources.archive_sha256:
        raise ValueError("Historical evidence requires the same source snapshot.")
    archived = defaultdict(list)
    traces = {row["claim_id"]: row["evidence"] for row in previous["traceability"]}
    for section in previous["sections"]:
        for claim in section["claims"]:
            if claim.get("semantic_review") not in {"supported", "not validated"} or not positions(claim, sources):
                continue
            refs = traces.get(claim["id"], [])
            if refs and all(ref.get("verification") == "verified snapshot" and
                            (current := sources.resolve(ref["id"])) and current["path"] == ref["path"]
                            and current["sha256"] == ref.get("sha256") for ref in refs):
                archived[assertion_key(claim)].append(claim)
    revised, repaired = [], []
    for claim in claims:
        candidates = archived.get(assertion_key(claim), [])
        if claim["section"] in {"programs", "rules"} and len(candidates) == 1 and not positions(claim, sources):
            if replacement := repair_direct_mapping(claim, candidates[0], sources):
                repaired.append(claim["id"])
                claim = replacement
        revised.append(claim)
    return revised, repaired


def apply_scoped_replacements(retained, proposed, eligible, sources):
    """Replace a queued assertion only when its authored successors cover its source scope."""
    replacements = defaultdict(list)
    additions = []
    for row in proposed:
        if target := (row.get("detail") or {}).get("replaces_claim"):
            replacements[target].append(row)
        else:
            additions.append(row)

    result, audit = [], []
    consolidated = set()
    for row in retained:
        key = row["id"]
        options = replacements.get(key)
        if key not in eligible or not options or positions(row, sources):
            result.append(row)
            continue
        cited = {ref["path"] for ident in row["evidence"] if (ref := sources.resolve(ident))}
        if row["section"] == "rules" and len(cited) > 1 and any((item.get("detail") or {}).get("branches") for item in options):
            checked_options = verified_decision_replacements(row, options, cited, sources)
            if checked_options:
                result.extend(checked_options)
                audit.append({"original": key, "status": "corrected into source-checked operation rules",
                              "replacements": [item["id"] for item in checked_options]})
                for other in retained:
                    if other["id"] != key and duplicate_composite(row, other, cited, sources):
                        consolidated.add(other["id"])
                        audit.append({"original": other["id"], "status": "consolidated duplicate composite",
                                      "replacements": [item["id"] for item in checked_options]})
                continue
        checked = {path for item in options for path, _, _ in positions(item, sources)}
        security_observation = (
            row.get("certainty") == "inferred" and row["section"] == "rules" and len(options) == 1
            and options[0]["section"] == "security" and len(cited) == 1
            and not (row.get("detail") or {}).get("branches") and
            whole_member_observation(options[0], next(iter(cited)), sources)
        )
        valid_processing = bool(cited) and cited == checked and all(
            item["section"] == row["section"] and item.get("certainty") == "observed"
            and positions(item, sources) and not contradicts(item, retained, sources) for item in options)
        if not (security_observation or valid_processing):
            audit.append({"original": key, "status": "rejected replacement", "candidates": [item["id"] for item in options]})
            result.append(row)
            continue
        result.extend(options)
        audit.append({"original": key, "status": "reclassified scoped observation" if security_observation else "corrected",
                      "replacements": [item["id"] for item in options]})
    return [row for row in result if row["id"] not in consolidated], additions, audit


def duplicate_composite(original, candidate, paths, sources):
    if candidate["section"] != original["section"] or ":" not in original["text"] or ":" not in candidate["text"]:
        return False
    candidate_paths = {ref["path"] for ident in candidate["evidence"] if (ref := sources.resolve(ident))}
    if candidate_paths != paths:
        return False

    def clauses(row):
        body = re.sub(r"\([^()]*\)", "", row["text"].split(":", 1)[1].casefold())
        return [" ".join(value.split()) for value in body.split(";")]

    return len(clauses(original)) > 1 and clauses(original) == clauses(candidate)


def verified_decision_replacements(original, options, paths, sources):
    """Verify each replacement's authored condition and result against a producing site."""
    from .developer import result_sites

    sites = {path: list(result_sites(path, sources.lines(path), sources.paths[path]["kind"])) for path in paths}

    def normalize(value):
        return re.sub(r"\s+", "", value.casefold())

    def describes_code(code, value):
        return bool(re.search(r"(?<![\w-])" + re.escape(code) + r"(?![\w-])", value, re.I))

    expected = {site["code"] for entries in sites.values() for site in entries
                if describes_code(site["code"], original["text"])}
    if not expected:
        return []
    accepted, checked_paths, checked_codes = [], set(), set()
    for row in options:
        detail = row.get("detail") or {}
        branches = detail.get("branches", [])
        locations = positions(row, sources)
        owners = {path for path, _, _ in locations}
        if row["section"] not in {"rules", "database"} or row.get("certainty") != "observed" or not branches or len(owners) != 1:
            continue
        path, = owners
        if path not in sites:
            continue
        matched = []
        for branch in branches:
            condition = normalize(branch["condition"].split(" (", 1)[0])
            matches = [site for site in sites[path] if normalize(site["condition"]) == condition
                       and describes_code(site["code"], branch["action"])
                       and bool(re.search(r"\breturn\b", branch["action"], re.I)) == (site["disposition"] == "returns")
                       and any(first <= site["line"] <= site["result_line"] <= last for _, first, last in locations)]
            if not matches:
                break
            matched.extend(matches)
        else:
            direct = []
            for site in matched:
                reference = sources.read(path, site["line"])
                if reference.get("id") in row["evidence"] and site["result_line"] <= reference["end"]:
                    direct.append({"evidence_id": reference["id"], "start": site["line"],
                                   "end": site["result_line"], "role": "direct"})
            if not direct or len(direct) != len(matched):
                continue
            context = [{**loc, "role": "context"} if loc["role"] == "direct" else loc
                       for loc in detail["evidence_locations"]]
            accepted.append({**row, "section": "rules", "detail": {**detail, "kind": "business policy",
                             "evidence_locations": [*context, *{(loc["evidence_id"], loc["start"], loc["end"]): loc
                                                                  for loc in direct}.values()]}})
            checked_paths.add(path)
            checked_codes.update(site["code"] for site in matched)
    return accepted if paths == checked_paths and expected <= checked_codes else []


def whole_member_observation(row, path, sources):
    detail = row.get("detail") or {}
    if not detail.get("limitations") or row.get("certainty") != "inferred":
        return False
    lines = set()
    for loc in detail.get("evidence_locations", []):
        ref = sources.resolve(loc["evidence_id"])
        if ref and loc["evidence_id"] in row["evidence"] and ref["path"] == path and loc["role"] == "context":
            if ref["start"] <= loc["start"] <= loc["end"] <= ref["end"]:
                lines.update(range(loc["start"], loc["end"] + 1))
    return bool(lines) and len(lines) == len(sources.lines(path))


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
