"""Deterministic, persisted inventory and dependency view for a source snapshot."""
import json
import re
from collections import Counter, defaultdict
from hashlib import file_digest
from pathlib import Path
from io import BytesIO
from zipfile import ZipFile

from .discovery import DDS, PROGRAMS, classify, excluded_by_root, export_metadata, source_boundary
from .source_evidence import SOURCE_KINDS, SPAN_COORDINATES, UNAVAILABLE_SOURCE, SourceEvidence
from .store import digest


def _directories(archive, files):
    """Return explicit ZIP directories plus every parent implied by a file path."""
    found = set()
    with ZipFile(archive if isinstance(archive, Path) else BytesIO(archive)) as source:
        for info in source.infolist():
            if info.is_dir():
                name = info.filename.rstrip("/")
                if name:
                    found.add(name)
    for path in files:
        parts = path.split("/")[:-1]
        for end in range(1, len(parts) + 1):
            found.add("/".join(parts[:end]))
    return sorted(found)


def ownership(kind):
    """Primary routing is explicit; both analysts retain cross-repository retrieval."""
    if kind in PROGRAMS or kind in {"Operational notes", "Operational script"}:
        return "A1", ["A2"]
    if kind in DDS or kind in {"Db2 SQL", "Interface sample", "Data fixture"}:
        return "A2", ["A1"]
    if kind in {"Copybook", "Binder"}:
        return "A2", ["A1"]
    if kind == "Export manifest":
        return None, [], "Export metadata; retained for traceability, not semantic source analysis."
    return "A1", ["A2"]


def responsibilities(kind, categories=(), source_lines=()):
    categories = set(categories)
    interface_source = any(re.search(
        r"^\s*(?:\d{6}\s*)?(?:DCL-PI\b|DCL-PR\b|LINKAGE\s+SECTION\b|PROCEDURE\s+DIVISION\s+USING\b|"
        r"EXPORT\s+SYMBOL\b|CPYFRMIMPF\b|CPYTOIMPF\b)|\b(?:FROMSTMF|TOSTMF)\s*\(",
        line, re.I) for line in source_lines
        if line.strip() and not line.lstrip().startswith(("//", "--", "/*", "*>", "#")))
    if kind == "Export manifest":
        return {}
    if kind in PROGRAMS:
        result = {"A1": ["programs"]}
        if categories & {"branch rule", "logic"}:
            result["A1"].append("rules")
        if categories & {"program call", "program invocation", "dynamic call", "batch submission"}:
            result["A1"].append("calls")
        if interface_source or "interface stream" in categories:
            result["A2"] = ["interfaces"]
        if any(c.startswith("SQL") or c in {"file declaration", "record I/O", "file override"} for c in categories):
            result.setdefault("A2", []).append("database")
        return result
    if kind in {"Other", "Text"}:
        return {"A1": ["interpretation"], "A2": ["classification"]}
    if kind == "Copybook":
        return {"A1": ["interpretation"], "A2": ["structure", "interfaces"] if interface_source else ["structure"]}
    if kind in DDS or kind == "Db2 SQL":
        return {"A2": ["database"]}
    if kind in {"Data fixture", "Interface sample", "Binder"}:
        return {"A2": ["interfaces"] if interface_source else ["classification"]}
    if ownership(kind)[0] == "A2":
        return {"A2": ["interfaces"]}
    return {"A1": ["interpretation"]}


def assigned(sources, path, role):
    scheduled = getattr(sources, "processing_roles", {}).get(path)
    if scheduled is not None:
        return role in scheduled
    policy = getattr(sources, "responsibilities", {}).get(path)
    if policy is None:
        return not (role == "A1" and sources.paths[path]["kind"] in DDS)
    return role in policy


