"""Independent deterministic checks for agent contract, evidence, and processing output."""


def validate_agent_output(agent, result, discovery, sources=None):
    errors = []
    warnings = []
    if not isinstance(result, dict) or not isinstance(result.get("claims"), list):
        errors.append("claims must be a list")
    else:
        known = {item["id"] for item in discovery.get("facts", [])}
        records = [("claim", row) for row in result["claims"]]
        records.extend(("dependency", row) for row in result.get("dependencies", []))
        for number, (kind, claim) in enumerate(records, 1):
            if not isinstance(claim, dict) or not claim.get("evidence"):
                errors.append(f"{kind} {number} has no evidence references")
                continue
            invalid = [key for key in claim["evidence"] if key not in known and
                       (sources is None or sources.resolve(key) is None)]
            if invalid:
                errors.append(f"{kind} {number} has invalid evidence references")
    if not isinstance(result, dict) or not isinstance(result.get("gaps"), list):
        errors.append("gaps must be a list")
    processing = (result.get("metrics", {}).get("source_processing", {})
                  if isinstance(result, dict) else {})
    if processing and not processing.get("summary", {}).get("complete", False):
        warnings.append("one or more expected source evidence spans were not submitted successfully")
    sections = sorted({row.get("section") for row in result.get("claims", [])
                       if isinstance(row, dict) and row.get("section")}) if isinstance(result, dict) else []
    return {"agent": agent, "status": "FAILED" if errors else "PASSED", "errors": errors,
            "warnings": warnings, "claims_checked": len(result.get("claims", [])) if isinstance(result, dict) else 0,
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
    roles = {name: analysis.get(name, {}) for name in ("A1", "A2")}
    validations = {name: item.get("metrics", {}).get("validation", {}).get("status", "NOT_MEASURED")
                   for name, item in roles.items()}
    processing = {name: item.get("metrics", {}).get("source_processing", {}).get("summary") for name, item in roles.items()}
    edges = discovery.get("edges", [])
    dep_resolved = sum(bool(edge.get("resolved")) for edge in edges)
    dep_unresolved = len(edges) - dep_resolved
    semantic = {}
    for name, item in roles.items():
        rows = item.get("metrics", {}).get("source_processing", {}).get("files", [])
        owner_paths = {row["path"] for row in manifest.get("inventory", [])
                       if row.get("entry_type") == "file" and row.get("primary_agent") == name
                       and row.get("analysis_eligible")}
        applicable = [row for row in rows if row.get("path") in owner_paths
                      and row.get("status") not in {"skipped_by_role", "no_extractable_evidence_spans"}]
        cited = sum(bool(row.get("cited_evidence_spans")) for row in applicable)
        semantic[name] = {"files_with_cited_evidence": cited, "files_applicable": len(applicable),
                          "coverage_percent": round(100 * cited / len(applicable), 1) if applicable else None,
                          "measure": "source files cited by at least one accepted agent finding; not semantic completeness"}
    failures = [role for role, status in validations.items() if status != "PASSED"]
    evidence_incomplete = [role for role, report in processing.items()
                           if report is not None and not report.get("complete", False)]
    semantic_measured = all(processing.get(role) is not None for role in ("A1", "A2"))
    semantic_files_cited = semantic_measured and all(
        report.get("coverage_percent") in {None, 100.0} for report in semantic.values())
    if not inventory_complete or failures:
        status = "BLOCKED"
    elif evidence_incomplete:
        status = "INCOMPLETE"
    elif (not semantic_files_cited or manifest.get("summary", {}).get("files_unresolved", 0)
          or dep_unresolved or "NOT_MEASURED" in validations.values()):
        status = "PARTIAL"
    else:
        status = "COMPLETE"
    return {"schema": "pre-a3-completeness/v1", "status": status,
            "inventory": {"files_discovered": expected_files, "manifest_files": manifest_files,
                          "complete": inventory_complete,
                          "classified": manifest.get("summary", {}).get("files_classified", 0),
                          "unresolved": manifest.get("summary", {}).get("files_unresolved", 0)},
            "evidence_processing": processing, "semantic_analysis": semantic,
            "semantic_file_citation_coverage_complete": bool(semantic_files_cited),
            "dependencies": {"edges": len(edges), "resolved": dep_resolved, "unresolved": dep_unresolved,
                             "coverage_percent": round(100 * dep_resolved / len(edges), 1) if edges else 100.0},
            "agent_validation": validations,
            "blockers": (["Repository manifest does not account for every discovered file."] if not inventory_complete else []) +
                        [f"{role} output did not pass deterministic validation (status: {validations[role]})."
                         for role in failures],
            "limitations": ["Structural validation does not certify semantic correctness.",
                            "Unresolved dependencies remain explicit and require source or SME resolution."]}
