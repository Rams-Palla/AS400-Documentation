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
    from collections import defaultdict
    findings = defaultdict(set)
    bindings = defaultdict(set)
    reviewed = set()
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
                if field == "claims":
                    locations = (row.get("detail") or {}).get("evidence_locations", [])
                    direct = [loc for loc in locations if loc.get("evidence_id") == key]
                    if any(not start <= loc["start"] <= loc["end"] <= end for loc in direct):
                        errors.append(f"{label} invalid direct coordinates")
                    if locations and not any(loc.get("role") in {"direct", "declaration"} for loc in direct):
                        continue
                    if row.get("certainty") == "unresolved":
                        continue
                    findings[path].add(row["section"])
                    reviewed.add((row["section"], key))
                elif key == refs[0]:
                    findings[path].add("dependencies")
                    if row.get("resolved"):
                        bindings[path, row.get("category"), row.get("target")].add(row["resolved"])
                covered.add(path)
                cited.add(key)
    if any(len(values) > 1 for values in bindings.values()):
        errors.append("Conflicting dependency targets")
    obligations = []
    accepts = {"calls": {"dependencies", "batch"}, "database": {"database", "structures", "dependencies"},
               "structure": {"structures", "interfaces"}, "interfaces": {"interfaces", "dependencies"}}
    for component in discovery.get("repository_manifest", {}).get("inventory", []):
        for duty in component.get("responsibilities", {}).get(agent, []):
            path = component["path"]
            evidence = findings[path]
            met = bool(evidence) if duty in {"interpretation", "classification"} else bool(
                evidence & accepts.get(duty, {duty}))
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
    lost = [row.get("id") for output in prior for row in output["claims"]
            if not any((row["section"], key) in reviewed for key in row["evidence"])]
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
    citation_gaps = isinstance(result.get("gaps"), list) and any(
        isinstance(gap, str) and gap.startswith("A3 citation review required") for gap in result["gaps"])
    if citation_gaps:
        warnings.append("Invalid source locations excluded during A3 generation require review.")
    incomplete = bool(citation_gaps or missing_sections or lost or expected - covered or any(
        item["status"] == "UNRESOLVED" for item in obligations))
    dimensions = {"schema": "FAILED" if any("list" in e or "lacks" in e for e in errors) else "PASSED",
                  "references": "FAILED" if any("evidence" in e or "range" in e or "coordinates" in e for e in errors) else "PASSED",
                  "mandatory_content": "INCOMPLETE" if missing_sections else "PASSED" if required else "NOT_APPLICABLE",
                  "component_coverage": "INCOMPLETE" if incomplete else "PASSED" if obligations else "NOT_APPLICABLE",
                  "dependencies": "FAILED" if any("relationship" in e or "dependency" in e for e in errors) else "UNVERIFIED" if bindings else "NOT_APPLICABLE",
                  "preservation": "INCOMPLETE" if lost else "PASSED" if prior else "NOT_APPLICABLE",
                  "claim_support": "UNVERIFIED" if claims else "NOT_APPLICABLE", "semantic_assurance": "UNVERIFIED"}
    return {"agent": agent, "status": "FAILED" if errors else "INCOMPLETE" if incomplete else
            "PASSED_WITH_LIMITATIONS" if claims or warnings else "PASSED", "errors": errors,
            "dimensions": dimensions, "obligations": obligations,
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
    edges = analysis.get("dependency_graph", discovery.get("dependency_graph", {})).get("edges")
    if edges is None:
        edges = dependency_graph(discovery)["edges"]
    dep_resolved = sum(bool(edge.get("target_is_export_member")) for edge in edges)
    dep_unresolved = len(edges) - dep_resolved
    semantic = {}
    for name, item in roles.items():
        rows = item.get("metrics", {}).get("source_processing", {}).get("files", [])
        owner_paths = {row["path"] for row in manifest.get("inventory", [])
                       if row.get("entry_type") == "file" and name in row.get("responsibilities", [row.get("primary_agent")])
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
    failures = [role for role, state in validations.items() if state not in USABLE]
    obligations = {role: item.get("metrics", {}).get("validation", {}).get("obligations", [])
                   for role, item in roles.items()}
    required_files = [row for row in manifest.get("inventory", []) if row.get("analysis_eligible")]
    missing_owner = [row["path"] for row in required_files if not row.get("responsibilities")]
    accounted = {(role, item["path"], item["required"]) for role, items in obligations.items()
                 for item in items if item.get("status") == "CITED_UNVERIFIED"}
    outstanding_duties = [{"agent": role, "path": row["path"], "required": duty}
                          for row in required_files for role, duties in row.get("responsibilities", {}).items()
                          for duty in duties if (role, row["path"], duty) not in accounted]
    outstanding = []
    for role, report in processing.items():
        if report is None:
            continue
        outcomes = {span["evidence_id"]: span["status"]
                    for row in roles[role]["metrics"]["source_processing"]["files"]
                    for span in row.get("evidence_span_status", [])}
        outstanding.extend((role, span["id"]) for row in required_files if role in row.get("responsibilities", {})
                           for span in row["evidence_spans"] if outcomes.get(span["id"]) not in
                           {"PROCESSED", "PROCESSED_FROM_CACHE"})
    semantic_files_cited = all(r["coverage_percent"] in {None, 100.0} for r in semantic.values())
    if failures or not inventory_complete or missing_owner or any(edge.get("conflict") for edge in edges):
        status, readiness = "BLOCKED", "BLOCKED"
    elif outstanding or any(r is not None and not r.get("complete") for r in processing.values()):
        status, readiness = "INCOMPLETE", "PARTIAL_ONLY"
    elif (outstanding_duties or "INCOMPLETE" in validations.values() or any(r is None for r in processing.values())
          or manifest["summary"]["files_unresolved"] or manifest["summary"].get("files_unresolved_disposition")
          or any(e["classification"] in {"unresolved", "ambiguous", "dynamic"} for e in edges)):
        status, readiness = "PARTIAL", "PARTIAL_ONLY"
    else:
        status, readiness = "COMPLETE", "READY_WITH_LIMITATIONS"
    return {"schema": "pre-a3-completeness/v1", "status": status,
            "documentation_readiness": readiness, "missing_owners": missing_owner, "outstanding_spans": outstanding,
            "responsibilities": obligations, "outstanding_responsibilities": outstanding_duties,
            "publication_readiness": readiness,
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


USABLE = {"PASSED", "PASSED_WITH_LIMITATIONS", "INCOMPLETE"}
