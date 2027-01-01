"""Small local checks for the opt-in storage benchmark's core invariants."""
import json
from types import SimpleNamespace
import subprocess
import sys
from pathlib import Path

import psutil
from scripts import storage_benchmark as benchmark
from scripts.storage_benchmark import (_record_workspace_cleanup, _run_worker,
                                       _validate_discovery_cache, _windows_extended_path)
from app.discovery import discover
from app.intake import snapshot
from app.source_cache import load_discovery
from app.staging_lifecycle import cleanup, staging
from app.store import LocalStore, digest, source_data
from app.workflow import add_source, new_project


def test_repeated_snapshot_ingestion_keeps_one_unchanged_blob_and_history(tmp_path):
    source_dir = tmp_path / "source"
    source_dir.mkdir()
    member = source_dir / "MAIN.RPGLE"
    member.write_text("**free\nDCL-S ITEM CHAR(10);\nRETURN;\n", encoding="utf-8")
    store = LocalStore(tmp_path / "data")
    project = new_project("Storage smoke", "", "test")
    store.create(project)

    hashes = []
    for _ in range(3):
        with staging(tmp_path / "staging") as (workspace, _bind):
            _, archive, _ = snapshot(source_dir, workspace=workspace)
            updated = add_source(store, project["id"], "smoke", archive, "test", "test")
            source = updated["source"]
            hashes.append(source["sha256"])
            cold, _, metrics = load_discovery(store, project["id"], source)
            warm, _, warm_metrics = load_discovery(store, project["id"], source)
            assert cold == warm
            assert metrics["status"] in {"created", "persistent-hit"}
            assert warm_metrics["status"] == "persistent-hit"
            assert cold == discover(archive)
    assert len(set(hashes)) == 1
    old_key = store.get(project["id"])["source"]["key"]

    member.write_text("**free\nDCL-S ITEM CHAR(10);\n// changed\nRETURN;\n", encoding="utf-8")
    with staging(tmp_path / "staging") as (workspace, _bind):
        _, archive, _ = snapshot(source_dir, workspace=workspace)
        changed = add_source(store, project["id"], "smoke", archive, "test", "test")["source"]
    assert changed["sha256"] != hashes[0]
    assert digest(source_data(store, old_key)) == hashes[0]
    assert len(list((store.root / "blobs" / project["id"] / "sources").glob("*.zip"))) == 2

    events = cleanup(tmp_path / "staging" / "source-work", retention=0)
    assert all(event["outcome"] in {"removed", "retained"} for event in events)


def test_worker_subprocess_uses_module_entrypoint_and_completes(tmp_path):
    workroot = tmp_path / "worker"
    workroot.mkdir()
    result = {"size": "smoke", "status": "starting"}

    _run_worker("smoke", 2 * 1024**2, workroot, 2 * 1024**3, 2 * 1024**3, result)

    assert result["status"] == "completed", result.get("reason")
    assert result["persistent_source_snapshots"] == 2
    assert result["unchanged_source_snapshot_count"] == 1


def test_smoke_command_writes_successful_machine_readable_report(tmp_path):
    repo_root = Path(__file__).resolve().parents[1]
    output = tmp_path / "smoke-report"
    completed = subprocess.run(
        [sys.executable, "-m", "scripts.storage_benchmark", "--smoke", "--output", str(output)],
        cwd=repo_root, capture_output=True, text=True, check=False, timeout=120)

    assert completed.returncode == 0, completed.stdout + completed.stderr
    report = json.loads((output / "results.json").read_text(encoding="utf-8"))
    assert report["results"][0]["status"] == "completed"
    assert report["results"][0]["persistent_source_snapshots"] == 2
    assert (output / "results.csv").is_file()


def test_discovery_cache_validation_accepts_cold_then_already_persisted_lookup():
    payload = {"archive_sha256": "snapshot-hash", "inventory": []}
    _validate_discovery_cache(payload, payload,
                              {"status": "created", "archive_reads": 1},
                              {"status": "persistent-hit", "archive_reads": 0}, "snapshot-hash")
    _validate_discovery_cache(payload, payload,
                              {"status": "persistent-hit", "archive_reads": 0},
                              {"status": "persistent-hit", "archive_reads": 0}, "snapshot-hash")


def test_windows_cleanup_path_uses_extended_length_form():
    assert _windows_extended_path(r"C:\work\nested") == r"\\?\C:\work\nested"
    assert _windows_extended_path(r"\\server\share\nested") == r"\\?\UNC\server\share\nested"


def test_cleanup_failure_is_reported_without_overwriting_worker_failure(tmp_path):
    row = {"status": "failed", "reason": "worker retained its original traceback"}

    def failed_remove(_path):
        raise OSError(3, "path not found during cleanup")

    _record_workspace_cleanup(row, tmp_path / "workspace", failed_remove)

    assert row["status"] == "failed"
    assert row["reason"] == "worker retained its original traceback"
    assert row["cleanup_status"] == "failed"
    assert row["cleanup_error"]["errno"] == 3


def test_sample_tree_keeps_live_process_memory_when_descendant_disappears(tmp_path):
    class GoneDescendant:
        def memory_info(self):
            raise psutil.NoSuchProcess(4201)

    class LiveProcess:
        def children(self, recursive):
            assert recursive is True
            return [GoneDescendant()]

        def memory_info(self):
            return SimpleNamespace(rss=1234)

    (tmp_path / "disk-sample").write_bytes(b"12345")
    assert benchmark._sample_tree(LiveProcess(), tmp_path) == (1234, 5)


def test_sample_tree_handles_worker_disappearing_during_descendant_enumeration(tmp_path):
    class GoneProcess:
        def children(self, recursive):
            assert recursive is True
            raise psutil.NoSuchProcess(4202)

        def memory_info(self):
            raise psutil.NoSuchProcess(4202)

    (tmp_path / "disk-sample").write_bytes(b"1234567")
    assert benchmark._sample_tree(GoneProcess(), tmp_path) == (0, 7)


def test_run_worker_preserves_peaks_and_uses_exit_code_after_sampling_race(tmp_path, monkeypatch):
    size = 2 * 1024**2
    payload = {"target_expanded_bytes": size, "ingestions": [
        {"sha256": str(index), "phases": {}} for index in range(4)],
        "persistent_source_snapshots": 2, "retained_storage_bytes": 17}

    class FinishedWorker:
        pid = 4203
        returncode = 0

        def __init__(self):
            self.polls = iter((None, 0))

        def poll(self):
            return next(self.polls)

        def communicate(self):
            return json.dumps(payload), ""

    monkeypatch.setattr(psutil, "Process", lambda _pid: object())
    monkeypatch.setattr(benchmark.subprocess, "Popen", lambda *_args, **_kwargs: FinishedWorker())
    samples = iter(((321, 654), psutil.NoSuchProcess(4203)))

    def sample_tree(_process, _root):
        sample = next(samples)
        if isinstance(sample, BaseException):
            raise sample
        return sample

    monkeypatch.setattr(benchmark, "_sample_tree", sample_tree)
    result = {"size": "smoke", "status": "starting"}

    _run_worker("smoke", size, tmp_path / "worker", 2 * 1024**3, 2 * 1024**3, result)

    assert result["status"] == "completed"
    assert result["exit_code"] == 0
    assert result["peak_tree_rss_bytes"] == 321
    assert result["peak_disk_bytes"] == 654
