import json
import os
import tracemalloc
from pathlib import Path
from zipfile import ZipFile

import pytest

from app import cli, intake, stage, workflow
from app.repository_manifest import reachable
from app.staging_lifecycle import staging, cleanup
from app.store import LocalStore, digest


def test_file_backed_snapshot_limits(tmp_path, monkeypatch):
    source = tmp_path / "repository"
    source.mkdir()
    with (source / "data.dat").open("wb") as stream:
        for _ in range(32):
            stream.write(os.urandom(262144))
    tracemalloc.start()
    _, path, _ = intake.snapshot(source, workspace=tmp_path)
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    print("8 MiB snapshot peak bytes", peak)
    assert peak < 4 * 1024 * 1024
    assert digest(path) == digest(intake.snapshot(source)[1])
    monkeypatch.setattr(intake, "MAX_FILES", 1)
    (source / "extra").touch()
    with pytest.raises(ValueError, match="limit"):
        intake.snapshot(source)
    monkeypatch.setattr(intake, "MIN_FREE", 2**60)
    with pytest.raises(ValueError, match="disk"):
        intake.snapshot(source)


def test_expiry_and_protected_snapshots(tmp_path):
    canonical = tmp_path / "source.zip"
    canonical.write_bytes(b"historical")
    root = tmp_path / "source-work"
    with staging(tmp_path, 3600) as (active, bind):
        bind("run1")
        with staging(tmp_path, 3600) as (expired, bind2):
            bind2("run2")
        assert any(e["outcome"] == "would_remove" for e in cleanup(root, dry_run=True, retention=0))
        assert expired.exists()
        cleanup(root, retention=0)
        assert active.exists() and not expired.exists()
    cleanup(root, retention=0)
    assert not active.exists() and cleanup(root, retention=0) == []
    assert canonical.read_bytes() == b"historical"


def test_ssh_error_redaction(tmp_path, monkeypatch):
    key = tmp_path / "identity"
    key.write_text("secret")
    monkeypatch.setattr(stage.shutil, "which", lambda _: "ssh")
    def failed(*args, **kwargs):
        from unittest.mock import MagicMock
        from io import BytesIO
        process = MagicMock()
        process.__enter__.return_value = process
        kwargs["stderr"].write(b"Host key verification failed secret")
        process.stdout = BytesIO()
        process.wait.return_value = 255
        return process
    monkeypatch.setattr(stage.subprocess, "Popen", failed)
    with pytest.raises(ValueError, match="host key") as exc:
        stage.stage("vm", "reader", 443, "/export", tmp_path / "dest", key, key)
    assert "secret" not in str(exc.value)
    assert not (tmp_path / "dest").exists()