def reconcile_files(snapshot, records):
    """Compare exact ZIP paths and byte hashes with one inventory projection."""
    rows = defaultdict(list)
    for row in records:
        rows[row["path"]].append(row.get("sha256"))
    by_name = defaultdict(set)
    for path in rows:
        by_name[path.casefold()].add(path)
    duplicate_paths = sorted(path for path, hashes in rows.items() if len(hashes) > 1)
    conflicting_paths = sorted(path for path, hashes in rows.items()
                               if len(set(hashes)) > 1 or len(by_name[path.casefold()]) > 1)
    missing = sorted(snapshot.keys() - rows.keys())
    unexpected = sorted(rows.keys() - snapshot.keys())
    mismatches = [{"path": path, "expected": snapshot[path]["sha256"],
                   "observed": sorted(set(rows[path]), key=lambda value: value or "")}
                  for path in sorted(snapshot.keys() & rows.keys())
                  if any(value != snapshot[path]["sha256"] for value in rows[path])]
    return {"status": "MISMATCH" if any((missing, unexpected, mismatches, duplicate_paths, conflicting_paths)) else "COMPLETE",
            "missing_paths": missing, "unexpected_paths": unexpected, "hash_mismatches": mismatches,
            "duplicate_paths": duplicate_paths, "conflicting_paths": conflicting_paths}


def reconcile_upstream(files, snapshot):
    """Account for declared members, with a coverage denominator only for a full inventory."""
    metadata, declarations, duplicates, complete_inventories, invalid_rows = export_metadata(files)
    exclusions, boundary_error = source_boundary(files)
    accepted = {path.casefold(): path for path in snapshot}
    full_inventory = next(iter(complete_inventories.values()), set())
    scope_conflict = any(paths != full_inventory for paths in complete_inventories.values())
    missing, excluded, mismatches = [], [], []
    for key, locations in sorted(declarations.items()):
        path = locations[0]["path"]
        if key not in accepted:
            target = excluded if excluded_by_root(path, exclusions) else missing
            target.append(path)
        elif (expected := metadata.get(key, {}).get("sha256")) and expected.casefold() != snapshot[accepted[key]]["sha256"]:
            mismatches.append({"path": accepted[key], "expected": expected, "observed": snapshot[accepted[key]]["sha256"]})

    measured = bool(complete_inventories) and not (scope_conflict or invalid_rows or boundary_error
                                                   or any(row["conflicting"] for row in duplicates))
    unexpected = sorted(path for key, path in accepted.items()
                        if measured and key not in full_inventory and classify(path, {}) != "Export manifest")
    complete = not (missing or unexpected or mismatches or scope_conflict or invalid_rows or boundary_error
                    or any(row["conflicting"] for row in duplicates))
    status = "UNMEASURED"
    if measured:
        status = "MISMATCH" if not complete else "COMPLETE_WITH_EXCLUSIONS" if exclusions else "COMPLETE"
    return {"status": status,
            "required_entries_complete": complete, "complete_declarations": sorted(complete_inventories),
            "declared_members": len(declarations), "missing_paths": missing, "unexpected_paths": unexpected,
            "hash_mismatches": mismatches, "duplicate_metadata": duplicates, "invalid_metadata_rows": invalid_rows,
            "conflicting_inventory_scopes": scope_conflict, "boundary_error": boundary_error,
            "configured_exclusions": exclusions, "excluded_declared_paths": excluded}


def build_manifest(discovery, archive, analyses=None):
    """Build all-file accounting, stable evidence-span IDs and source-backed edges."""
    sources = SourceEvidence(archive, discovery)
    try:
        return _build_manifest(discovery, archive, analyses or {}, sources)
    finally:
        sources.files.close()


