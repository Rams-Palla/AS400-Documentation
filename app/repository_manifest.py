"""Deterministic, persisted inventory and dependency view for a source snapshot."""
import json
from collections import Counter, defaultdict
from pathlib import Path
from io import BytesIO
from zipfile import ZipFile

from .discovery import DDS, PROGRAMS
from .source_evidence import SOURCE_KINDS, SourceEvidence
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
    return None, ["A1", "A2"]


def build_manifest(discovery, archive, analyses=None):
    """Build all-file accounting, stable evidence-span IDs and source-backed edges."""
    analyses = analyses or {}
    sources = SourceEvidence(archive, discovery)
    files = {row["path"]: row for row in discovery.get("inventory", [])}
    outgoing = defaultdict(list)
    for edge in discovery.get("edges", []):
        outgoing[edge["path"]].append({
            "category": edge["category"], "target": edge.get("target"),
            "resolved_path": edge.get("resolved") or None, "resolution": edge.get("resolution"),
            "evidence_id": edge["id"], "line": edge["start"],
            "certainty": "static candidate" if edge.get("resolution") == "export candidate" else "unresolved",
        })

    processing_by_agent = {}
    for role, output in analyses.items():
        processing = output.get("metrics", {}).get("source_processing", {})
        processing_by_agent[role] = {row["path"]: row for row in processing.get("files", [])}

    entries = []
    for path, row in sorted(files.items()):
        kind = row.get("kind", "Other")
        owner, cross_access, *exclusion = ownership(kind)
        is_classified = kind != "Other"
        evidence_eligible = kind in SOURCE_KINDS and row.get("line_count", 0) > 0
        spans = list(sources.spans(path)) if path in sources.paths and evidence_eligible else []
        per_agent = {}
        for role, records in processing_by_agent.items():
            if path in records:
                per_agent[role] = records[path]["status"]
        entries.append({
            "entry_type": "file", "path": path, "name": path.rsplit("/", 1)[-1],
            "extension": path.rsplit(".", 1)[-1].lower() if "." in path.rsplit("/", 1)[-1] else "",
            "bytes": row.get("bytes", 0), "sha256": row.get("sha256"), "source_type": kind,
            "classification_status": "CLASSIFIED" if is_classified else "UNRESOLVED",
            "analysis_eligible": evidence_eligible,
            "disposition": ("ELIGIBLE" if evidence_eligible else "EXCLUDED" if exclusion else
                            "UNRESOLVED" if not is_classified else "UNRESOLVED"),
            "primary_agent": owner, "cross_agent_access": cross_access,
            "ownership_status": "RESOLVED" if owner else "UNRESOLVED",
            "exclusion_reason": exclusion[0] if exclusion else (None if evidence_eligible else row.get("encoding") or "No source lines"),
            "line_count": row.get("line_count", 0),
            "evidence_spans": [{"id": span["id"], "start": span["start"], "end": span["end"],
                                "sha256": span["sha256"],
                                "processing": {role: next((item["status"] for item in
                                    records.get(path, {}).get("evidence_span_status", [])
                                    if item["evidence_id"] == span["id"]), "PENDING")
                                    for role, records in processing_by_agent.items()}}
                               for span in spans],
            "evidence_processing": per_agent,
            "semantic_analysis": {role: ("CITED_UNVERIFIED" if records.get(path, {}).get("cited_evidence_spans") else
                                          "PROCESSED_WITHOUT_CITATION" if path in records else "PENDING")
                                  for role, records in processing_by_agent.items()},
            "dependencies": outgoing.get(path, []),
            "processing_errors": ([row.get("encoding")] if row.get("bytes", 0) and not row.get("line_count")
                                  and row.get("encoding") in {"Decode failed", "Binary or unspecified encoding",
                                                               "Invalid fixed record length"} else []),
        })

    directories = [{"entry_type": "directory", "path": path, "classification_status": "CLASSIFIED",
                    "disposition": "CONTAINER", "analysis_eligible": False}
                   for path in _directories(archive, files)]
    entries = sorted([*directories, *entries], key=lambda row: (row["path"].casefold(), row["entry_type"]))
    file_entries = [row for row in entries if row["entry_type"] == "file"]
    counts = Counter(row["disposition"] for row in file_entries)
    return {
        "schema": "repository-manifest/v1", "source_sha256": discovery["archive_sha256"],
        "inventory": entries,
        "summary": {"files_discovered": len(file_entries), "directories_discovered": len(directories),
                    "files_classified": sum(row["classification_status"] == "CLASSIFIED" for row in file_entries),
                    "files_unresolved": sum(row["classification_status"] == "UNRESOLVED" for row in file_entries),
                    "files_eligible": sum(row["analysis_eligible"] for row in file_entries),
                    "files_excluded": counts["EXCLUDED"], "files_unresolved_disposition": counts["UNRESOLVED"],
                    "evidence_spans": sum(len(row["evidence_spans"]) for row in file_entries),
                    "content_hashes_present": sum(bool(row.get("sha256")) for row in file_entries),
                    "inventory_complete": len(file_entries) == len(discovery.get("inventory", []))},
        "manifest_sha256": digest(json.dumps(entries, sort_keys=True, separators=(",", ":")).encode()),
    }


