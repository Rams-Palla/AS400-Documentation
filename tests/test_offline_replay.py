"""Offline replay boundaries and historical artifact protection."""

import io
import json
from copy import deepcopy
from pathlib import Path
import socket
import sqlite3
from zipfile import ZipFile

import pytest

from app.discovery import discover
from app.repository_manifest import build_manifest, dependency_graph
from app.store import digest, encode
from scripts.offline_replay import ReplayError, check_cache_provenance, replay


def _archive():
    stream = io.BytesIO()
    with ZipFile(stream, "w") as zipped:
        zipped.writestr("LIB/QRPGLESRC/ENTRY.RPGLE", "**free\ndcl-s result int(10);\nresult = 1;\n")
    return stream.getvalue()


def _fixture(root):
    runtime = root / "history"
    runtime.mkdir()
    project_id, run_id, revision = "project123", "run456", 1
    raw = _archive()
    sha = digest(raw)
    source_key = f"{project_id}/sources/{sha}.zip"
    prefix = f"{project_id}/{run_id}/v{revision}"
    discovery_key = f"{prefix}/discovery/1/artifact.json"
    analysis_key = f"{prefix}/analysis/1/artifact.json"
    source = {"key": source_key, "sha256": sha}
    run = {"id": run_id, "revision": revision, "source": source,
           "artifacts": {"discovery": {"key": discovery_key}, "analysis": {"key": analysis_key}}}
    project = {"id": project_id, "source": source, "runs": [run]}
    with sqlite3.connect(runtime / "projects.db") as connection:
        connection.execute("CREATE TABLE project (id TEXT PRIMARY KEY, body TEXT NOT NULL)")
        connection.execute("INSERT INTO project VALUES (?, ?)", (project_id, encode(project)))

    def write(key, value):
        path = runtime / "blobs" / Path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(value if isinstance(value, bytes) else encode(value))
        return path

    write(source_key, raw)
    discovery = discover(raw)
    discovery["repository_manifest"] = build_manifest(discovery, raw)
    discovery["dependency_graph"] = dependency_graph(discovery)
    write(discovery_key, discovery)
    write(f"{prefix}/discovery/1/result.json", {"key": discovery_key})
    analyst = {"claims": [], "gaps": ["No saved finding"], "dependencies": [],
               "material_observations": [], "metrics": {"execution_events": [],
                   "validation": {"status": "FAILED", "errors": ["historical error"], "obligations": []}}}
    analysis = {"A1": deepcopy(analyst), "A2": deepcopy(analyst),
                "dependency_graph": discovery["dependency_graph"],
                "repository_manifest": discovery["repository_manifest"],
                "completeness_gate": {"status": "BLOCKED", "documentation_readiness": "BLOCKED",
                                      "outstanding_responsibilities": [],
                                      "outstanding_material_obligations": []}}
    write(analysis_key, analysis)
    write(f"{prefix}/analysis/1/result.json", {"key": analysis_key})
    write(f"{prefix}/analysis/1/repository-manifest.json", analysis["repository_manifest"])
    write(f"{prefix}/analysis/1/dependency-graph.json", analysis["dependency_graph"])
    for role in ("A1", "A2"):
        write(f"{prefix}/analysis/1/{role}-data.json", analysis[role])
        write(f"{prefix}/analysis/1/{role}.json", {"key": f"{prefix}/analysis/1/{role}-data.json"})
    return runtime, project_id, run_id, revision, analysis, write


def test_offline_replay_rejects_cache_identity_mismatch(tmp_path):
    runtime, project_id, _, _, analysis, write = _fixture(tmp_path)
    key = f"{project_id}/analysis-cache/A1/" + "0" * 64 + ".json"
    write(key, {"claims": []})
    analysis["A1"]["metrics"]["execution_events"] = [
        {"response_cache_ref": key, "output_sha256": "f" * 64}]
    with pytest.raises(ReplayError, match="checksum mismatch"):
        check_cache_provenance(runtime, project_id, analysis)
    analysis["A1"]["metrics"]["execution_events"][0]["output_sha256"] = digest(encode({"claims": []}))
    report = check_cache_provenance(runtime, project_id, analysis)
    assert report["A1"]["exact_identity_verified"] == report["A1"]["reused"] == 0
    assert report["A1"]["ineligible_for_current_cache"]


def test_offline_replay_rejects_cross_role_cache_reference(tmp_path):
    runtime, project_id, _, _, analysis, write = _fixture(tmp_path)
    key = f"{project_id}/analysis-cache/A1/" + "0" * 64 + ".json"
    write(key, {"claims": []})
    analysis["A2"]["metrics"]["execution_events"] = [
        {"response_cache_ref": key, "output_sha256": digest(encode({"claims": []}))}]
    with pytest.raises(ReplayError, match="wrong role or project"):
        check_cache_provenance(runtime, project_id, analysis)