def _build_manifest(discovery, archive, analyses, sources):
    snapshot = {}
    for path in sorted(sources.files):
        info = sources.files.archive.getinfo(path)
        with sources.files.archive.open(info) as stream:
            snapshot[path] = {"bytes": info.file_size, "sha256": file_digest(stream, "sha256").hexdigest()}
    discovery_rows = discovery.get("inventory", [])
    discovery_check = reconcile_files(snapshot, discovery_rows)
    unverified = set(discovery_check["missing_paths"] + discovery_check["duplicate_paths"] +
                     discovery_check["conflicting_paths"]) | {row["path"] for row in discovery_check["hash_mismatches"]}
    files = {row["path"]: row for row in discovery_rows}
    outgoing = defaultdict(list)
    for edge in discovery.get("edges", []):
        outgoing[edge["path"]].append({
            "category": edge["category"], "target": edge.get("target"),
            "resolved_path": edge.get("resolved") or None, "resolution": edge.get("resolution"),
            "evidence_id": edge["id"], "line": edge["start"],
            "certainty": "static candidate" if edge.get("resolution") == "export candidate" else "unresolved",
        })

    categories = defaultdict(set)
    for fact in discovery.get("facts", []):
        categories[fact["path"]].add(fact["category"])
    entries = []
    for path, member in snapshot.items():
        row = files.get(path, {}) if path not in unverified else {}
        kind = row.get("kind") or classify(path, sources.metadata.get(path.casefold(), {}))
        owner, cross_access, *exclusion = ownership(kind)
        is_classified = kind != "Other"
        encoding = row.get("encoding", "")
        interface_lines = (sources.lines(path) if kind in PROGRAMS | {"Data fixture", "Interface sample", "Binder", "Copybook"}
                           and path in sources.paths and path not in unverified else ())
        duties = responsibilities(kind, categories[path], interface_lines)
        if exclusion or kind not in SOURCE_KINDS:
            evidence_status, reason = "excluded", exclusion[0] if exclusion else "Non-source member"
        elif path in unverified:
            evidence_status, reason = "decode_failed", "Discovery record did not reconcile with the snapshot"
        else:
            evidence_status = sources.source_status(path)
            reason = {
                "empty": "The member contains no bytes.",
                "blank": "The decoded member contains only whitespace or no text.",
                "evidence_projection_rejected": "Decoded source contains control characters rejected by the evidence policy.",
                "unsupported_ccsid": encoding,
                "decode_failed": encoding,
            }.get(evidence_status)
        spans = sources.spans(path) if evidence_status == "available" else ()
        evidence_eligible = bool(spans)
        entries.append({
            "entry_type": "file", "path": path, "name": path.rsplit("/", 1)[-1],
            "extension": path.rsplit(".", 1)[-1].lower() if "." in path.rsplit("/", 1)[-1] else "",
            **member, "source_type": kind,
            "classification_status": "CLASSIFIED" if is_classified else "UNRESOLVED",
            "analysis_eligible": evidence_eligible,
            "disposition": "ELIGIBLE" if evidence_eligible else "EXCLUDED" if evidence_status == "excluded" else "UNRESOLVED",
            "responsibilities": duties if evidence_eligible else {},
            "processing_roles": (sorted(set(duties) | ({"A1"} if kind == "Db2 SQL" and evidence_eligible else set())
                                        | ({"A2"} if kind in PROGRAMS and evidence_eligible else set()))
                                 if evidence_status != "excluded" else []),
            "source_evidence_status": evidence_status,
            "classification_reason": "Unrecognized source type, provisional analysis required" if not is_classified else kind,
            "primary_agent": owner, "cross_agent_access": cross_access,
            "ownership_status": "RESOLVED" if owner else "UNRESOLVED",
            "exclusion_reason": reason,
            "line_count": row.get("line_count", 0),
            "evidence_spans": [{key: span[key] for key in ("id", "sha256", *SPAN_COORDINATES) if key in span}
                               for span in spans],
            "dependencies": outgoing.get(path, []),
            "processing_errors": [reason] if evidence_status in UNAVAILABLE_SOURCE else [],
        })

    directories = [{"entry_type": "directory", "path": path, "classification_status": "CLASSIFIED",
                    "disposition": "CONTAINER", "analysis_eligible": False}
                   for path in _directories(archive, snapshot)]
    entries = sorted([*directories, *entries], key=lambda row: (row["path"].casefold(), row["entry_type"]))
    file_entries = [row for row in entries if row["entry_type"] == "file"]
    counts = Counter(row["disposition"] for row in file_entries)
    manifest_check = reconcile_files(snapshot, file_entries)
    manifest = {
        "schema": "repository-manifest/v1", "source_sha256": discovery["archive_sha256"],
        "inventory": entries,
        "source_boundary": {"snapshot_files": snapshot, "discovery": discovery_check, "manifest": manifest_check,
                            "upstream": reconcile_upstream(sources.files, snapshot)},
        "summary": {"files_discovered": len(file_entries), "directories_discovered": len(directories),
                    "files_classified": sum(row["classification_status"] == "CLASSIFIED" for row in file_entries),
                    "files_unresolved": sum(row["classification_status"] == "UNRESOLVED" for row in file_entries),
                    "files_eligible": sum(row["analysis_eligible"] for row in file_entries),
                    "files_excluded": counts["EXCLUDED"], "files_unresolved_disposition": counts["UNRESOLVED"],
                    "evidence_spans": sum(len(row["evidence_spans"]) for row in file_entries),
                    "content_hashes_present": sum(bool(row.get("sha256")) for row in file_entries),
                    "inventory_complete": discovery_check["status"] == manifest_check["status"] == "COMPLETE"},
    }

    _apply_processing(manifest, analyses)
    manifest["manifest_sha256"] = digest(json.dumps(entries, sort_keys=True, separators=(",", ":")).encode())
    return manifest


