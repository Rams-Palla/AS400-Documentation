"""Diagnostic replay of saved IBM i analysis; never registers a workflow result."""

import argparse
from contextlib import contextmanager
from copy import deepcopy
import json
from pathlib import Path, PurePosixPath
import shutil
import socket
import sqlite3
import sys
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.agent_validation import USABLE, completeness_gate, validate_agent_output
from app.repository_manifest import dependency_graph, with_processing
from app.reviewed_material import effective_discovery
from app.source_evidence import SourceEvidence
from app.store import digest, encode


class ReplayError(ValueError):
    pass


@contextmanager
def deny_transport():
    def denied(*_args, **_kwargs):
        raise ReplayError("Offline replay forbids network transport and inference")

    with patch.object(socket.socket, "connect", denied), patch.object(socket.socket, "connect_ex", denied), \
            patch.object(socket, "create_connection", denied):
        yield


def artifact_path(runtime, key, project_id):
    path = PurePosixPath(key)
    if (path.is_absolute() or ".." in path.parts or not path.parts or path.parts[0] != project_id
            or "\\" in key or not all(part and part != "." for part in path.parts)):
        raise ReplayError(f"Artifact reference is outside project: {key}")
    target = runtime / "blobs" / Path(*path.parts)
    if not target.is_file() or target.is_symlink():
        raise ReplayError(f"Required immutable artifact unavailable: {key}")
    return target


def read_artifact(runtime, key, project_id):
    raw = artifact_path(runtime, key, project_id).read_bytes()
    try:
        value = json.loads(raw)
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise ReplayError(f"Corrupt JSON artifact: {key}") from exc
    return value, raw


def historical_run(runtime, project_id, run_id, revision):
    database = (runtime / "projects.db").resolve()
    if not database.is_file():
        raise ReplayError("Historical projects.db is unavailable")
    with sqlite3.connect(database.as_uri() + "?mode=ro&immutable=1", uri=True) as connection:
        row = connection.execute("SELECT body FROM project WHERE id=?", (project_id,)).fetchone()
    if row is None:
        raise ReplayError("Project identity is absent from the historical database")
    project = json.loads(row[0])
    run = next((item for item in project.get("runs", []) if item.get("id") == run_id), None)
    if run is None or run.get("revision") != revision:
        raise ReplayError("Run or revision identity does not match the historical database")
    if run.get("source", {}).get("sha256") != project.get("source", {}).get("sha256"):
        raise ReplayError("Run and project source identities differ")
    return project, run


class IsolatedArtifacts:
    def __init__(self, root, project_id):
        self.root = root
        self.project_id = project_id

    def read(self, key):
        return artifact_path(self.root, key, self.project_id).read_bytes()


def copy_artifact(runtime, output, key, project_id, expected_sha=None):
    source = artifact_path(runtime, key, project_id)
    actual = digest(source)
    if expected_sha and actual != expected_sha:
        raise ReplayError(f"Artifact checksum mismatch: {key}")
    target = output / "blobs" / Path(*PurePosixPath(key).parts)
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, target)
    if digest(target) != actual:
        raise ReplayError(f"Isolated artifact checksum mismatch: {key}")
    return {"key": key, "sha256": actual, "bytes": source.stat().st_size}


def check_cache_provenance(runtime, project_id, analyses):
    """Check saved response bytes, never infer request identity from a cache filename."""
    report = {}
    for role in ("A1", "A2"):
        events = analyses[role].get("metrics", {}).get("execution_events", [])
        checked = 0
        unavailable = []
        for event in events:
            key = event.get("response_cache_ref")
            if not key:
                continue
            if not key.startswith(f"{project_id}/analysis-cache/{role}/"):
                raise ReplayError(f"Response cache reference has wrong role or project: {key}")
            raw = artifact_path(runtime, key, project_id).read_bytes()
            try:
                value = json.loads(raw)
            except (UnicodeError, json.JSONDecodeError) as exc:
                raise ReplayError(f"Corrupt cached response: {key}") from exc
            if event.get("output_sha256") and digest(encode(value)) != event["output_sha256"]:
                raise ReplayError(f"Cached response checksum mismatch: {key}")
            checked += 1
            unavailable.append({"key": key, "reason": "exact prompt/request identity is not persisted"})
        report[role] = {"content_checked": checked, "exact_identity_verified": 0,
                        "reused": 0, "ineligible_for_current_cache": unavailable}
    return report


