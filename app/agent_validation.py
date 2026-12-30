"""Independent deterministic checks for agent contract, evidence, and processing output."""


def validate_agent_output(agent, result, discovery, sources=None, prior=()):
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
    inventory = {row["path"]: row for row in discovery.get("inventory", [])}
    seen, identifiers, covered, cited = set(), {}, set(), set()
    for field in ("claims", "dependencies", "source_edges"):
        rows = result.get(field, [])
        if not isinstance(rows, list):
            errors.append(f"{field} must be a list")
            continue
        for number, row in enumerate(rows, 1):
            label = f"{field} {number}"
            refs = row.get("evidence") if isinstance(row, dict) else None
            if not isinstance(refs, list) or not refs or not all(isinstance(k, str) for k in refs):
                errors.append(f"{label} has invalid evidence references")
                continue
            if field == "claims":
                if not all(isinstance(row.get(k), str) and row[k].strip() for k in ("section", "text")):
                    errors.append(f"{label} lacks section or text")
                    continue
                identity = (row["section"], row["text"].strip().casefold(), tuple(sorted(refs)))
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
                covered.add(path)
                cited.add(key)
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
    lost = [row.get("id") for output in prior for row in output["claims"]
            if not cited.intersection(row["evidence"])]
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
    if processing and not processing.get("summary", {}).get("complete", False):
        warnings.append("one or more expected source evidence spans were not submitted successfully")
    sections = sorted({row.get("section") for row in claims
                       if isinstance(row, dict) and isinstance(row.get("section"), str)}) if isinstance(result, dict) else []
    return {"agent": agent, "status": "FAILED" if errors else "PASSED", "errors": errors,
            "warnings": warnings, "claims_checked": len(claims), "missing_components": sorted(expected - covered), "semantic_accuracy": "UNVERIFIED",
            "missing_sections": missing_sections, "uncited_upstream_claims": lost,
            "sections_present": sections,
            "evidence_processing": processing.get("summary", {}).get("complete", "NOT_MEASURED"),
            "unsupported_claim_assessment": "citation existence checked; semantic support not certified",
            "semantic_completeness": "NOT_CERTIFIED_BY_STRUCTURAL_VALIDATION"}


def completeness_gate(discovery, analysis, manifest=None):
    """Keep inventory, evidence, semantic citations, dependencies, and validation distinct."""
    manifest = manifest or discovery.get("repository_manifest", {})
    expected_files = len(discovery.get("inventory", []))
    manifest_files = manifest.get("summary", {}).get("files_discovered", 0)
    inventory_complete = expected_files == manifest_files and manifest.get("summary", {}).get("inventory_complete", False)
    inventory_complete = inventory_complete and {
        (row["path"], row.get("sha256")) for row in manifest.get("inventory", []) if row.get("entry_type") == "file"
    } == {(row["path"], row.get("sha256")) for row in discovery.get("inventory", [])}
    roles = {name: analysis.get(name, {}) for name in ("A1", "A2")}
    validations = {name: item.get("metrics", {}).get("validation", {}).get("status", "NOT_MEASURED")
                   for name, item in roles.items()}
    processing = {name: item.get("metrics", {}).get("source_processing", {}).get("summary") for name, item in roles.items()}
    from .repository_manifest import dependency_graph
    edges = discovery.get("dependency_graph", {}).get("edges")
    if edges is None:
        edges = dependency_graph(discovery)["edges"]
    dep_resolved = sum(bool(edge.get("target_is_export_member")) for edge in edges)
    dep_unresolved = len(edges) - dep_resolved
    semantic = {}
    for name, item in roles.items():
        rows = item.get("metrics", {}).get("source_processing", {}).get("files", [])
        owner_paths = {row["path"] for row in manifest.get("inventory", [])
                       if row.get("entry_type") == "file" and row.get("primary_agent") == name
                       and row.get("analysis_eligible")}
        applicable = [row for row in rows if row.get("path") in owner_paths
                      and row.get("status") not in {"skipped_by_role", "no_extractable_evidence_spans"}]
        cited_paths = {row["path"] for row in applicable if row.get("cited_evidence_spans")}
        if processing[name] is None:
            facts = {row["id"]: row["path"] for row in discovery.get("facts", [])}
            cited_paths = owner_paths.intersection(facts.get(key) for claim in item.get("claims", [])
                                                   for key in claim.get("evidence", []))
        cited = len(cited_paths)
        by_path = {row["path"]: row for row in applicable}
        component_status = {}
        for path in sorted(owner_paths):
            row = by_path.get(path)
            if row is None:
                state = "CITED_UNVERIFIED" if path in cited_paths else "UNMEASURED"
            elif row.get("status") == "incomplete":
                state = "PARTIAL" if row.get("evidence_spans_submitted") else "UNPROCESSED"
            else:
                state = "CITED_UNVERIFIED" if path in cited_paths else "PROCESSED_WITHOUT_CITATION"
            component_status[path] = state
        semantic[name] = {"components": component_status, "files_with_cited_evidence": cited, "files_applicable": len(owner_paths),
                          "coverage_percent": round(100 * cited / len(owner_paths), 1) if owner_paths else None,
                          "unverified_components": sorted(owner_paths),
                          "missing_citations": sorted(owner_paths - cited_paths),
                          "measure": "source files cited by at least one accepted agent finding; not semantic completeness"}
    failures = [role for role, status in validations.items() if status != "PASSED"]
    evidence_incomplete = [role for role, report in processing.items()
                           if report is not None and not report.get("complete", False)]
    semantic_files_cited = all(
        report.get("coverage_percent") in {None, 100.0} for report in semantic.values())
    if not inventory_complete or failures:
        status = "BLOCKED"
    elif evidence_incomplete:
        status = "INCOMPLETE"
    else:
        status = "PARTIAL"  # Semantic verification is unavailable.
    return {"schema": "pre-a3-completeness/v1", "status": status,
            "documentation_readiness": "BLOCKED" if status == "BLOCKED" else "PARTIAL_ONLY",
            "semantic_accuracy": "UNVERIFIED",
            "unresolved_dispositions": [row["path"] for row in manifest.get("inventory", [])
                                        if row.get("disposition") == "UNRESOLVED"],
            "inventory": {"files_discovered": expected_files, "manifest_files": manifest_files,
                          "complete": inventory_complete,
                          "classified": manifest.get("summary", {}).get("files_classified", 0),
                          "unresolved": manifest.get("summary", {}).get("files_unresolved", 0)},
            "evidence_processing": processing, "semantic_analysis": semantic,
            "semantic_file_citation_coverage_complete": bool(semantic_files_cited),
            "dependencies": {"edges": len(edges), "resolved": dep_resolved, "unresolved": dep_unresolved,
                             "coverage_percent": round(100 * dep_resolved / len(edges), 1) if edges else None},
            "agent_validation": validations,
            "blockers": (["Repository manifest does not account for every discovered file."] if not inventory_complete else []) +
                        [f"{role} output did not pass deterministic validation (status: {validations[role]})."
                         for role in failures],
            "limitations": ["Structural validation does not certify semantic correctness.",
                            "Unresolved dependencies remain explicit and require source or SME resolution."]}