ANALYST_ROLES = ("A1", "A2")
PROCESSED_SPANS = {"PROCESSED", "PROCESSED_FROM_CACHE"}
PROCESSED_FILES = {"processed", "processed_from_response_cache"}


def processing_required(entry, role):
    if entry.get("disposition") == "EXCLUDED":
        return False
    roles = entry.get("processing_roles", entry.get("responsibilities", {}))
    if "processing_roles" not in entry and not roles and entry.get("disposition") == "UNRESOLVED":
        kind = entry.get("source_type")
        if kind in SOURCE_KINDS:
            roles = responsibilities(kind)
    return role in roles


def processing_records(output, role):
    """Index the role ledger, treating duplicate file rows as unverifiable."""
    report = output.get("metrics", {}).get("source_processing", {})
    files = report.get("files", []) if isinstance(report, dict) and report.get("agent", role) == role else []
    records = {}
    for row in files if isinstance(files, list) else []:
        if isinstance(row, dict) and isinstance(path := row.get("path"), str):
            records[path] = None if path in records else row
    return records


def processing_state(entry, role, record):
    """Verify a role's completion against the immutable file and its expected spans."""
    if entry.get("disposition") == "EXCLUDED":
        return "excluded"
    if not processing_required(entry, role):
        return "skipped_by_role"
    source_status = entry.get("source_evidence_status", "available")
    if source_status != "available":
        return source_status
    spans = entry.get("evidence_spans", [])
    if not spans:
        return "no_extractable_evidence_spans"
    if record is None:
        return "pending"
    outcomes = span_outcomes(entry, record)
    if (set(outcomes) == {span["id"] for span in spans}
            and all(status in PROCESSED_SPANS for status in outcomes.values())
            and record.get("status") in ("processed", "processed_from_response_cache")):
        return ("processed_from_response_cache" if all(status == "PROCESSED_FROM_CACHE"
                                                       for status in outcomes.values()) else "processed")
    if record.get("status") == "failed" and "FAILED" in outcomes.values() and not (
            PROCESSED_SPANS & set(outcomes.values())):
        return "failed"
    return "incomplete"


