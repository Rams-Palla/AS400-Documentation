"""Structural accounting for independently expected and analyst-observed material facts.

This module checks source identity and authored detail, not semantic truth. An
independent expectation is never created from an analyst's own observation.
"""

from collections import Counter, defaultdict
from hashlib import sha256
import json


KINDS = {"branch", "outcome", "call", "database", "interface"}
DISPOSITIONS = {"supported", "unresolved", "not_applicable"}
MATERIAL_SECTIONS = {
    "branch": {"rules"}, "outcome": {"programs", "rules", "batch"},
    "call": {"programs", "rules", "batch", "dependencies"},
    "database": {"database", "structures"}, "interface": {"interfaces"},
}
EFFECT_FIELDS = {
    "outcome": ("outputs", "exceptions"), "call": ("steps", "lineage"),
    "database": ("affected_data", "outputs", "lineage"),
    "interface": ("inputs", "outputs", "lineage"),
}


def _normalized(value):
    return " ".join(value.casefold().split()) if isinstance(value, str) else ""


def _identity(row):
    return tuple(row.get(key) for key in ("role", "path", "sha256", "start", "end", "kind",
                                            "proposition", "outcome"))


def _identifier(row):
    payload = json.dumps(_identity(row), ensure_ascii=False, separators=(",", ":"))
    return sha256(payload.encode("utf-8")).hexdigest()[:20]


def _structured_effect_reason(claim, observation, strict):
    kind = observation["kind"]
    if claim.get("section") not in MATERIAL_SECTIONS[kind]:
        return "claim_section_not_applicable_to_observation_kind"
    detail = claim.get("detail") or {}
    outcome = observation["outcome"]
    if kind == "branch":
        for branch in detail.get("branches", []):
            if not isinstance(branch, dict) or not all(_normalized(branch.get(k)) for k in ("condition", "action")):
                continue
            if strict:
                if all(branch.get(k) == observation.get(k) for k in ("condition", "action", "outcome")):
                    return None
            elif _normalized(branch.get("outcome")) == _normalized(outcome):
                return None
    else:
        if strict:
            condition = observation.get("condition")
            guards = detail.get("preconditions", [])
            if (observation.get("action") is not None or
                    (condition is None and guards) or
                    (condition is not None and (not _normalized(condition) or condition not in guards))):
                return "structured_condition_does_not_match_observation"
        for field in EFFECT_FIELDS[kind]:
            for effect in detail.get(field, []):
                if (effect == outcome if strict else _normalized(effect) == _normalized(outcome)):
                    return None
    return "structured_effect_does_not_match_observation"


def _direct_support_reason(claim, observation, references, *, strict=False):
    detail = claim.get("detail") or {}
    if claim.get("certainty") != "observed":
        return "claim_not_observed"
    # Old response caches have no explicit material anchors. Never discard supplied
    # anchors during aggregation, including when checking independent v2 reviews.
    strict = strict or any(observation.get(k) is not None for k in ("evidence_id", "condition", "action"))
    if strict and not observation.get("evidence_id"):
        return "missing_observation_evidence_id"
    reason = "no_direct_evidence_location"
    direct = [loc for loc in detail.get("evidence_locations", [])
              if isinstance(loc, dict) and loc.get("role") == "direct"]
    bind_guard = strict and observation["kind"] != "branch" and len(detail.get("preconditions", [])) > 1
    bind_effect = (bind_guard or any(loc.get("effect") is not None for loc in direct) or
                   strict and len({(loc.get("evidence_id"), loc.get("start"), loc.get("end"))
                                   for loc in direct}) > 1)
    if direct:
        reason = "direct_location_does_not_match_observation"
    for location in direct:
        evidence_id = location.get("evidence_id")
        ref = references.get(evidence_id)
        if ((strict and evidence_id != observation["evidence_id"])
                or evidence_id not in claim.get("evidence", []) or not ref or ref.get("path") != observation["path"]
                or ref.get("sha256") != observation["sha256"]
                or location.get("start") != observation["start"] or location.get("end") != observation["end"]
                or not ref["start"] <= location["start"] <= location["end"] <= ref["end"]
                or location["end"] - location["start"] >= 24):
            continue
        if bind_effect and location.get("effect") != observation["outcome"]:
            reason = "direct_location_effect_mismatch"
            continue
        if (bind_guard or location.get("condition") is not None) and location.get("condition") != observation.get("condition"):
            reason = "direct_location_condition_mismatch"
            continue
        return _structured_effect_reason(claim, observation, strict)
    return reason


def _direct_support(claim, observation, references):
    return _direct_support_reason(claim, observation, references) is None


