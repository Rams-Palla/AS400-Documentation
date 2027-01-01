import json
import os
import tracemalloc
import time
from pathlib import Path
from zipfile import ZipFile

import pytest

from app import cli, intake, stage, staging_lifecycle, workflow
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


def test_snapshot_archive_budget_failure_preserves_actionable_error_and_cleans_partial(tmp_path, monkeypatch):
    source = tmp_path / "repository"
    source.mkdir()
    (source / "data.dat").write_bytes(os.urandom(4096))
    monkeypatch.setattr(intake, "MAX_ARCHIVE", 80)
    with pytest.raises(ValueError, match="SOURCE_MAX_ARCHIVE_BYTES"):
        intake.snapshot(source, workspace=tmp_path)
    assert not (tmp_path / "snapshot.zip").exists()


def test_snapshot_archive_budget_error_survives_zip_finalization_failure(tmp_path, monkeypatch):
    source = tmp_path / "repository"
    source.mkdir()
    (source / "data.dat").write_bytes(os.urandom(4096))
    real_close = intake.ZipFile.close

    def fail_close(archive):
        real_close(archive)
        raise OSError("secondary ZIP finalization failure")

    monkeypatch.setattr(intake, "MAX_ARCHIVE", 80)
    monkeypatch.setattr(intake.ZipFile, "close", fail_close)
    with pytest.raises(ValueError, match="SOURCE_MAX_ARCHIVE_BYTES"):
        intake.snapshot(source, workspace=tmp_path)
    assert not (tmp_path / "snapshot.zip").exists()


def test_snapshot_writer_initialization_failure_preserves_existing_snapshot(tmp_path, monkeypatch):
    source = tmp_path / "repository"
    source.mkdir()
    existing = tmp_path / "snapshot.zip"
    existing.write_bytes(b"existing")

    def fail_init(*_args, **_kwargs):
        raise OSError("writer initialization failed")

    monkeypatch.setattr(intake, "_BoundedSnapshotWriter", fail_init)
    with pytest.raises(OSError, match="writer initialization failed"):
        intake.snapshot(source, workspace=tmp_path)
    assert existing.read_bytes() == b"existing"


def test_snapshot_source_error_survives_member_and_writer_finalization_failures(tmp_path, monkeypatch):
    source = tmp_path / "repository"
    source.mkdir()
    (source / "data.dat").write_bytes(b"content")
    real_close = intake.ZipFile.close

    def fail_close(archive):
        real_close(archive)
        raise OSError("secondary finalization failure")

    def fail_source(_root):
        raise ValueError("original source-processing failure")
        yield

    monkeypatch.setattr(intake.ZipFile, "close", fail_close)
    monkeypatch.setattr(intake, "staged_files", fail_source)
    with pytest.raises(ValueError, match="original source-processing failure"):
        intake.snapshot(source, workspace=tmp_path)
    assert not (tmp_path / "snapshot.zip").exists()


@pytest.mark.parametrize("write_result", [0, OSError("injected disk write failure")], ids=["short-write", "disk-error"])
def test_snapshot_io_failure_write_rejects_subsequent_writes(tmp_path, monkeypatch, write_result):
    writer = intake._BoundedSnapshotWriter(tmp_path / "snapshot.zip", tmp_path)
    real_stream = writer.stream

    class FailingStream:
        def tell(self):
            return real_stream.tell()

        def write(self, data):
            if isinstance(write_result, BaseException):
                raise write_result
            return write_result

    writer.stream = FailingStream()
    monkeypatch.setattr(intake.shutil, "disk_usage", lambda _: type("Usage", (), {"free": 2**62})())
    expected = write_result if isinstance(write_result, BaseException) else None
    with pytest.raises(OSError, match="Short write" if expected is None else "injected disk write failure"):
        writer.write(b"payload")
    with pytest.raises(ValueError, match="unusable after an earlier write failure"):
        writer.write(b"later")
    real_stream.close()


def test_snapshot_io_failure_flush_rejects_subsequent_writes(tmp_path):
    writer = intake._BoundedSnapshotWriter(tmp_path / "snapshot.zip", tmp_path)
    real_stream = writer.stream
    flush_error = OSError("injected flush failure")

    class FailingFlushStream:
        def flush(self):
            raise flush_error

        def tell(self):
            return real_stream.tell()

    writer.stream = FailingFlushStream()
    with pytest.raises(OSError, match="injected flush failure"):
        writer.flush()
    with pytest.raises(ValueError, match="unusable after an earlier write failure"):
        writer.write(b"later")
    real_stream.close()