def span_outcomes(entry, record):
    """Verify projected ledger outcomes at the expected source coordinates."""
    if not record or record.get("sha256") != entry.get("sha256"):
        return {}
    expected = {span["id"]: span for span in entry.get("evidence_spans", [])}
    outcomes = {}
    rows = record.get("evidence_span_status", [])
    ranges = record.get("submitted_ranges", [])
    if not isinstance(rows, list) or not isinstance(ranges, list):
        return outcomes
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("evidence_id"), str) or not isinstance(row.get("status"), str):
            return {}
        key = row["evidence_id"]
        if key in outcomes or key not in expected:
            return {}
        outcomes[key] = row["status"]
    verified = set()
    for row in ranges:
        if not isinstance(row, dict) or not isinstance(key := row.get("evidence_id"), str):
            return {}
        if key in verified or outcomes.get(key) not in PROCESSED_SPANS:
            return {}
        verified.add(key)
        if any(row.get(coordinate) != expected[key][coordinate]
               for coordinate in SPAN_COORDINATES if coordinate in expected[key]):
            outcomes[key] = "MISSING"
    for key, status in outcomes.items():
        if status in PROCESSED_SPANS and key not in verified:
            outcomes[key] = "MISSING"
    return outcomes


def _apply_processing(manifest, analyses):
    reports = {role: processing_records(analyses.get(role, {}), role) for role in ANALYST_ROLES}
    linked = defaultdict(list)
    for edge in analyses.get("dependency_graph", {}).get("edges", []):
        linked[edge["source"]].append(edge["edge_id"])
    for entry in manifest.get("inventory", []):
        if entry.get("entry_type") != "file":
            continue
        path = entry["path"]
        entry["relationship_ids"] = linked[path]
        entry["evidence_processing"] = {}
        entry["semantic_analysis"] = {}
        for role, records in reports.items():
            record = records.get(path)
            state = processing_state(entry, role, record)
            entry["evidence_processing"][role] = state
            entry["semantic_analysis"][role] = (
                "CITED_UNVERIFIED" if record and record.get("sha256") == entry.get("sha256")
                and record.get("cited_evidence_spans") else
                "PROCESSED_WITHOUT_CITATION" if state in PROCESSED_FILES else
                "NOT_APPLICABLE" if state in {"excluded", "skipped_by_role"} else "PENDING")
            outcomes = span_outcomes(entry, record)
            for span in entry.get("evidence_spans", []):
                span.setdefault("processing", {})[role] = (
                    "SKIPPED_BY_ROLE" if state == "skipped_by_role" else
                    "PENDING" if state == "pending" else outcomes.get(span["id"], "MISSING"))
        states = {state for role, state in entry["evidence_processing"].items() if processing_required(entry, role)}
        if not states:
            entry["processing_status"] = "excluded" if entry.get("disposition") == "EXCLUDED" else "skipped_by_role"
        elif len(states) == 1:
            entry["processing_status"] = states.pop()
        else:
            entry["processing_status"] = "processed" if states <= PROCESSED_FILES else "incomplete"


def with_processing(manifest, analyses):
    """Apply verified per-role processing and recorded citation outcomes."""
    from copy import deepcopy

    updated = deepcopy(manifest)
    _apply_processing(updated, analyses)
    updated["manifest_sha256"] = digest(json.dumps(updated["inventory"], sort_keys=True,
                                                    separators=(",", ":")).encode())
    return updated