def test_offline_replay_rejects_corrupt_source_artifact(tmp_path):
    runtime, project_id, run_id, revision, _, _ = _fixture(tmp_path)
    source = next((runtime / "blobs" / project_id / "sources").glob("*.zip"))
    source.write_bytes(b"corrupt")
    with pytest.raises(ReplayError, match="Source archive checksum mismatch"):
        replay(runtime, project_id, run_id, revision, tmp_path / "out")
    assert not (tmp_path / "out").exists()


def test_offline_replay_rejects_divergent_analyst_artifact(tmp_path):
    runtime, project_id, run_id, revision, _, _ = _fixture(tmp_path)
    path = runtime / "blobs" / project_id / run_id / "v1" / "analysis" / "1" / "A1-data.json"
    path.write_bytes(encode({"claims": ["tampered"]}))
    with pytest.raises(ReplayError, match="differs from its persisted analysis bundle"):
        replay(runtime, project_id, run_id, revision, tmp_path / "out")
    assert not (tmp_path / "out").exists()


def test_offline_replay_preserves_history_and_reports_partial_readiness(tmp_path):
    runtime, project_id, run_id, revision, _, _ = _fixture(tmp_path)
    before = {p.relative_to(runtime): digest(p) for p in runtime.rglob("*") if p.is_file()}
    result = replay(runtime, project_id, run_id, revision, tmp_path / "out")
    after = {p.relative_to(runtime): digest(p) for p in runtime.rglob("*") if p.is_file()}
    assert after == before
    assert result["before"]["pre_a3"]["status"] == "BLOCKED"
    readiness = result["after"]["pre_a3"]
    assert readiness["status"] == "PARTIAL"
    assert readiness["documentation_readiness"] == readiness["publication_readiness"] == "PARTIAL_ONLY"
    assert readiness["a3_authorization"]["workflow_allowed"] is True
    assert readiness["a3_authorization"]["independent_allowed"] is True
    assert result["inference_requests"] == 0 and result["promoted"] is False
    assert json.loads((tmp_path / "out" / "comparison.json").read_text()) == result


def test_offline_replay_keeps_a3_blocked_on_invalid_evidence(tmp_path):
    runtime, project_id, run_id, revision, analysis, write = _fixture(tmp_path)
    analysis["A1"]["claims"] = [{"id": "A1-001", "section": "programs", "text": "Unsupported finding",
                                "evidence": ["unavailable-evidence"]}]
    base = f"{project_id}/{run_id}/v{revision}/analysis/1/"
    write(base + "artifact.json", analysis)
    write(base + "A1-data.json", analysis["A1"])
    result = replay(runtime, project_id, run_id, revision, tmp_path / "blocked")
    readiness = result["after"]["pre_a3"]
    assert result["after"]["roles"]["A1"]["status"] == "FAILED"
    assert readiness["status"] == readiness["documentation_readiness"] == "BLOCKED"
    assert readiness["a3_authorization"]["workflow_allowed"] is False
    assert readiness["a3_authorization"]["independent_allowed"] is False


def test_offline_replay_partial_publication_requires_acceptance(tmp_path):
    runtime, project_id, run_id, revision, _, _ = _fixture(tmp_path)
    result = replay(runtime, project_id, run_id, revision, tmp_path / "partial")
    readiness = result["after"]["pre_a3"]
    assert readiness["publication_readiness"] == "PARTIAL_ONLY"
    assert readiness["publication_acceptance"]["requires_current_draft_sme_approval"] is True
    assert readiness["publication_acceptance"]["requires_explicit_partial_acceptance"] is True
    assert readiness["publication_acceptance"]["ready_without_a3_and_approval"] is False


def test_offline_replay_denies_network_transport(tmp_path, monkeypatch):
    runtime, project_id, run_id, revision, _, _ = _fixture(tmp_path)
    from scripts import offline_replay

    def forbidden_validation(*_args):
        socket.create_connection(("127.0.0.1", 1))

    monkeypatch.setattr(offline_replay, "validate_agent_output", forbidden_validation)
    with pytest.raises(ReplayError, match="forbids network transport"):
        replay(runtime, project_id, run_id, revision, tmp_path / "out")


def test_offline_replay_rejects_wrong_revision(tmp_path):
    runtime, project_id, run_id, revision, _, _ = _fixture(tmp_path)
    with pytest.raises(ReplayError, match="Run or revision identity"):
        replay(runtime, project_id, run_id, revision + 1, tmp_path / "out")