def test_snapshot_io_failure_close_preserves_write_error_and_removes_partial(tmp_path, monkeypatch):
    source = tmp_path / "repository"
    source.mkdir()
    (source / "data.dat").write_bytes(b"content")
    real_writer = intake._BoundedSnapshotWriter
    write_error = OSError("original disk write failure")
    close_error = OSError("secondary close failure")

    class FailingStream:
        def __init__(self, stream):
            self.stream = stream

        def __getattr__(self, name):
            return getattr(self.stream, name)

        def write(self, _data):
            raise write_error

        def close(self):
            self.stream.close()
            raise close_error

    class FailingWriter(real_writer):
        def __init__(self, path, workspace):
            super().__init__(path, workspace)
            self.stream = FailingStream(self.stream)

    monkeypatch.setattr(intake, "_BoundedSnapshotWriter", FailingWriter)
    with pytest.raises(OSError, match="original disk write failure"):
        intake.snapshot(source, workspace=tmp_path)
    assert not (tmp_path / "snapshot.zip").exists()


def test_snapshot_io_failure_close_after_zip_finalization_removes_partial_and_releases_handle(tmp_path, monkeypatch):
    source = tmp_path / "repository"
    source.mkdir()
    (source / "data.dat").write_bytes(b"content")
    real_zip_close = intake.ZipFile.close
    real_writer_close = intake._BoundedSnapshotWriter.close
    close_error = OSError("injected close failure after ZIP finalization")
    writer_handles = []

    def fail_after_zip_close(archive):
        real_zip_close(archive)
        raise close_error

    def track_writer_close(writer):
        try:
            return real_writer_close(writer)
        finally:
            writer_handles.append(writer.stream)

    monkeypatch.setattr(intake.ZipFile, "close", fail_after_zip_close)
    monkeypatch.setattr(intake._BoundedSnapshotWriter, "close", track_writer_close)
    with pytest.raises(OSError, match="injected close failure after ZIP finalization"):
        intake.snapshot(source, workspace=tmp_path)

    assert not (tmp_path / "snapshot.zip").exists()
    assert writer_handles and all(handle.closed for handle in writer_handles)


def test_snapshot_io_failure_flush_during_creation_removes_partial_and_releases_handle(tmp_path, monkeypatch):
    source = tmp_path / "repository"
    source.mkdir()
    (source / "data.dat").write_bytes(b"content")
    real_writer = intake._BoundedSnapshotWriter
    real_writer_close = real_writer.close
    flush_error = OSError("injected snapshot flush failure")
    writer_handles = []

    class FailingFlushStream:
        def __init__(self, stream):
            self.stream = stream

        def __getattr__(self, name):
            return getattr(self.stream, name)

        def flush(self):
            raise flush_error

    class FailingFlushWriter(real_writer):
        def __init__(self, path, workspace):
            super().__init__(path, workspace)
            self.stream = FailingFlushStream(self.stream)

        def close(self):
            try:
                return real_writer_close(self)
            finally:
                writer_handles.append(self.stream.stream)

    monkeypatch.setattr(intake, "_BoundedSnapshotWriter", FailingFlushWriter)
    with pytest.raises(OSError, match="injected snapshot flush failure"):
        intake.snapshot(source, workspace=tmp_path)

    assert not (tmp_path / "snapshot.zip").exists()
    assert writer_handles and all(handle.closed for handle in writer_handles)


def test_snapshot_boundary_archive_exact_limit_succeeds(tmp_path, monkeypatch):
    source = tmp_path / "repository"
    source.mkdir()
    (source / "data.dat").write_bytes(b"snapshot boundary payload")
    _, baseline, _ = intake.snapshot(source, workspace=tmp_path)
    exact_size = baseline.stat().st_size
    baseline.unlink()

    monkeypatch.setattr(intake, "MAX_ARCHIVE", exact_size)
    _, path, origin = intake.snapshot(source, workspace=tmp_path)

    assert origin == "mapped folder"
    assert path.stat().st_size == exact_size
    with ZipFile(path) as archive:
        assert archive.read("data.dat") == b"snapshot boundary payload"


def test_snapshot_boundary_archive_one_byte_over_limit_is_removed(tmp_path, monkeypatch):
    source = tmp_path / "repository"
    source.mkdir()
    (source / "data.dat").write_bytes(b"snapshot boundary payload")
    _, baseline, _ = intake.snapshot(source, workspace=tmp_path)
    one_byte_over = baseline.stat().st_size
    baseline.unlink()

    monkeypatch.setattr(intake, "MAX_ARCHIVE", one_byte_over - 1)
    with pytest.raises(ValueError, match="SOURCE_MAX_ARCHIVE_BYTES"):
        intake.snapshot(source, workspace=tmp_path)
    assert not (tmp_path / "snapshot.zip").exists()


