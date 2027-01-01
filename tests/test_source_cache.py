import io
import json
import zlib
from zipfile import ZipFile

import pytest

from app.config import DATA
from app.discovery import discover
from app.repository_manifest import build_manifest
from app.source_cache import (cache_index_key, clear_memory_cache, ensure_source_cache,
                              load_discovery, load_source_evidence)
from app.source_evidence import SourceEvidence
from app.store import digest
from app.workflow import (execution_trace, phase_checkpoint_key, run_cached_agent,
                          write_phase_activity)


class MemoryStore:
    def __init__(self):
        self.data = {}
        self.read_keys = []

    def exists(self, key):
        return key in self.data

    def put(self, key, value):
        self.data.setdefault(key, bytes(value))

    def read(self, key):
        self.read_keys.append(key)
        return self.data[key]


def archive():
    output = io.BytesIO()
    with ZipFile(output, "w") as bundle:
        bundle.writestr("AREA/COMPUTE.RPGLE", "**free\ndcl-s total packed(7:2);\ntotal = 4.25;\n")
        bundle.writestr("AREA/LEDGER.PF", "     A          R LEDGERR\n     A            AMOUNT        7P 2\n")
    return output.getvalue()


def test_source_member_cache_avoids_reloading_source_archive_and_preserves_evidence():
    raw = archive()
    discovery = discover(raw)
    source = {"key": "project/source.zip", "sha256": digest(raw)}
    store = MemoryStore()
    store.put(source["key"], raw)
    expected = SourceEvidence(raw, discovery)

    created = ensure_source_cache(store, "project", source, discovery, raw)
    assert created["status"] == "created"
    assert len(discovery["inventory"]) >= created["members"]
    clear_memory_cache()
    store.read_keys.clear()

    loaded, metrics = load_source_evidence(store, "project", source, discovery)
    assert metrics == {"status": "persistent-hit", "members": len(expected.paths), "archive_reads": 0}
    assert source["key"] not in store.read_keys
    for path in expected.index():
        assert loaded.lines(path) == expected.lines(path)
        assert loaded.spans(path) == expected.spans(path)

    # A changed evidence policy receives a different cache identity.
    original_policy = SourceEvidence.current_policy_signature()
    other_policy = digest((original_policy + ":different").encode())
    old_key, _ = cache_index_key("project", source["sha256"], discovery, original_policy)
    new_key, _ = cache_index_key("project", source["sha256"], discovery, other_policy)
    assert old_key != new_key


def test_source_cache_preserves_zero_span_states_and_fixed_width_ebcdic_evidence(monkeypatch):
    monkeypatch.setenv("IBMI_PROTECTED_LITERALS", '["TESTSECRET"]')
    fixed_path = "fixtures/QA_16_cp037.dat"
    fixed_lines = ("REF TESTSECRET  ", "NEXT RECORD     ")
    fixed_bytes = "".join(fixed_lines).encode("cp037")
    members = {"empty.rpgle": b"", "blank.rpgle": b"  \n\t\n", "bad_ccsid9999.rpgle": b"return;",
               "control.rpgle": b"\x01return;", "source_members.csv": b"path\n", fixed_path: fixed_bytes}
    output = io.BytesIO()
    with ZipFile(output, "w") as bundle:
        for path, data in members.items():
            bundle.writestr(path, data)
    raw = output.getvalue()
    discovery = discover(raw)
    source = {"key": "project/source.zip", "sha256": digest(raw)}
    store = MemoryStore()
    store.put(source["key"], raw)
    created = ensure_source_cache(store, "project", source, discovery, raw)
    discovery["repository_manifest"] = build_manifest(discovery, raw)
    clear_memory_cache()
    store.read_keys.clear()
    loaded, metrics = load_source_evidence(store, "project", source, discovery)

    index = json.loads(store.data[created["index_key"]])
    assert set(index["entries"]) == set(members) - {"source_members.csv"}
    for path, status in {"empty.rpgle": "empty", "blank.rpgle": "blank",
                         "bad_ccsid9999.rpgle": "unsupported_ccsid",
                         "control.rpgle": "evidence_projection_rejected"}.items():
        assert loaded.source_status(path) == status
        assert loaded.spans(path) == ()
    control = json.loads(zlib.decompress(store.data[index["entries"]["control.rpgle"]["key"]]))
    assert control["line_count"] == 1 and control["lines"] == []
    assert loaded.lines("blank.rpgle") == ("  ", "\t")
    assert loaded.lines(fixed_path) == fixed_lines
    span, = loaded.spans(fixed_path)
    assert (span["start"], span["end"], span["sha256"]) == (1, 2, digest(fixed_bytes))
    assert "TESTSECRET" not in span["source"]
    assert "[protected literal redacted]" in span["source"]
    manifest_row = next(row for row in loaded.repository_manifest["inventory"] if row["path"] == fixed_path)
    assert manifest_row["evidence_spans"][0]["id"] == span["id"]
    assert metrics["archive_reads"] == 0 and source["key"] not in store.read_keys