def summary(analyses, gate, graph, *, allow_partial=False):
    roles = {}
    for role in ("A1", "A2"):
        output = analyses[role]
        validation = output.get("metrics", {}).get("validation", {})
        claims = output.get("claims", [])
        locations = [loc for claim in claims for loc in (claim.get("detail") or {}).get("evidence_locations", [])]
        roles[role] = {
            "status": validation.get("status"), "errors": validation.get("errors", []),
            "dimensions": validation.get("dimensions", {}),
            "responsibilities": validation.get("obligations", []),
            "direct_support": {"direct_locations": sum(loc.get("role") == "direct" for loc in locations),
                               "declaration_locations": sum(loc.get("role") == "declaration" for loc in locations),
                               "claims_with_direct_locations": sum(any(loc.get("role") == "direct" for loc in
                                   (claim.get("detail") or {}).get("evidence_locations", [])) for claim in claims)},
            "reviewed_obligations": validation.get("material_obligations", {}),
            "processing_coverage": output.get("metrics", {}).get("source_processing", {}).get("summary"),
        }
    edges = graph.get("edges", [])
    gate_status = gate.get("status")
    analyst_statuses = {role: analyses[role].get("metrics", {}).get("validation", {}).get("status")
                        for role in ("A1", "A2")}
    analysts_usable = all(status in USABLE for status in analyst_statuses.values())
    publication_readiness = gate.get("publication_readiness")
    return {"roles": roles, "dependencies": {"edges": len(edges),
            "resolved": sum(bool(edge.get("target_is_export_member")) for edge in edges),
            "unresolved": sum(not edge.get("target_is_export_member") for edge in edges),
            "conflicts": sum(bool(edge.get("conflict")) for edge in edges),
            "edge_ids": sorted(edge["edge_id"] for edge in edges)},
            "pre_a3": {"status": gate_status, "documentation_readiness": gate.get("documentation_readiness"),
                       "publication_readiness": publication_readiness,
                       "a3_authorization": {
                           "workflow_allowed": bool(gate_status and gate_status != "BLOCKED" and
                                                    (gate_status != "INCOMPLETE" or allow_partial)),
                           "independent_allowed": bool(gate_status and gate_status != "BLOCKED" and analysts_usable),
                           "analyst_validation": analyst_statuses},
                       "publication_acceptance": {
                           "requires_current_draft_sme_approval": True,
                           "requires_explicit_partial_acceptance": publication_readiness == "PARTIAL_ONLY",
                           "ready_without_a3_and_approval": False},
                       "blockers": gate.get("blockers", []),
                       "outstanding_responsibilities": gate.get("outstanding_responsibilities", []),
                       "outstanding_material_obligations": gate.get("outstanding_material_obligations", [])}}