def dependency_graph(discovery, analyses=None):
    """Expose parser relationships without inventing targets for unresolved references."""
    nodes = [{"id": row["path"], "kind": row["kind"]} for row in discovery.get("inventory", [])]
    paths = {row["id"] for row in nodes}
    grouped = {}
    spans = {span["id"]: (row["path"], span["start"], span["end"])
             for row in discovery.get("repository_manifest", {}).get("inventory", [])
             for span in row.get("evidence_spans", [])}
    items = list(discovery.get("edges", []))
    reconciled = {role: [] for role in ANALYST_ROLES}
    static = defaultdict(list)
    for item in items:
        if item.get("resolved"):
            static[item["category"], item["resolved"]].append(item)
    for role in ("A1", "A2"):
        output = (analyses or {}).get(role, {})
        if output.get("metrics", {}).get("validation", {}).get("status") in {"PASSED", "PASSED_WITH_LIMITATIONS", "INCOMPLETE"}:
            items.extend(dict(row, origin=role) for row in output.get("dependencies", []))
    bindings = defaultdict(set)
    for item in items:
        category, target = item["category"], item["target"]
        resolved = item.get("resolved")
        if item.get("origin"):
            cited = [(path, start, end) for key in item.get("evidence", []) if key in spans
                     for path, start, end in [spans[key]]]
            candidates = [candidate for candidate in static[category, resolved]
                          if candidate["path"] == item["path"] and candidate["target"].casefold() == target.casefold()
                          and candidate["start"] == item.get("start")
                          and any(path == candidate["path"] and start <= candidate["start"] <= end
                                  for path, start, end in cited)] if resolved else []
            source_checked = item.get("origin_verification") in {
                "cited deterministic statement", "cited source statement and target identity",
                "cited target assignment and export identity"}
            if resolved and not (source_checked or candidates):
                item = dict(item, resolved="", resolution="unsupported binding",
                            resolution_basis="analyst target or site lacks a source-backed binding",
                            origin_verification="unsupported")
                resolved = ""
            reconciled[item["origin"]].append({key: value for key, value in item.items() if key != "origin"})
        matched = (resolved in paths and item.get("resolution", "export candidate" if not item.get("origin") else "")
                   == "export candidate"
                   and category not in {"dynamic call", "interface stream"})
        kind = ("internal" if matched else "dynamic" if category == "dynamic call" else
                "external" if category == "interface stream" else "unresolved")
        key = (item["path"], category, target, resolved, item.get("file"))
        if category == "file override":
            key += (item["start"],)
        edge = grouped.setdefault(key, {
            "source": item["path"], "target": resolved if matched else target,
            "target_is_export_member": matched, "category": category, "classification": kind,
            "confidence": "static candidate" if matched else "unverified binding",
            "evidence_id": item["id"], "line": item["start"], "evidence": [],
            "resolution": item.get("resolution") if matched or not resolved or
                          item.get("resolution") == "runtime binding unverified" else "unresolved"})
        site = {"path": item["path"], "line": item["start"], "end": item.get("end", item["start"])}
        if site not in edge.setdefault("sites", []):
            edge["sites"].append(site)
        edge["edge_id"] = digest(json.dumps(key).encode())
        edge["symbol"] = target
        if item.get("file"):
            edge["file"] = item["file"]
        if resolved and not matched:
            edge["candidate_target_path"] = resolved
        if item.get("resolution_basis"):
            edge["resolution_basis"] = item["resolution_basis"]
        if item.get("origin_verification"):
            edge["origin_verification"] = item["origin_verification"]
        origin = item.get("origin", "discovery")
        if origin not in edge.setdefault("origins", []):
            edge["origins"].append(origin)
        if matched:
            bindings[(item["path"], category, target.casefold(), item["start"])].add(resolved)
        if "discovery" not in edge["origins"]:
            edge["confidence"] = item.get("certainty", "inferred") + " agent finding, runtime unverified"
        if item.get("resolution") == "ambiguous":
            edge["classification"] = "ambiguous"
        for ident in item.get("evidence") or [item["id"]]:
            ref = {"id": ident, "origin": origin}
            if ident in spans:
                ref.update(path=spans[ident][0], line=spans[ident][1], end=spans[ident][2])
            elif ident == item["id"]:
                ref.update(path=item["path"], line=item["start"], end=item.get("end", item["start"]))
            if ref not in edge["evidence"]:
                edge["evidence"].append(ref)
    for edge in grouped.values():
        edge["conflict"] = any(len(bindings[edge["source"], edge["category"], edge["symbol"].casefold(),
                                           site["line"]]) > 1 for site in edge["sites"])
        if edge["conflict"]:
            edge.update(target_is_export_member=False, resolution="conflict", classification="ambiguous")
    edges = list(grouped.values())
    adjacency = defaultdict(list)
    for edge in edges:
        if edge["target_is_export_member"]:
            adjacency[edge["source"]].append(edge["target"])
    cycles, state = [], {}
    for root in list(adjacency):
        if state.get(root) == 2:
            continue
        path, position = [root], {root: 0}
        state[root] = 1
        stack = [(root, 0)]
        while stack:
            node, index = stack[-1]
            targets = adjacency.get(node, [])
            if index == len(targets):
                stack.pop()
                state[node] = 2
                position.pop(node, None)
                path.pop()
                continue
            target = targets[index]
            stack[-1] = (node, index + 1)
            if state.get(target) == 1:
                cycles.append(path[position[target]:] + [target])
            elif state.get(target) != 2:
                state[target] = 1
                position[target] = len(path)
                path.append(target)
                stack.append((target, 0))
    return {"schema": "dependency-graph/v1", "source_sha256": discovery["archive_sha256"],
            "nodes": nodes, "edges": edges, "cycles": cycles,
            "reconciled_dependencies": reconciled,
            "summary": {"nodes": len(nodes), "edges": len(edges),
                        "resolved_edges": sum(edge["target_is_export_member"] for edge in edges),
                        "unresolved_edges": sum(not edge["target_is_export_member"] for edge in edges),
                        "cycles": len(cycles)}}