def _material_anchors_match(claim, observation, anchors):
    """Require exact structured material facts for a versioned review."""
    if observation["outcome"] != anchors["outcome"]:
        return False
    detail = claim.get("detail") or {}
    if observation.get("evidence_id") is not None and any(
            observation.get(k) != anchors[k] for k in ("condition", "action")):
        return False
    if observation["kind"] == "branch":
        return any(isinstance(branch, dict) and
                   all(branch.get(key) == anchors[key] for key in ("condition", "action", "outcome"))
                   for branch in detail.get("branches", []))
    preconditions = detail.get("preconditions", [])
    if observation.get("evidence_id") is not None and len(preconditions) > 1:
        # Direct support already bound this exact effect and guard to the same
        # site. Other operations in this block can have independent conditions.
        if anchors["condition"] not in preconditions:
            return False
    elif preconditions != ([anchors["condition"]] if anchors["condition"] is not None else []):
        return False
    return any(anchors["effect"] in (detail.get(field) or []) for field in EFFECT_FIELDS[observation["kind"]])


def material_obligation_report(role, result, discovery, manifest=None):
    """Reconcile accepted, direct findings with a separate reviewed expectation set."""
    manifest = manifest or discovery.get("repository_manifest", {})
    members = {row["path"]: row for row in manifest.get("inventory", []) if row.get("entry_type") == "file"}
    facts = {row["id"]: row for row in discovery.get("facts", [])}
    references = dict(facts)
    for member in members.values():
        for span in member.get("evidence_spans", []):
            references[span["id"]] = {**span, "path": member["path"], "sha256": member.get("sha256")}
    claims = {row.get("id"): row for row in result.get("claims", []) if isinstance(row, dict) and row.get("id")}
    history = [row for row in result.get("historical_material_observations", [])
               if isinstance(row, dict) and row.get("role", role) == role]
    observed = []
    for raw in result.get("material_observations", []):
        if not isinstance(raw, dict) or raw.get("role", role) != role:
            continue
        path = raw.get("path")
        member = members.get(path)
        row = {**raw, "role": role}
        row["id"] = _identifier(row)
        row["historical"] = bool(row.get("superseded_by"))
        claim = claims.get(row.get("claim_id"))
        identity_valid = (member is not None and member.get("sha256") == row.get("sha256")
                          and row.get("kind") in KINDS and isinstance(row.get("start"), int)
                          and isinstance(row.get("end"), int) and 1 <= row["start"] <= row["end"]
                          <= member.get("line_count", 0) and bool(_normalized(row.get("proposition")))
                          and bool(_normalized(row.get("outcome"))))
        if not identity_valid:
            reason = "invalid_observation_identity"
        elif not claim:
            reason = row.get("claim_exclusion_reason") or "no_accepted_claim"
        else:
            reason = _direct_support_reason(claim, row, references)
        supported = bool(not row["historical"] and identity_valid and row.get("status") == "supported"
                         and claim and reason is None)
        row["validated_status"] = "supported" if supported else (
            row.get("status") if identity_valid and row.get("status") in {"unresolved", "not_applicable"}
            else "unresolved")
        row["direct_support"] = supported
        row["support_exclusion_reason"] = None if supported else reason
        observed.append(row)

    expected_raw = discovery.get("material_obligations")
    current = [row for row in observed if not row["historical"]]
    if not expected_raw:
        return {"status": "NOT_MEASURED", "expected": [], "observed": observed,
                "historical_observations": history, "outstanding": [],
                "members": {}, "totals": {"expected": 0, "supported": 0, "unresolved": 0,
                                           "not_applicable": sum(row["validated_status"] == "not_applicable"
                                                                 for row in current), "observed": len(current),
                                           "historical": len(history) + len(observed) - len(current)}}
    versioned = discovery.get("material_review", {}).get("schema") == "reviewed-material-obligations/v2"
    accepted = defaultdict(list)
    for row in current:
        if row["direct_support"]:
            accepted[_identity(row)].append(row)
    prepared = []
    for raw in expected_raw:
        if not isinstance(raw, dict) or role not in raw.get("roles", [raw.get("role")]):
            continue
        row = {key: raw.get(key) for key in ("path", "sha256", "start", "end", "proposition", "outcome", "kind")}
        row["role"] = role
        row["id"] = raw.get("id") or _identifier(row)
        prepared.append((raw, row))
    selected = {}
    ambiguous = set()
    equivalence_candidates = []
    semantic_review_candidates = []
    review_sites = Counter(tuple(row[key] for key in ("path", "sha256", "start", "end", "kind"))
                           for _, row in prepared)
    for raw, row in prepared:
        member = members.get(row["path"])
        if (row["kind"] != "branch" or not member or member.get("sha256") != row["sha256"] or
                review_sites[tuple(row[key] for key in ("path", "sha256", "start", "end", "kind"))] != 1):
            continue
        for item in current:
            if (not item["direct_support"] or _identity(item) == _identity(row) or
                    any(item[key] != row[key] for key in ("path", "sha256", "start", "end", "kind"))):
                continue
            # This is only a review question. A v1 review cannot authorize an
            # equivalence; v2 also requires the same outcome and exact anchors.
            v2_eligible = bool(versioned and item["outcome"] == row["outcome"] and
                               _material_anchors_match(claims[item["claim_id"]], item, raw["anchors"]))
            semantic_review_candidates.append({"obligation_id": row["id"], "role": role,
                "observation": {key: item[key] for key in
                    ("path", "sha256", "start", "end", "kind", "proposition", "outcome")},
                "v2_contract_eligible": v2_eligible})
    if versioned:
        equivalences = {(entry["obligation_id"], entry["role"]): entry["observation"]
                        for entry in discovery.get("material_equivalences", [])}
        candidates = {}
        for raw, row in prepared:
            member = members.get(row["path"])
            if not member or member.get("sha256") != row["sha256"]:
                candidates[row["id"]] = []
                continue
            eligible = [item for item in current if item["direct_support"] and
                        _material_anchors_match(claims[item["claim_id"]], item, raw["anchors"])]
            if row["kind"] == "branch" and (row["id"], role) not in equivalences:
                for item in eligible:
                    if (item["path"], item["sha256"], item["start"], item["end"], item["kind"],
                            item["outcome"]) == (row["path"], row["sha256"], row["start"],
                                                  row["end"], row["kind"], row["outcome"]) and (
                            item["proposition"] != row["proposition"]):
                        equivalence_candidates.append({"obligation_id": row["id"], "role": role,
                            "observation": {key: item[key] for key in
                                ("path", "sha256", "start", "end", "kind", "proposition", "outcome")}})
            exact = [(item, "exact") for item in eligible if _identity(item) == _identity(row)]
            approved = equivalences.get((row["id"], role))
            alternate = [(item, "equivalence") for item in eligible if approved is not None and
                         _identity(item) == _identity({**approved, "role": role})]
            candidates[row["id"]] = exact if exact else alternate
        counts = Counter(id(item) for options in candidates.values() for item, _ in options)
        for _, row in prepared:
            options = candidates[row["id"]]
            if len(options) == 1 and counts[id(options[0][0])] == 1:
                selected[row["id"]] = options[0]
            elif len(options) > 1 or (options and counts[id(options[0][0])] > 1):
                ambiguous.add(row["id"])
    expected = []
    outstanding = []
    per_member = defaultdict(Counter)
    for raw, row in prepared:
        member = members.get(row["path"])
        source_valid = bool(member and member.get("sha256") == row["sha256"])
        if versioned:
            match, match_type = selected.get(row["id"], (None, None))
        else:
            matches = accepted[_identity(row)] if source_valid else []
            match = matches.pop(0) if matches else None
        row["status"] = "supported" if match else "unresolved"
        row["claim_id"] = match.get("claim_id") if match else None
        row["batch"] = match.get("batch") if match else None
        row["reason"] = "independent source hash differs from manifest" if not source_valid else (
            "no matching direct, structured finding" if not match else None)
        if versioned:
            review = discovery["material_review"]
            row["match_type"] = match_type
            row["reviewer"] = review.get("reviewer")
            row["reviewed_at"] = review.get("reviewed_at")
            row["review_digest"] = review.get("content_sha256")
            if row["id"] in ambiguous:
                row["reason"] = "ambiguous directly supported observations"
        expected.append(row)
        per_member[row["path"]]["expected"] += 1
        per_member[row["path"]][row["status"]] += 1
        if not match:
            outstanding.append(row)
    members_report = {path: {"status": "unresolved" if counts["unresolved"] else "supported",
                             "expected": counts["expected"], "supported": counts["supported"],
                             "unresolved": counts["unresolved"]} for path, counts in sorted(per_member.items())}
    return {"status": "unresolved" if outstanding else "supported", "expected": expected,
            "observed": observed, "historical_observations": history,
            "outstanding": outstanding, "members": members_report,
            "unapproved_equivalence_candidates": equivalence_candidates,
            "unapproved_semantic_review_candidates": semantic_review_candidates,
            "totals": {"expected": len(expected), "supported": len(expected) - len(outstanding),
                       "unresolved": len(outstanding), "not_applicable": sum(
                            row["validated_status"] == "not_applicable" for row in current),
                        "observed": len(current), "historical": len(history) + len(observed) - len(current)}}