def with_processing(manifest, analyses):
    """Apply completed per-agent span and citation outcomes to an existing manifest."""
    from copy import deepcopy

    updated = deepcopy(manifest)
    reports = {role: {row["path"]: row for row in output.get("metrics", {}).get(
        "source_processing", {}).get("files", [])} for role, output in analyses.items()}
    for entry in updated.get("inventory", []):
        if entry.get("entry_type") != "file":
            continue
        path = entry["path"]
        entry["evidence_processing"] = {role: records[path]["status"] for role, records in reports.items()
                                         if path in records}
        entry["semantic_analysis"] = {
            role: ("CITED_UNVERIFIED" if records.get(path, {}).get("cited_evidence_spans") else
                   "PROCESSED_WITHOUT_CITATION" if path in records else "PENDING")
            for role, records in reports.items()}
        outcomes = {role: {row["evidence_id"]: row["status"] for row in records.get(path, {}).get(
            "evidence_span_status", [])} for role, records in reports.items()}
        for span in entry.get("evidence_spans", []):
            span["processing"] = {}
            for role, records in reports.items():
                status = outcomes[role].get(span["id"], "NOT_MEASURED" if not records else "MISSING")
                span["processing"][role] = status
    updated["manifest_sha256"] = digest(json.dumps(updated["inventory"], sort_keys=True,
                                                    separators=(",", ":")).encode())
    return updated


def dependency_graph(discovery):
    """Expose parser relationships without inventing targets for unresolved references."""
    nodes = [{"id": row["path"], "kind": row["kind"]} for row in discovery.get("inventory", [])]
    paths = {row["id"] for row in nodes}
    grouped = {}
    for item in discovery.get("edges", []):
        category, target = item["category"], item["target"]
        resolved = item.get("resolved")
        matched = resolved in paths and category not in {"dynamic call", "interface stream"}
        kind = ("internal" if matched else "dynamic" if category == "dynamic call" else
                "external" if category == "interface stream" else "unresolved")
        key = (item["path"], category, target, resolved)
        edge = grouped.setdefault(key, {
            "source": item["path"], "target": resolved if matched else target,
            "target_is_export_member": matched, "category": category, "classification": kind,
            "confidence": "static candidate" if matched else "unverified binding",
            "evidence_id": item["id"], "line": item["start"], "evidence": [],
            "resolution": item.get("resolution") if matched or not resolved else "unresolved"})
        ref = {"id": item["id"], "line": item["start"]}
        if ref not in edge["evidence"]:
            edge["evidence"].append(ref)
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