def reachable(graph, source):
    """Iterative traversal of static export matches only."""
    neighbors = defaultdict(set)
    for edge in graph["edges"]:
        if edge["target_is_export_member"]:
            neighbors[edge["source"]].add(edge["target"])
    seen, pending = {source}, [source]
    while pending:
        for target in neighbors[pending.pop()] - seen:
            seen.add(target)
            pending.append(target)
    return sorted(seen - {source})


def source_changes(previous, current):
    """Invalidate callers through both old and new dependency paths."""
    def members(snapshot):
        return {r["path"]: r["sha256"] for r in snapshot["inventory"]}

    def relationships(snapshot):
        return {(r["source"], r["symbol"], r["category"], r["target"], r["classification"])
                for r in snapshot.get("dependency_graph", {}).get("edges", [])}

    before, after = members(previous), members(current)
    added, deleted = after.keys() - before.keys(), before.keys() - after.keys()
    modified = {p for p in after.keys() & before.keys() if before[p] != after[p]}
    counts = Counter(before.values())
    fresh = Counter(after.values())
    by_hash = {after[path]: path for path in added}
    renamed = {p: by_hash[before[p]] for p in sorted(deleted)
               if before[p] in by_hash and counts[before[p]] == fresh[before[p]] == 1}
    old, new = relationships(previous), relationships(current)
    affected = added | deleted | modified | {row[0] for row in old ^ new}
    callers = defaultdict(set)
    for path, _, _, target, kind in old | new:
        if kind == "internal":
            callers[target].add(path)
        elif affected and kind != "external":
            affected.add(path)
    todo = list(affected)
    while todo:
        for caller in callers[todo.pop()] - affected:
            affected.add(caller)
            todo.append(caller)
    return {"added": sorted(added), "deleted": sorted(deleted), "renamed": renamed,
            "modified": sorted(modified), "unchanged": sorted((before.keys() & after.keys()) - modified),
            "affected": sorted(affected), "changed_relationships": sorted(old ^ new),
            "reuse_candidates": sorted(after.keys() - affected)}


def component_signature(manifest, path):
    """Only allow exact context reuse for closed, statically resolved components."""
    members = {r["path"]: r for r in manifest.get("inventory", []) if r["entry_type"] == "file"}
    pending, visited = [path], {}
    while pending:
        name = pending.pop()
        if name in visited:
            continue
        row = members.get(name)
        if not row or row["classification_status"] != "CLASSIFIED":
            return None
        edges = row["dependencies"]
        if any(not edge["resolved_path"] for edge in edges):
            return None
        visited[name] = [row["sha256"], row["source_type"], row["responsibilities"], edges]
        pending.extend(edge["resolved_path"] for edge in edges)
    return digest(json.dumps(visited, sort_keys=True).encode())