def test_snapshot_boundary_central_directory_counts_toward_archive_budget(tmp_path, monkeypatch):
    source = tmp_path / "repository"
    source.mkdir()
    for index in range(12):
        (source / f"entry-{index:02}.txt").touch()
    _, baseline, _ = intake.snapshot(source, workspace=tmp_path)
    final_size = baseline.stat().st_size
    # The central directory starts after all local records, including descriptors.
    raw = baseline.read_bytes()
    eocd = raw.rfind(b"PK\x05\x06")
    central_start = int.from_bytes(raw[eocd + 16:eocd + 20], "little")
    assert final_size > central_start
    baseline.unlink()

    monkeypatch.setattr(intake, "MAX_ARCHIVE", central_start)
    with pytest.raises(ValueError, match="SOURCE_MAX_ARCHIVE_BYTES"):
        intake.snapshot(source, workspace=tmp_path)
    assert not (tmp_path / "snapshot.zip").exists()


@pytest.mark.parametrize("one_byte_short", [False, True])
def test_snapshot_boundary_disk_space_accounts_for_min_free(tmp_path, monkeypatch, one_byte_short):
    source = tmp_path / "repository"
    source.mkdir()
    (source / "data.dat").write_bytes(b"disk boundary payload")
    _, baseline, _ = intake.snapshot(source, workspace=tmp_path)
    archive_size = baseline.stat().st_size
    baseline.unlink()
    monkeypatch.setattr(intake, "MIN_FREE", 10_000)
    def disk_usage(_path):
        snapshot_path = tmp_path / "snapshot.zip"
        used = snapshot_path.stat().st_size if snapshot_path.exists() else 0
        available = intake.MIN_FREE + archive_size - int(one_byte_short) - used
        return type("Usage", (), {"free": available})()

    monkeypatch.setattr(intake.shutil, "disk_usage", disk_usage)

    if one_byte_short:
        with pytest.raises(ValueError, match="Insufficient disk space"):
            intake.snapshot(source, workspace=tmp_path)
        assert not (tmp_path / "snapshot.zip").exists()
    else:
        _, path, _ = intake.snapshot(source, workspace=tmp_path)
        assert path.stat().st_size == archive_size
        with ZipFile(path) as archive:
            assert archive.read("data.dat") == b"disk boundary payload"


def test_snapshot_boundary_zip_header_rewrites_do_not_double_count_growth(tmp_path, monkeypatch):
    # A seekable ZIP writer rewrites local headers after writing member data. Those
    # writes stay within the high-water mark and must not reserve disk space twice.
    source = tmp_path / "repository"
    source.mkdir()
    (source / "data.dat").write_bytes(b"header rewrite payload")
    _, baseline, _ = intake.snapshot(source, workspace=tmp_path)
    archive_size = baseline.stat().st_size
    baseline.unlink()
    monkeypatch.setattr(intake, "MIN_FREE", 10_000)
    def disk_usage(_path):
        snapshot_path = tmp_path / "snapshot.zip"
        used = snapshot_path.stat().st_size if snapshot_path.exists() else 0
        return type("Usage", (), {"free": intake.MIN_FREE + archive_size - used})()

    monkeypatch.setattr(intake.shutil, "disk_usage", disk_usage)

    _, path, _ = intake.snapshot(source, workspace=tmp_path)

    assert path.stat().st_size == archive_size
    with ZipFile(path) as archive:
        assert archive.testzip() is None
        assert archive.read("data.dat") == b"header rewrite payload"


@pytest.mark.parametrize("size,accepted", [(4, True), (5, False)])
def test_staged_folder_member_limit_boundaries(tmp_path, monkeypatch, size, accepted):
    source = tmp_path / "source"
    source.mkdir()
    (source / "member.bin").write_bytes(b"x" * size)
    monkeypatch.setattr(intake, "MAX_MEMBER", 4)
    if accepted:
        assert len(list(intake.staged_files(source))) == 1
    else:
        with pytest.raises(ValueError, match="limit"):
            list(intake.staged_files(source))


def test_optional_zip_snapshot_rejects_source_growth_and_removes_partial(tmp_path, monkeypatch):
    source = tmp_path / "source.zip"
    with ZipFile(source, "w") as archive:
        archive.writestr("a.txt", "source")
    real_open = Path.open
    mutated = False

    class GrowingReader:
        def __init__(self, reader):
            self.reader = reader
        def __enter__(self):
            self.reader.__enter__()
            return self
        def __exit__(self, *args):
            return self.reader.__exit__(*args)
        def fileno(self):
            return self.reader.fileno()
        def read(self, size=-1):
            nonlocal mutated
            data = self.reader.read(size)
            if not mutated and data:
                mutated = True
                return data + b"x"
            return data

    def patched_open(path, mode="r", *args, **kwargs):
        reader = real_open(path, mode, *args, **kwargs)
        return GrowingReader(reader) if path == source and "r" in mode else reader

    monkeypatch.setattr(Path, "open", patched_open)
    with pytest.raises(ValueError, match="grew"):
        intake.snapshot(source, workspace=tmp_path)
    assert not (tmp_path / "snapshot.zip").exists()