def test_source_cache_rejects_a_member_index_with_a_mismatched_source_hash():
    raw = archive()
    discovery = discover(raw)
    source = {"key": "project/source.zip", "sha256": digest(raw)}
    store = MemoryStore()
    key = ensure_source_cache(store, "project", source, discovery, raw)["index_key"]
    index = json.loads(store.data[key])
    index["entries"]["AREA/COMPUTE.RPGLE"]["source_sha256"] = "stale"
    store.data[key] = json.dumps(index).encode()
    clear_memory_cache()

    with pytest.raises(ValueError, match="index does not match the discovery inventory"):
        load_source_evidence(store, "project", source, discovery)


def test_discovery_checkpoint_is_reused_for_the_same_source_and_code():
    raw = archive()
    source = {"key": "project/source.zip", "sha256": digest(raw)}
    store = MemoryStore()
    store.put(source["key"], raw)
    first, first_archive, first_metrics = load_discovery(store, "project", source)
    second, second_archive, second_metrics = load_discovery(store, "project", source)
    assert first == second
    assert first_archive == raw and second_archive is None
    assert first_metrics["archive_reads"] == 1
    assert second_metrics["archive_reads"] == 0
    assert source["key"] not in store.read_keys[1:]


def test_exact_agent_checkpoint_reuses_output_without_reporting_new_llm_calls():
    store = MemoryStore()
    run = {"id": "prior-run", "revision": 7}
    calls = []

    def produce():
        calls.append("model")
        return {"claims": [{"text": "source backed"}],
                "metrics": {"requests": 2, "input_tokens": 100, "output_tokens": 30,
                            "estimated_cost": None}}

    first = run_cached_agent(store, "project/phase-cache/agent-v1/fingerprint.json", run, "A1", produce)
    second = run_cached_agent(store, "project/phase-cache/agent-v1/fingerprint.json", run, "A1",
                              lambda: (_ for _ in ()).throw(AssertionError("checkpoint should be reused")))
    assert len(calls) == 1
    assert first["claims"] == second["claims"]
    assert second["metrics"]["requests"] == 0
    assert second["metrics"]["checkpoint_model_requests_avoided"] == 2
    assert second["metrics"]["checkpoint_origin_run_id"] == "prior-run"


def test_agent_checkpoint_identity_changes_with_feedback_and_source():
    project = {"id": "project", "name": "Review"}
    run = {"id": "run", "revision": 1, "source": {"sha256": "source-a"},
           "agent_runtime": "deterministic", "analysis_input": "facts-v1"}
    task = {"phase": "analysis"}
    discovery = {"archive_sha256": "source-a", "inventory": []}
    same = phase_checkpoint_key(project, run, task, "A2", discovery, None, "")
    assert same == phase_checkpoint_key(project, run, task, "A2", discovery, None, "")
    assert same != phase_checkpoint_key(project, run, task, "A2", discovery, None, "revised interpretation")
    changed_run = {**run, "source": {"sha256": "source-b"}}
    assert same != phase_checkpoint_key(project, changed_run, task, "A2", discovery, None, "")


def test_persistent_cache_keys_fit_legacy_windows_path_limit():
    source_sha = "a" * 64
    discovery = {"archive_sha256": source_sha,
                 "inventory": [{"path": "AREA/COMPUTE.RPGLE", "kind": "RPGLE",
                                "sha256": "b" * 64, "line_count": 3}]}
    index_key, _ = cache_index_key("c" * 32, source_sha, discovery,
                                   SourceEvidence.current_policy_signature())
    member_key = f'{index_key.rsplit("/", 1)[0]}/m/{digest(b"AREA/COMPUTE.RPGLE")[:32]}.z'
    blob_root = DATA / "blobs"

    assert len(str(blob_root / index_key)) < 260
    assert len(str(blob_root / member_key)) < 260


def test_execution_trace_exposes_artifact_handoff_and_tool_events_without_prompt_text():
    store = MemoryStore()
    project_id, run_id = "project", "run"
    task = {"project_id": project_id, "run_id": run_id, "phase": "analysis", "revision": 2, "attempt": 1}
    output_ref = "project/run/v2/analysis/1/A1-data.json"
    store.put(output_ref, __import__("app.store", fromlist=["encode"]).encode({
        "metrics": {"execution_events": [{"batch": "1", "status": "completed",
            "input": {"evidence_refs": [{"id": "e1", "path": "AREA/COMPUTE.RPGLE", "start": 1, "end": 3}]} }],
            "tool_call_details": [{"tool": "read_source", "path": "AREA/COMPUTE.RPGLE", "line": 2}]}}))
    write_phase_activity(store, task, "started", agent="A1", input_refs={"discovery": "discovery.json"})
    write_phase_activity(store, task, "completed", agent="A1", output_artifact_ref=output_ref,
                         output_envelope_ref="analysis-envelope.json")
    project = {"id": project_id, "runs": [{"id": run_id,
        "source": {"sha256": "a" * 64},
        "history": [{"action": "phase_started", "phase": "analysis", "revision": 2, "attempt": 1}]}]}

    trace = execution_trace(store, project)

    assert trace["phases"][0]["phase"] == "analysis"
    activities = trace["phases"][0]["activities"]
    completed = next(item for item in activities if item["event"] == "completed" and item["agent"] == "A1")
    assert completed["output_artifact_ref"] == output_ref
    assert completed["agent_execution_events"][0]["input"]["evidence_refs"][0]["path"] == "AREA/COMPUTE.RPGLE"
    assert completed["tool_invocations"][0]["tool"] == "read_source"
    assert "private reasoning" in trace["privacy"]