def replay(runtime, project_id, run_id, revision, output):
    runtime, output = Path(runtime).resolve(), Path(output).resolve()
    if output == runtime or runtime in output.parents or output in runtime.parents or output.exists():
        raise ReplayError("Output must be a new directory separate from the historical runtime")
    with deny_transport():
        _, run = historical_run(runtime, project_id, run_id, revision)
        prefix = f"{project_id}/{run_id}/v{revision}/"
        source = run["source"]
        if source["key"] != f"{project_id}/sources/{source['sha256']}.zip":
            raise ReplayError("Source key does not match its content identity")
        archive = artifact_path(runtime, source["key"], project_id)
        if digest(archive) != source["sha256"]:
            raise ReplayError("Source archive checksum mismatch")
        keys = [source["key"]]
        for phase in ("discovery", "analysis"):
            ref = run.get("artifacts", {}).get(phase, {}).get("key")
            if not isinstance(ref, str) or not ref.startswith(prefix + phase + "/") or not ref.endswith("/artifact.json"):
                raise ReplayError(f"Historical {phase} artifact identity is unavailable")
            keys.append(ref)
            base = ref.removesuffix("artifact.json")
            receipt_key = base + "result.json"
            receipt, _ = read_artifact(runtime, receipt_key, project_id)
            if receipt.get("key") != ref:
                raise ReplayError(f"Historical {phase} receipt points to a different artifact")
            keys.append(receipt_key)
            if phase == "analysis":
                keys.extend(base + name for name in ("A1-data.json", "A2-data.json"))
                keys.extend(base + name for name in ("repository-manifest.json", "dependency-graph.json"))
                for role in ("A1", "A2"):
                    role_receipt = base + role + ".json"
                    role_ref, _ = read_artifact(runtime, role_receipt, project_id)
                    if role_ref.get("key") != base + role + "-data.json":
                        raise ReplayError(f"Historical {role} receipt points to a different output")
                    keys.append(role_receipt)
        review = run.get("reviewed_material")
        if review:
            keys.append(review["key"])
        discovery, _ = read_artifact(runtime, run["artifacts"]["discovery"]["key"], project_id)
        if discovery.get("archive_sha256") != source["sha256"] or \
                discovery.get("repository_manifest", {}).get("source_sha256") != source["sha256"]:
            raise ReplayError("Discovery or manifest source identity mismatch")
        analysis, _ = read_artifact(runtime, run["artifacts"]["analysis"]["key"], project_id)
        if not all(role in analysis for role in ("A1", "A2")):
            raise ReplayError("Persisted analysis is missing an analyst output")
        base = run["artifacts"]["analysis"]["key"].removesuffix("artifact.json")
        saved = {role: read_artifact(runtime, base + role + "-data.json", project_id)[0]
                 for role in ("A1", "A2")}
        if any(saved[role] != analysis[role] for role in saved):
            raise ReplayError("Analyst artifact differs from its persisted analysis bundle")
        for name, field in (("repository-manifest.json", "repository_manifest"),
                            ("dependency-graph.json", "dependency_graph")):
            persisted, _ = read_artifact(runtime, base + name, project_id)
            if persisted != analysis.get(field):
                raise ReplayError(f"Persisted {name} differs from its analysis bundle")
        cache = check_cache_provenance(runtime, project_id, saved)
        output.mkdir(parents=True)
        copied = [copy_artifact(runtime, output, key, project_id,
                               source["sha256"] if key == source["key"] else
                               review["content_sha256"] if review and key == review["key"] else None)
                  for key in keys]
        isolated = IsolatedArtifacts(output, project_id)
        effective = effective_discovery(isolated, project_id, run, discovery)
        evidence = SourceEvidence(output / "blobs" / Path(*PurePosixPath(source["key"]).parts), effective)
        unavailable = []
        for row in effective.get("repository_manifest", {}).get("inventory", []):
            if row.get("evidence_spans") and row["path"] in evidence.paths:
                old = [(span["id"], span["start"], span["end"]) for span in row["evidence_spans"]]
                new = [(span["id"], span["start"], span["end"]) for span in evidence.spans(row["path"])]
                if old != new:
                    unavailable.append({"path": row["path"], "reason": "historical evidence projection differs"})
        before = summary(saved, analysis["completeness_gate"], analysis["dependency_graph"],
                         allow_partial=run.get("allow_partial", False))
        after_outputs = deepcopy(saved)
        if not unavailable:
            for role in ("A1", "A2"):
                after_outputs[role]["metrics"]["validation"] = validate_agent_output(
                    role, after_outputs[role], effective, evidence)
            graph = dependency_graph(effective, after_outputs)
            manifest = with_processing(effective["repository_manifest"], after_outputs)
            gate = completeness_gate(effective, {**after_outputs, "dependency_graph": graph}, manifest)
            after = summary(after_outputs, gate, graph, allow_partial=run.get("allow_partial", False))
        else:
            after = None
        changes = None if after is None else {
            "errors": {role: {"before": len(before["roles"][role]["errors"]),
                              "after": len(after["roles"][role]["errors"])} for role in ("A1", "A2")},
            "responsibilities": {role: {"before_unresolved": sum(row["status"] == "UNRESOLVED" for row in
                before["roles"][role]["responsibilities"]),
                "after_unresolved": sum(row["status"] == "UNRESOLVED" for row in
                    after["roles"][role]["responsibilities"])} for role in ("A1", "A2")},
            "pre_a3": {"before": before["pre_a3"]["status"], "after": after["pre_a3"]["status"]}}
        result = {"schema": "offline-analysis-replay/v1", "mode": "historical-diagnostic-only",
                  "project_id": project_id, "run_id": run_id, "revision": revision,
                  "source_sha256": source["sha256"], "copied_artifacts": copied,
                  "cache_provenance": cache, "unavailable_inputs": unavailable,
                  "unrecoverable_findings": {"reason": "Replay validates saved findings; missing findings require a separate approved inference phase.",
                      "outstanding_responsibilities": (after or before)["pre_a3"]["outstanding_responsibilities"],
                      "outstanding_reviewed_obligations": (after or before)["pre_a3"]["outstanding_material_obligations"]},
                  "before": before, "after": after, "changes": changes, "inference_requests": 0,
                  "promoted": False, "approval_status": "unchanged"}
        (output / "comparison.json").write_bytes(encode(result))
        return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime", type=Path, required=True)
    parser.add_argument("--project-id", required=True)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--revision", type=int, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        result = replay(args.runtime, args.project_id, args.run_id, args.revision, args.output)
    except (ReplayError, KeyError, ValueError) as exc:
        parser.exit(2, f"offline replay: {exc}\n")
    print(json.dumps({"comparison": str(args.output / "comparison.json"),
                      "pre_a3": (result["after"] or result["before"])["pre_a3"]["status"],
                      "unavailable_inputs": len(result["unavailable_inputs"])}, indent=2))


if __name__ == "__main__":
    main()
