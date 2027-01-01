"""Independent deterministic checks for agent contract, evidence, and processing output."""

from collections import defaultdict
from hashlib import sha256
import json
import re


def claim_identity(claim):
    """Compare material assertions, preserving ordered effects and exact source locations."""
    def content(value):
        if isinstance(value, dict):
            return {key: content(item) for key, item in value.items() if item not in (None, "", [], {})}
        if isinstance(value, list):
            return [content(item) for item in value]
        return value

    detail = {key: value for key, value in (claim.get("detail") or {}).items()
              if key not in {"equivalent_feature_labels", "related_unit_headings", "replaces_claim"}}
    parts = (claim["section"], " ".join(claim["text"].split()).rstrip("."),
             sorted(set(claim["evidence"])), claim.get("certainty"), content(detail))
    return sha256(json.dumps(parts, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def reconcile_claims(prior, candidates, *, survivors=None, merge_targets=None, merged=None, rejected=(), lineage=()):
    """Build a sidecar from the current claim population, never trusting previous A3 IDs."""
    # Section rework can prepend earlier A3 findings as context for the two analysts.
    analysts = [output for output in prior if output.get("metrics", {}).get("agent") in {"A1", "A2"}]
    origins = [{"upstream_claim_id": claim.get("id"), "identity": claim_identity(claim)}
               for output in (analysts if len(analysts) == 2 else prior) for claim in output.get("claims", [])]
    if not origins:
        origins = [{"upstream_claim_id": row["upstream_claim_id"], "identity": row["identity"]}
                   for row in lineage]
    merged = merged or {}
    reasons = {row["claim_id"]: row["reason"] for row in rejected if row["claim_id"] not in merged}
    matches, removals = defaultdict(set), defaultdict(set)
    direct = set()
    for claim in candidates:
        ident = claim.get("id")
        if not ident or claim.get("certainty") == "unresolved":
            continue
        key = claim_identity(claim)
        target = merged.get(ident, ident)
        if target in reasons:
            removals[key].add(reasons[target])
        elif survivors is None or target in survivors:
            matches[key].add(target)
            if ident == target:
                direct.add((key, target))
    rows, assigned = [], set()
    for origin in origins:
        key = origin["identity"]
        ids = sorted(matches[key])
        if len(ids) == 1 and origin["upstream_claim_id"]:
            status = "retained" if (key, ids[0]) in direct and ids[0] not in assigned else "merged"
            if status == "retained":
                assigned.add(ids[0])
            gap = None
            if status == "merged" and merge_targets is not None and ids[0] not in merge_targets:
                status, ids = "unresolved", []
                gap = f'Upstream claim {origin["upstream_claim_id"]} unresolved: merge lacks review support.'
        else:
            status = "rejected" if not ids and removals[key] else "unresolved"
            reason = "; ".join(sorted(removals[key])) if status == "rejected" else (
                "ambiguous documentation matches" if ids else "no equivalent documented finding")
            gap = f'Upstream claim {origin["upstream_claim_id"]} {status}: {reason.rstrip(".")}.'
            ids = []
        rows.append({**origin, "disposition": status, "claim_ids": ids, "gap": gap})
    return rows


def validate_agent_output(agent, result, discovery, sources=None, prior=()):
    from .repository_manifest import PROCESSED_FILES, processing_records, processing_required, processing_state
    from .material_obligations import material_obligation_report

    errors = []
    warnings = []
    result = result if isinstance(result, dict) else {}
    claims = result.get("claims")
    if not isinstance(claims, list):
        errors.append("claims must be a list")
        claims = []
    if not claims and not result.get("dependencies") and discovery.get("facts"):
        warnings.append("No documented findings")
        if not result.get("gaps"):
            errors.append("Missing findings and limitations")
    known = {row["id"]: row for row in discovery.get("facts", [])}
    call_facts = defaultdict(list)
    for fact in known.values():
        if fact.get("category") in {"program call", "program invocation", "dynamic call", "batch submission"}:
            call_facts[fact["path"]].append(fact)
    inventory = {row["path"]: row for row in discovery.get("inventory", [])}
    seen, identifiers, covered, cited = set(), {}, set(), set()
    findings = defaultdict(set)
    bindings = defaultdict(set)
    reviewed = []
    for field in ("claims", "dependencies", "source_edges"):
        rows = result.get(field, [])
        if not isinstance(rows, list):
            errors.append(f"{field} must be a list")
            continue
        for number, row in enumerate(rows, 1):
            label = f"{field} {number}"
            row_error_start = len(errors)
            refs = row.get("evidence") if isinstance(row, dict) else None
            if not isinstance(refs, list) or not refs or not all(isinstance(k, str) for k in refs):
                errors.append(f"{label} has invalid evidence references")
                continue
            if field == "claims":
                if not all(isinstance(row.get(k), str) and row[k].strip() for k in ("section", "text")):
                    errors.append(f"{label} lacks section or text")
                    continue
                identity = claim_identity(row) if agent == "A3" else (
                    row["section"], row["text"].strip().casefold(), tuple(sorted(refs)))
                if identity in seen:
                    warnings.append(f"{label} repeats a finding")
                seen.add(identity)
                if row.get("id") and not isinstance(row["id"], str):
                    errors.append(f"{label} invalid id")
                elif row.get("id") and identifiers.setdefault(row["id"], identity) != identity:
                    errors.append(f"{label} conflicting claim id")
            elif not row.get("target") or not row.get("category") or (
                    row.get("resolved") and (not isinstance(row["resolved"], str) or row["resolved"] not in inventory)):
                errors.append(f"{label} inconsistent relationship")
            valid_before = len(errors)
            has_support = False
            supported_call_paths = set()
            for key in refs:
                ref = known.get(key) or (sources.resolve(key) if sources else None)
                if not ref or ref.get("path") not in inventory:
                    errors.append(f"{label} has invalid evidence references")
                    continue
                path, start = ref["path"], ref["start"]
                end = ref.get("end", start)
                if not 1 <= start <= end <= inventory[path]["line_count"]:
                    errors.append(f"{label} invalid line range")
                if field != "claims" and key == refs[0] and (row.get("path", path) != path or
                        not isinstance(row.get("start", start), int) or not start <= row.get("start", start) <= end):
                    errors.append(f"{label} relationship source mismatch")
                if field == "claims":
                    locations = (row.get("detail") or {}).get("evidence_locations", [])
                    direct = [loc for loc in locations if loc.get("evidence_id") == key]
                    if any(not start <= loc["start"] <= loc["end"] <= end for loc in direct):
                        errors.append(f"{label} invalid direct coordinates")
                    if locations and not any(loc.get("role") in {"direct", "declaration"} for loc in direct):
                        continue
                    if row.get("certainty") == "unresolved":
                        continue
                    if row["section"] == "programs":
                        detail = row.get("detail") or {}
                        actions = [value for field_name in ("steps", "lineage")
                                   for value in detail.get(field_name, []) if isinstance(value, str)]
                        for loc in direct:
                            if (loc.get("role") != "direct" or not isinstance(loc.get("start"), int)
                                    or not isinstance(loc.get("end"), int)
                                    or not start <= loc["start"] <= loc["end"] <= end
                                    or loc["end"] - loc["start"] >= 24):
                                continue
                            for fact in call_facts[path]:
                                if not loc["start"] <= fact["start"] <= fact.get("end", fact["start"]) <= loc["end"]:
                                    continue
                                target = fact.get("target", "")
                                if target and any(re.search(r"\b(?:call|invoke|submit|run|execute|dispatch)\w*\b", action, re.I)
                                                  and re.search(rf"(?<![\w@$#]){re.escape(target)}(?![\w@$#])", action, re.I)
                                                  for action in actions):
                                    supported_call_paths.add(path)
                    findings[path].add(row["section"])
                    has_support = True
                elif key == refs[0]:
                    findings[path].add("dependencies")
                    if row.get("resolved"):
                        bindings[path, row.get("category"), row.get("target")].add(row["resolved"])
                covered.add(path)
                cited.add(key)
            if has_support and len(errors) == valid_before and isinstance(row.get("id"), str):
                reviewed.append(row)
            if field == "claims" and len(errors) == row_error_start:
                for path in supported_call_paths:
                    findings[path].add("calls")
    if any(len(values) > 1 for values in bindings.values()):
        errors.append("Conflicting dependency targets")
    obligations = []
    accepts = {"calls": {"calls", "dependencies", "batch"}, "database": {"database", "structures", "dependencies"},
               "structure": {"structures", "interfaces"}, "interfaces": {"interfaces", "dependencies"}}
    for component in discovery.get("repository_manifest", {}).get("inventory", []):
        for duty in component.get("responsibilities", {}).get(agent, []):
            path = component["path"]
            evidence = findings[path]
            met = (bool(evidence) if duty == "interpretation" else
                   bool(evidence & {"inventory", "classification"}) if duty == "classification" else
                   bool(evidence & accepts.get(duty, {duty})))
            obligations.append({"path": path, "required": duty, "status": "CITED_UNVERIFIED" if met else "UNRESOLVED"})
    expected = {r["path"] for r in discovery.get("repository_manifest", {}).get("inventory", [])
                if r.get("analysis_eligible") and (agent == "A3" or r.get("primary_agent") == agent)}
    required = set()
    if agent == "A1":
        required = {"programs" for row in inventory.values() if row.get("kind") in {"CL", "RPG", "RPGLE", "SQLRPGLE"}}
        if any(row.get("category") == "branch rule" for row in known.values()):
            required.add("rules")
    elif agent == "A2":
        if any(row.get("kind") in {"Physical file", "Logical file", "Db2 SQL"} for row in inventory.values()):
            required.add("database")
    elif agent == "A3":
        required = {"overview", "inventory"} | {claim["section"] for output in prior for claim in output["claims"]}
    missing_sections = sorted(required - {row.get("section") for row in claims if isinstance(row, dict)
                                         and isinstance(row.get("section"), str)})
    lineage = reconcile_claims(prior, reviewed) if agent == "A3" else []
    lost = [row["upstream_claim_id"] for row in lineage if row["gap"]]
    if lost or missing_sections:
        warnings.append("Missing sections or upstream evidence require review")
    if expected - covered:
        warnings.append("Missing component evidence")
    if not isinstance(result.get("gaps"), list) or not all(isinstance(g, str) for g in result["gaps"]):
        errors.append("gaps must be a list")
    metrics = result.get("metrics", {})
    processing = metrics.get("source_processing", {}) if isinstance(metrics, dict) else None
    if not isinstance(processing, dict) or not isinstance(processing.get("summary", {}), dict):
        errors.append("Malformed processing metrics")
        processing = {}
    processing_complete = processing.get("summary", {}).get("complete", "NOT_MEASURED")
    if processing:
        ledger = processing_records(result, agent)
        processing_complete = processing_complete is True and all(
            processing_state(entry, agent, ledger.get(entry["path"])) in PROCESSED_FILES
            for entry in discovery.get("repository_manifest", {}).get("inventory", [])
            if entry.get("entry_type") == "file" and processing_required(entry, agent))
        if not processing_complete:
            warnings.append("Required source files or evidence spans lack verified processing completion.")
    sections = sorted({row.get("section") for row in claims
                       if isinstance(row, dict) and isinstance(row.get("section"), str)}) if isinstance(result, dict) else []
    citation_gaps = isinstance(result.get("gaps"), list) and any(
        isinstance(gap, str) and gap.startswith(f"{agent} citation review required") for gap in result["gaps"])
    if citation_gaps:
        warnings.append(f"Invalid source locations excluded during {agent} generation require review.")
    material_gaps = agent in {"A1", "A2"} and isinstance(result.get("gaps"), list) and any(
        isinstance(gap, str) and gap.startswith(f"{agent} material review required") for gap in result["gaps"])
    if material_gaps:
        warnings.append(f"Unresolved {agent} material findings require review.")
    incomplete = bool(citation_gaps or material_gaps or missing_sections or lost or expected - covered or any(
        item["status"] == "UNRESOLVED" for item in obligations))
    material = (material_obligation_report(agent, result, discovery)
                if agent in {"A1", "A2"} else {"status": "NOT_MEASURED", "expected": [], "observed": [],
                                                 "outstanding": [], "members": {}, "totals": {}})
    incomplete = incomplete or bool(material["outstanding"])
    dimensions = {"schema": "FAILED" if any("list" in e or "lacks" in e for e in errors) else "PASSED",
                  "references": "FAILED" if any("evidence" in e or "range" in e or "coordinates" in e for e in errors) else "PASSED",
                  "mandatory_content": "INCOMPLETE" if missing_sections else "PASSED" if required else "NOT_APPLICABLE",
                  "component_coverage": "INCOMPLETE" if incomplete else "PASSED" if obligations else "NOT_APPLICABLE",
                  "dependencies": "FAILED" if any("relationship" in e or "dependency" in e for e in errors) else "UNVERIFIED" if bindings else "NOT_APPLICABLE",
                  "preservation": "INCOMPLETE" if lost else "PASSED" if prior else "NOT_APPLICABLE",
                  "claim_support": "UNVERIFIED" if claims else "NOT_APPLICABLE", "semantic_assurance": "UNVERIFIED"}
    return {"agent": agent, "status": "FAILED" if errors else "INCOMPLETE" if incomplete or processing_complete is False else
            "PASSED_WITH_LIMITATIONS" if claims or warnings else "PASSED", "errors": errors,
            "dimensions": dimensions, "obligations": obligations, "material_obligations": material,
            "warnings": warnings, "claims_checked": len(claims), "missing_components": sorted(expected - covered), "semantic_accuracy": "UNVERIFIED",
            "missing_sections": missing_sections, "uncited_upstream_claims": lost,
            **({"claim_lineage": lineage} if agent == "A3" else {}),
            "sections_present": sections,
            "evidence_processing": processing_complete,
            "unsupported_claim_assessment": "citation existence checked; semantic support not certified",
            "semantic_completeness": "NOT_CERTIFIED_BY_STRUCTURAL_VALIDATION"}


def completeness_gate(discovery, analysis, manifest=None):
    """Assess source boundaries, evidence, semantic citations and dependency validation."""
    manifest = manifest or discovery.get("repository_manifest", {})
    discovered = discovery.get("inventory", [])
    expected_files = len(discovered)
    manifest_files = manifest.get("summary", {}).get("files_discovered", 0)
    manifest_rows = [row for row in manifest.get("inventory", []) if row.get("entry_type") == "file"]
    boundary = manifest.get("source_boundary", {})
    snapshot = boundary.get("snapshot_files")
    upstream = boundary.get("upstream", {"status": "UNMEASURED"})
    from .repository_manifest import (PROCESSED_FILES, PROCESSED_SPANS, dependency_graph,
                                      processing_records, processing_required, processing_state, reconcile_files,
                                      span_outcomes)
    from .material_obligations import material_obligation_report
    discovery_check = manifest_check = {"status": "UNMEASURED"}
    if snapshot is not None:
        discovery_check = reconcile_files(snapshot, discovered)
        manifest_check = reconcile_files(snapshot, manifest_rows)
    inventory_inconsistent = (
        not manifest.get("summary", {}).get("inventory_complete", False)
        or not (expected_files == manifest_files == len(manifest_rows))
        or manifest.get("source_sha256") != discovery.get("archive_sha256")
        or discovery_check["status"] == "MISMATCH" or manifest_check["status"] == "MISMATCH"
        or {(row["path"], row.get("sha256")) for row in manifest_rows} !=
        {(row["path"], row.get("sha256")) for row in discovered}
    )
    inventory_complete = snapshot is not None and not inventory_inconsistent
    upstream_inconsistent = upstream.get("required_entries_complete") is False
    roles = {name: analysis.get(name, {}) for name in ("A1", "A2")}
    validations = {name: item.get("metrics", {}).get("validation", {}).get("status", "NOT_MEASURED")
                   for name, item in roles.items()}
    processing = {name: item.get("metrics", {}).get("source_processing", {}).get("summary") for name, item in roles.items()}
    ledgers = {name: processing_records(item, name) for name, item in roles.items()}
    role_files = {name: {row["path"]: row for row in manifest_rows if processing_required(row, name)}
                  for name in roles}
    role_states = {name: {path: processing_state(entry, name, ledgers[name].get(path))
                          for path, entry in entries.items()} for name, entries in role_files.items()}
    processing = {name: {**summary, "complete": all(state in PROCESSED_FILES for state in role_states[name].values())}
                  if isinstance(summary, dict) else None for name, summary in processing.items()}
    edges = analysis.get("dependency_graph", discovery.get("dependency_graph", {})).get("edges")
    if edges is None:
        edges = dependency_graph(discovery)["edges"]
    dep_resolved = sum(bool(edge.get("target_is_export_member")) for edge in edges)
    dep_unresolved = len(edges) - dep_resolved
    semantic = {}
    for name, item in roles.items():
        owner_paths = {path for path, entry in role_files[name].items() if entry.get("analysis_eligible")}
        cited_paths = {path for path in owner_paths if (record := ledgers[name].get(path))
                       and record.get("sha256") == role_files[name][path].get("sha256")
                       and record.get("cited_evidence_spans")}
        if processing[name] is None:
            facts = {row["id"]: row["path"] for row in discovery.get("facts", [])}
            cited_paths = owner_paths.intersection(facts.get(key) for claim in item.get("claims", [])
                                                   for key in claim.get("evidence", []))
        cited = len(cited_paths)
        component_status = {}
        for path in sorted(owner_paths):
            if path in cited_paths:
                state = "CITED_UNVERIFIED"
            elif role_states[name][path] in PROCESSED_FILES:
                state = "PROCESSED_WITHOUT_CITATION"
            elif processing[name] is None:
                state = "UNMEASURED"
            else:
                record = ledgers[name].get(path) or {}
                state = "PARTIAL" if record.get("evidence_spans_submitted") else "UNPROCESSED"
            component_status[path] = state
        semantic[name] = {"components": component_status, "files_with_cited_evidence": cited, "files_applicable": len(owner_paths),
                          "coverage_percent": round(100 * cited / len(owner_paths), 1) if owner_paths else None,
                          "unverified_components": sorted(owner_paths),
                          "missing_citations": sorted(owner_paths - cited_paths),
                          "measure": "verified processing records with cited spans; not accepted finding coverage or semantic completeness"}
    failures = [role for role, state in validations.items() if state not in USABLE]
    obligations = {role: item.get("metrics", {}).get("validation", {}).get("obligations", [])
                   for role, item in roles.items()}
    material = {role: material_obligation_report(role, item, discovery, manifest)
                for role, item in roles.items()}
    outstanding_material = [row for role in ("A1", "A2") for row in material[role]["outstanding"]]
    required_files = [row for row in manifest.get("inventory", []) if row.get("analysis_eligible")]
    missing_owner = [row["path"] for row in required_files if not row.get("responsibilities")]
    accounted = {(role, item["path"], item["required"]) for role, items in obligations.items()
                 for item in items if item.get("status") == "CITED_UNVERIFIED"}
    outstanding_duties = [{"agent": role, "path": row["path"], "required": duty}
                          for row in required_files for role, duties in row.get("responsibilities", {}).items()
                          for duty in duties if (role, row["path"], duty) not in accounted]
    outstanding_files = [{"agent": role, "path": path, "status": state}
                         for role, states in role_states.items() for path, state in states.items()
                         if state not in PROCESSED_FILES and (processing[role] is not None or state != "pending")]
    outstanding = []
    for item in outstanding_files:
        role, path = item["agent"], item["path"]
        entry = role_files[role][path]
        record = ledgers[role].get(path)
        outcomes = span_outcomes(entry, record)
        outstanding.extend((role, span["id"]) for span in entry.get("evidence_spans", [])
                           if outcomes.get(span["id"]) not in PROCESSED_SPANS)
    semantic_files_cited = (all(r["coverage_percent"] == 100.0 for r in semantic.values()
                                if r["files_applicable"])
                            if any(r["files_applicable"] for r in semantic.values()) else None)
    if failures or inventory_inconsistent or upstream_inconsistent or missing_owner or any(edge.get("conflict") for edge in edges):
        status, readiness = "BLOCKED", "BLOCKED"
    elif outstanding_files:
        status, readiness = "INCOMPLETE", "PARTIAL_ONLY"
    elif (not inventory_complete or outstanding_duties or outstanding_material or "INCOMPLETE" in validations.values()
          or any(processing[role] is None and role_files[role] for role in roles)
          or manifest["summary"]["files_unresolved"] or manifest["summary"].get("files_unresolved_disposition")
          or any(e["classification"] in {"unresolved", "ambiguous", "dynamic"} for e in edges)):
        status, readiness = "PARTIAL", "PARTIAL_ONLY"
    else:
        status, readiness = "COMPLETE", "READY_WITH_LIMITATIONS"
    return {"schema": "pre-a3-completeness/v1", "status": status,
            "documentation_readiness": readiness, "missing_owners": missing_owner, "outstanding_spans": outstanding,
            "outstanding_processing_files": outstanding_files,
            "responsibilities": obligations, "outstanding_responsibilities": outstanding_duties,
            "material_obligations": material, "outstanding_material_obligations": outstanding_material,
            "material_review": discovery.get("material_review"),
            "publication_readiness": readiness,
            "semantic_accuracy": "UNVERIFIED",
            "unresolved_dispositions": [row["path"] for row in manifest.get("inventory", [])
                                        if row.get("disposition") == "UNRESOLVED"],
            "inventory": {"files_discovered": expected_files, "manifest_files": manifest_files,
                          "complete": inventory_complete,
                          "snapshot_files": len(snapshot) if snapshot is not None else None,
                          "discovery_reconciliation": discovery_check, "manifest_reconciliation": manifest_check,
                          "classified": manifest.get("summary", {}).get("files_classified", 0),
                          "unresolved": manifest.get("summary", {}).get("files_unresolved", 0)},
            "upstream": upstream,
            "evidence_processing": processing, "semantic_analysis": semantic,
            "semantic_file_citation_coverage_complete": semantic_files_cited,
            "dependencies": {"edges": len(edges), "resolved": dep_resolved, "unresolved": dep_unresolved,
                             "coverage_percent": round(100 * dep_resolved / len(edges), 1) if edges else None},
            "agent_validation": validations,
            "blockers": (["Discovery or repository manifest does not reconcile with the source snapshot."] if inventory_inconsistent else []) +
                        (["Required upstream source declarations do not reconcile with the accepted snapshot."] if upstream_inconsistent else []) +
                        [f"{role} output did not pass deterministic validation (status: {validations[role]})."
                         for role in failures],
            "limitations": ["Structural validation does not certify semantic correctness.",
                            "Unresolved dependencies remain explicit and require source or SME resolution."] +
                           (["Upstream source coverage is unmeasured without a reliable full inventory."]
                            if upstream["status"] == "UNMEASURED" else [])}


USABLE = {"PASSED", "PASSED_WITH_LIMITATIONS", "INCOMPLETE"}