def test_optional_zip_snapshot_checks_disk_space_before_copy(tmp_path, monkeypatch):
    source = tmp_path / "source.zip"
    with ZipFile(source, "w") as archive:
        archive.writestr("a.txt", "source")
    size = source.stat().st_size
    monkeypatch.setattr(intake, "MIN_FREE", 100)
    monkeypatch.setattr(intake.shutil, "disk_usage", lambda _path:
                        type("Usage", (), {"free": 100 + size - 1})())
    with pytest.raises(ValueError, match="disk space"):
        intake.snapshot(source, workspace=tmp_path)
    assert not (tmp_path / "snapshot.zip").exists()


def test_cleanup_skips_incomplete_lease_during_registration(tmp_path, monkeypatch):
    root = tmp_path / "source-work"
    source = tmp_path / "repository"
    source.mkdir()
    (source / "MAIN.CLLE").write_bytes(b"PGM\nENDPGM")
    real_lease = staging_lifecycle.lease

    def pause_before_creator_lock(stream):
        marker = Path(stream.name)
        assert marker.stat().st_size == 0
        with monkeypatch.context() as patch:
            patch.setattr(staging_lifecycle, "lease", lambda _: pytest.fail("cleanup tried to lock an incomplete marker"))
            assert cleanup(root, retention=0) == []
        assert marker.exists()
        monkeypatch.setattr(staging_lifecycle, "lease", real_lease)
        return real_lease(stream)

    monkeypatch.setattr(staging_lifecycle, "lease", pause_before_creator_lock)
    with staging(tmp_path, retention=0) as (workspace, bind):
        bind("run1")
        _, archive, _ = intake.snapshot(source, workspace=workspace)
        with ZipFile(archive) as snapshot:
            assert snapshot.read("MAIN.CLLE") == b"PGM\nENDPGM"
    assert not workspace.exists()


@pytest.mark.parametrize("operation", ["lstat", "open"])
def test_cleanup_continues_when_enumerated_marker_disappears(tmp_path, monkeypatch, operation):
    root = tmp_path / "source-work"
    root.mkdir()
    missing_id, remaining_id = "a" * 32, "b" * 32
    missing_marker = root / f"{missing_id}.lease"
    remaining_marker = root / f"{remaining_id}.lease"
    for key, marker in [(missing_id, missing_marker), (remaining_id, remaining_marker)]:
        (root / key).mkdir()
        marker.write_bytes(f"{key}\nrun1".encode("ascii"))

    monkeypatch.setattr(type(root), "glob", lambda path, pattern: [missing_marker, remaining_marker])
    original = getattr(type(root), operation)

    def remove_before_operation(path, *args, **kwargs):
        if path == missing_marker:
            path.unlink()
        return original(path, *args, **kwargs)

    monkeypatch.setattr(type(root), operation, remove_before_operation)
    events = cleanup(root, retention=0)
    assert events == [{"staging_id": remaining_id, "run_id": "run1", "outcome": "removed"}]
    assert (root / missing_id).is_dir()
    assert not remaining_marker.exists()
    assert not (root / remaining_id).exists()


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


def test_staging_entry_removes_expired_workspace_and_preserves_unexpired(tmp_path):
    canonical = tmp_path / "source.zip"
    canonical.write_bytes(b"historical")
    root = tmp_path / "source-work"
    with staging(tmp_path, 3600) as (expired, _bind):
        (expired / "source.txt").write_text("expired")
    with staging(tmp_path, 3600) as (unexpired, _bind):
        (unexpired / "source.txt").write_text("unexpired")

    now = time.time()
    os.utime(root / f"{expired.name}.lease", (now - 20, now - 20))
    os.utime(root / f"{unexpired.name}.lease", (now - 5, now - 5))

    with staging(tmp_path, 10) as (_new_workspace, _bind):
        assert not expired.exists()
        assert unexpired.exists()
        assert (unexpired / "source.txt").read_text() == "unexpired"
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
        assert kwargs["stderr"] == stage.subprocess.PIPE
        process.stderr = BytesIO(b"Host key verification failed secret")
        process.stdout = BytesIO()
        process.wait.return_value = 255
        process.poll.return_value = 255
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