@pytest.mark.parametrize("with_heading", [False, True])
def test_publish_and_resume(tmp_path, monkeypatch, capsys, with_heading):
    store = LocalStore(tmp_path / "store")
    monkeypatch.setattr(cli, "get_store", lambda: store)
    source = tmp_path / "src"
    source.mkdir()
    files = {
        "START.CLLE": "PGM\nCALL PGM(MAIN)\nCALL PGM(MAIN)\nCALL PGM(&DYNAMIC)\nENDPGM",
        "MAIN.RPGLE": "**free\n/copy DEFS\ndcl-f ORDERS;\nif qty < 0; return; endif;\nif qty > 99; return; endif;\n",
        "DEFS.RPGLEINC": "dcl-s qty int(10);",
        "ORDERS.PF": "A          R ORDERREC\nA            QTY 5P 0",
        "BYQTY.LF": "A          R ORDERREC PFILE(ORDERS)\nA          K QTY",
        "QUERY.SQL": "SELECT QTY FROM ORDERS;\nSELECT * FROM ABSENT;",
        "interfaces/feed.txt": "ORD|123",
        "EXPORT.CLLE": "PGM\nCPYTOIMPF FROMFILE(ORDERS) TOSTMF(\'/tmp/out\')\nENDPGM",
    }
    if with_heading:
        files["README.md"] = "# Order quantity validation"
    for name, content in files.items():
        (source / name).parent.mkdir(exist_ok=True)
        (source / name).write_text(content)
    original = workflow.run_agent
    calls = []
    def run(role, *args, **kwargs):
        calls.append(role)
        if role == "A2" and calls.count(role) == 1:
            raise TimeoutError("synthetic interruption")
        return original(role, *args, **kwargs)
    monkeypatch.setattr(workflow, "run_agent", run)
    assert cli.main(["run", str(source)]) == 0
    first = json.loads(capsys.readouterr().out)
    assert first["status"] == "awaiting_dox_review"
    assert calls.count("A1") == 1 and calls.count("A2") == 2
    pid = first["project"]
    for action in ("approve", "approve", "publish"):
        assert cli.main([action, pid] + (["--accept-partial", "--revision", "1"] if action == "approve" else [])) == 0, capsys.readouterr().err
        state = json.loads(capsys.readouterr().out)
    assert state["status"] == "published"
    release = tmp_path / "release.zip"
    assert cli.main(["export", pid, str(release)]) == 0
    with ZipFile(release) as z:
        doc = json.loads(z.read("documentation.json"))
        graph = json.loads(z.read("dependency-graph.json"))
        manifest = json.loads(z.read("repository-manifest.json"))
        assert manifest["summary"]["files_discovered"] == len(files)
        assert {"MAIN.RPGLE", "ORDERS.PF", "DEFS.RPGLEINC"} <= set(reachable(graph, "START.CLLE"))
        assert graph["summary"]["resolved_edges"] == 5
        assert {e["target"] for e in graph["edges"] if not e["target_is_export_member"]} == {
            "&DYNAMIC", "ABSENT", "/tmp/out"}
        assert any(e["classification"] == "dynamic" for e in graph["edges"])
        assert any(e["classification"] == "external" for e in graph["edges"])
        assert any(e["target"] == "ABSENT" for e in graph["edges"])
        assert any(len(e["evidence"]) == 2 for e in graph["edges"])
        assert doc["quality"]["validated_links"] > 0 and doc["traceability"]
        overview = next(s for s in doc["sections"] if s["id"] == "overview")
        if with_heading:
            assert any("Order quantity validation" in claim["text"] for claim in overview["claims"])
        else:
            assert overview["status"] == "insufficient evidence"
        findings = [claim["text"] for section in doc["sections"] for claim in section["claims"]]
        for condition in ("qty < 0", "qty > 99"):
            assert any(condition in text and "return" in text for text in findings)
        assert z.read("doxygen-input/documentation.dox") and z.read("index.html")
        assert any(n.endswith(".svg") for n in z.namelist())
        assert json.loads(z.read("pre-a3-completeness.json")) == doc["quality"]["repository_completeness"]
        assert doc["quality"]["repository_completeness"]["status"] == "PARTIAL"
    trace = workflow.execution_trace(store, store.get(pid))
    assert trace["phases"]
    assert any(a.get("checkpoint_reused") and a["agent"] == "A1"
               for phase in trace["phases"] for a in phase["activities"])
    assert any(a["agent"] == "A2" and a["event"] == "failed"
               for phase in trace["phases"] for a in phase["activities"])
    for role in ("A1", "A2", "A3"):
        result = workflow.run_agent_independently(store, pid, role, "synthetic rerun", "test")
        assert result["status"] == "SUCCEEDED"
    assert {"A1", "A2"} <= result["input_refs"].keys()
    if not with_heading and os.environ.get("SAVE_SYNTHETIC_REPORT") == "1":
        folder = Path(".runtime/gap-validation")
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "release.zip").write_bytes(release.read_bytes())
        (folder / "trace.json").write_text(json.dumps(workflow.execution_trace(store, store.get(pid))))
        print(manifest["summary"], graph["summary"], calls)


def test_checkpoint_tampering_and_upstream_change(tmp_path):
    store = LocalStore(tmp_path)
    project = {"id": "p", "name": "synthetic"}
    run = {"id": "r", "revision": 1, "agent_runtime": "deterministic", "source": {"sha256": "123"}}
    args = (project, run, {"phase": "documentation"}, "A3", {}, None, "")
    key = workflow.phase_checkpoint_key(*args, prior=[{"claims": []}])
    assert key != workflow.phase_checkpoint_key(*args, prior=[{"claims": [{"text": "changed"}]}])
    store.put(key, json.dumps({"fingerprint": Path(key).stem, "result": {}, "checksum": "bad"}).encode())
    with pytest.raises(ValueError, match="checksum"):
        workflow.run_cached_agent(store, key, run, "A3", lambda: pytest.fail("corrupt"))


def test_invalid_claim_and_relationship():
    from app.agent_validation import validate_agent_output
    discovery = {"inventory": [{"path": "MAIN", "line_count": 2}],
                 "facts": [{"path": "MAIN", "start": 3, "id": "e"}]}
    result = {"claims": [{"section": "rules", "text": "Rule", "evidence": ["e"]}],
              "dependencies": [{"target": "X", "resolved": "absent", "category": "call",
                                "evidence": ["e"]}], "gaps": []}
    validation = validate_agent_output("A1", result, discovery)
    assert validation["status"] == "FAILED"
    assert any("relationship" in error for error in validation["errors"])
    assert any("line range" in error for error in validation["errors"])
