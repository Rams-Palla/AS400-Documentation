from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
import shutil
from threading import Event
from zipfile import ZipFile
from types import SimpleNamespace

import pytest

from app import cli, workflow
from app.agent_validation import validate_agent_output, completeness_gate
from app.discovery import discover
from app.repository_manifest import build_manifest, dependency_graph, source_changes, component_signature
from app.store import LocalStore, AzureStore, download_scope, digest, source_data


def sample(files):
    stream = BytesIO()
    with ZipFile(stream, "w") as z:
        for path, body in files.items():
            z.writestr(path, body)
    raw = stream.getvalue()
    data = discover(raw)
    data["repository_manifest"] = build_manifest(data, raw)
    data["dependency_graph"] = dependency_graph(data)
    return data


def test_unverified_and_omitted():
    d = sample({"X.RPGLE": "**free\nif x; return; endif;"})
    claim = {"section": "overview", "text": "Sends payments", "evidence": ["E00001"], "id": "a"}
    out = {"claims": [claim], "gaps": []}
    report = validate_agent_output("A1", out, d)
    assert report["status"] == "INCOMPLETE"
    assert report["dimensions"]["claim_support"] == "UNVERIFIED"
    assert set(report["missing_sections"]) == {"programs", "rules"}
    lost = validate_agent_output("A3", {"claims": [], "gaps": ["unknown"]}, d, prior=[out])
    assert lost["uncited_upstream_claims"] == ["a"]


def test_responsibilities():
    d = sample({"NOEXT": "return;", "data.foo": "record", "notes.txt": "ops", "run.sh": "ls",
                "interfaces/input.txt": "abc", "copy.cpy": "DCL-S X CHAR(1);",
                "EMPTY": "", "blob.dat": b"\x00", "app.rpgle": "**free\ndcl-f items;"})
    rows = {r["path"]: r for r in d["repository_manifest"]["inventory"] if r["entry_type"] == "file"}
    assert all(r["responsibilities"] or r["exclusion_reason"] for r in rows.values())
    assert set(rows["app.rpgle"]["responsibilities"]) == {"A1", "A2"}
    assert rows["NOEXT"]["classification_status"] == "UNRESOLVED"


def test_gate_ready_missing_and_failure():
    d = sample({"MAIN.RPGLE": "**free\nreturn;"})
    row = d["repository_manifest"]["inventory"][0]
    analysis = {}
    for role in ("A1", "A2"):
        files = [{"path": row["path"], "sha256": row["sha256"], "status": "processed", "cited_evidence_spans": 1,
                  "submitted_ranges": [{"evidence_id": s["id"], "start": s["start"], "end": s["end"]}
                                       for s in row["evidence_spans"]],
                  "evidence_span_status": [{"evidence_id": s["id"], "status": "PROCESSED"}
                                           for s in row["evidence_spans"]]}]
        analysis[role] = {"metrics": {"validation": {"status": "PASSED_WITH_LIMITATIONS",
            "obligations": [{"path": row["path"], "required": duty, "status": "CITED_UNVERIFIED"}
                            for duty in row["responsibilities"].get(role, [])]},
            "source_processing": {"summary": {"complete": True}, "files": files}}}
    assert completeness_gate(d, analysis)["status"] == "COMPLETE"
    duties = analysis["A1"]["metrics"]["validation"]["obligations"]
    removed = duties.pop()
    assert completeness_gate(d, analysis)["documentation_readiness"] == "PARTIAL_ONLY"
    duties.append(removed)
    analysis["A1"]["metrics"]["source_processing"]["files"].clear()
    assert completeness_gate(d, analysis)["status"] == "INCOMPLETE"
    analysis["A2"]["metrics"]["validation"]["status"] = "FAILED"
    assert completeness_gate(d, analysis)["status"] == "BLOCKED"


def test_conflicts_and_impact():
    d = sample({"START.CLLE": "CALL PGM(MAIN)", "MAIN.RPGLE": "/copy SHARED",
                "SHARED.RPGLEINC": "dcl-s x char(1);", "OTHER.CLLE": "PGM"})
    edge = d["edges"][0]
    analyses = {"A2": {"metrics": {"validation": {"status": "PASSED_WITH_LIMITATIONS"}},
                       "dependencies": [{**edge, "resolved": "OTHER.CLLE", "evidence": [edge["id"]]}]}}
    graph = dependency_graph(d, analyses)
    assert any(r["conflict"] for r in graph["edges"])
    from copy import deepcopy
    changed = deepcopy(d)
    next(r for r in changed["inventory"] if r["path"].startswith("SHARED"))["sha256"] = "changed"
    assert source_changes(d, changed)["reuse_candidates"] == ["OTHER.CLLE"]
    assert component_signature(d["repository_manifest"], "MAIN.RPGLE")
    assert not source_changes(d, d)["affected"]


@pytest.mark.parametrize("second_key", [
    pytest.param("other", id="different-key-writer-finishes-during-copy"),
    pytest.param("snapshot", id="same-key-writers-publish-once"),
])
def test_local_put_during_snapshot_copy(monkeypatch, tmp_path, second_key):
    store = LocalStore(tmp_path / "store")
    source = tmp_path / "source"
    source.write_bytes(b"abcd" * (1024 * 1024))
    paused, resume = Event(), Event()

    def paused_copy(src, dst):
        with src.open("rb") as reader, dst.open("wb") as writer:
            writer.write(reader.read(64 * 1024))
            writer.flush()
            paused.set()
            assert resume.wait(15), "snapshot copy was never released"
            shutil.copyfileobj(reader, writer)

    monkeypatch.setattr(shutil, "copyfile", paused_copy)
    winner = b"second writer"
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(store.put, "snapshot", source)
        try:
            assert paused.wait(10)
            assert not store.exists("snapshot")
            pool.submit(store.put, second_key, winner).result(timeout=10)
            assert store.read(second_key) == winner
        finally:
            resume.set()
        first.result(timeout=10)

    assert store.read(second_key) == winner
    if second_key != "snapshot":
        assert digest(store.read("snapshot")) == digest(source)
    assert {p.name for p in (store.root / "blobs").iterdir()} == {"snapshot", second_key}


def test_local_put_cleans_up_failed_copy(monkeypatch, tmp_path):
    store = LocalStore(tmp_path / "store")

    def failed_copy(src, dst):
        dst.write_bytes(b"partial")
        raise OSError("copy interrupted")

    monkeypatch.setattr(shutil, "copyfile", failed_copy)
    with pytest.raises(OSError, match="copy interrupted"):
        store.put("snapshot", tmp_path / "source")
    assert list((store.root / "blobs").iterdir()) == []


def test_azure_chunk_download(monkeypatch, tmp_path):
    import app.store as storage
    monkeypatch.setattr(storage, "DATA", tmp_path)
    store = AzureStore.__new__(AzureStore)
    store.blobs = SimpleNamespace(download_blob=lambda *a, **k: SimpleNamespace(chunks=lambda: iter([b"a", b"b"])))
    with download_scope(store, "sample"):
        target = source_data(store, digest(b"ab") + ".zip")
        assert target.read_bytes() == b"ab"
        with pytest.raises(ValueError, match="checksum"):
            source_data(store, "bad.zip")
    assert not target.exists()


def test_promote_abandon_and_reapproval(monkeypatch, tmp_path, capsys):
    store = LocalStore(tmp_path / "store")
    monkeypatch.setattr(cli, "get_store", lambda: store)
    src = tmp_path / "input"
    src.mkdir()
    (src / "MAIN.RPGLE").write_text("**free\nreturn;")
    assert cli.main(["run", str(src)]) == 0
    pid = store.list()[0]["id"]
    def state():
        return workflow.current(store.get(pid))
    before = state()
    store.edit(pid, lambda p: workflow.current(p).setdefault("agent_reruns", []).append(
        {"id": "dead", "started": "2000-01-01T00:00:00+00:00", "status": "RUNNING", "agent": "A1"}))
    assert workflow.execution_trace(store, store.get(pid))["stale_independent_runs"] == ["dead"]
    assert cli.main(["abandon", pid, "dead", "--revision", "1", "--reason", "interrupted"]) == 0
    job = workflow.run_agent_independently(store, pid, "A1", "review", "tester")
    assert cli.main(["promote", pid, job["id"], "--revision", "1", "--reason", "use findings"]) == 0
    after = state()
    assert after["revision"] == 2 and after["status"] == "awaiting_dox_review"
    assert after["artifacts"]["documentation"]["key"] != before["artifacts"]["documentation"]["key"]
    assert after["artifacts"]["analysis"]["runtime"]["A1"]["promoted_from"] == job["artifact_ref"]
    assert cli.main(["approve", pid, "--revision", "2"]) == 0
    assert cli.main(["approve", pid, "--revision", "2"]) == 1
    assert cli.main(["publish", pid]) == 1


def test_reverse_order_citations_preserve_caller():
    d = sample({"A.CLLE": "CALL PGM(B)", "B.RPGLE": "**free\nreturn;"})
    edge = d["edges"][0]
    spans = [row["evidence_spans"][0]["id"] for row in d["repository_manifest"]["inventory"]]
    a = {"metrics": {"validation": {"status": "PASSED_WITH_LIMITATIONS"}},
         "dependencies": [{**edge, "path": "B.RPGLE", "evidence": spans[::-1]}]}
    result, = dependency_graph(d, {"A1": a})["edges"]
    assert (result["source"], result["target"]) == ("A.CLLE", "B.RPGLE")
    assert result["origins"] == ["discovery", "A1"]
    from app.agents import collect_dependencies
    refs = {s["id"]: dict(s, path=r["path"]) for r in d["repository_manifest"]["inventory"]
            for s in r["evidence_spans"]}
    finding = {"target": "B", "target_path": "B.RPGLE", "certainty": "observed",
               "category": edge["category"], "evidence": spans[::-1]}
    sources = SimpleNamespace(paths={row["path"]: row for row in d["inventory"]}, resolve=refs.get)
    corrected, = collect_dependencies([{"dependencies": [finding]}], sources, d)
    assert corrected["path"] == "A.CLLE" and corrected["evidence"][0] == spans[0]


def test_source_version_impacts():
    original = {"QUERY.SQL": "select qty from stock;", "STOCK.PF": "     A          R ITEM",
                "MAIN.CLLE": "CALL PGM(WORK)", "WORK.RPGLE": "**free\nreturn;",
                "contract.txt": "record v1"}
    first = sample(original)
    for name, dependent in (("STOCK.PF", "QUERY.SQL"), ("WORK.RPGLE", "MAIN.CLLE")):
        changed = sample({**original, name: original[name] + "\n "})
        assert dependent in source_changes(first, changed)["affected"]
    new = original.copy()
    del new["WORK.RPGLE"]
    new["copy.txt"] = new.pop("contract.txt")
    delta = source_changes(first, sample(new))
    assert "MAIN.CLLE" in delta["affected"]
    assert delta["renamed"] == {"contract.txt": "copy.txt"}
    assert "QUERY.SQL" in delta["reuse_candidates"]


def test_asset_spooling(tmp_path):
    from app.assembly import _PackageAssets
    assets = _PackageAssets(tmp_path)
    assets["page.html"] = b"x" * 20000
    assert len(list(tmp_path.iterdir())) == 1
    assert assets.pop("page.html") == b"x" * 20000
    assert not list(tmp_path.iterdir())
