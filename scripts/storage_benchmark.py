"""Opt-in, local-only repeated-ingestion and repository storage benchmark.

Full mode launches one fresh worker per size. The default fixture is deterministic:
25% compressible operational text, 50% realistic compressible AS400 source
statements, and 25% seeded PRNG bytes (effectively incompressible). Files rotate through 64 KiB,
2 MiB and 16 MiB sizes. Use --smoke for the lightweight 2 MiB integration pass.
"""
from __future__ import annotations

import argparse
import csv
import json
import ntpath
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

SIZES = {"100m": 100 * 1024**2, "500m": 500 * 1024**2, "1g": 1024**3,
         "2g": 2 * 1024**3, "3g": 3 * 1024**3}
DEFAULT_BUDGET_MEMORY = 4 * 1024**3
DEFAULT_BUDGET_DISK = 8 * 1024**3


def _validate_discovery_cache(cold_result, warm_result, cold_metrics, warm_metrics, expected_sha):
    """Validate equivalence and the cache contract for cold and repeated lookups."""
    assert cold_result == warm_result, "cold and warm discovery payloads differ"
    assert cold_result.get("archive_sha256") == expected_sha, "discovery fingerprint differs from source"
    cold_status = cold_metrics.get("status")
    assert cold_status in {"created", "persistent-hit"}, f"unexpected first lookup status: {cold_status!r}"
    expected_reads = 1 if cold_status == "created" else 0
    assert cold_metrics.get("archive_reads") == expected_reads, (
        f"{cold_status} lookup reported archive_reads={cold_metrics.get('archive_reads')!r}; "
        f"expected {expected_reads}")
    assert warm_metrics.get("status") == "persistent-hit", (
        f"warm lookup status was {warm_metrics.get('status')!r}, expected 'persistent-hit'")
    assert warm_metrics.get("archive_reads") == 0, (
        f"warm lookup read the archive {warm_metrics.get('archive_reads')!r} times")


def _windows_extended_path(path):
    """Return a Win32 extended-length absolute path for recursive cleanup."""
    value = ntpath.abspath(os.fspath(path))
    if value.startswith("\\\\?\\"):
        return value
    if value.startswith("\\\\"):
        return "\\\\?\\UNC\\" + value.lstrip("\\")
    return "\\\\?\\" + value


def _remove_workspace(path):
    target = _windows_extended_path(path) if os.name == "nt" else os.fspath(path)
    shutil.rmtree(target)


def _record_workspace_cleanup(row, path, remover=_remove_workspace):
    try:
        remover(path)
    except OSError as exc:
        row["cleanup_status"] = "failed"
        row["cleanup_error"] = {"path": str(path), "type": type(exc).__name__, "errno": exc.errno,
                                "winerror": getattr(exc, "winerror", None), "message": str(exc)}
    else:
        row["cleanup_status"] = "completed"


def _environment(size, root):
    # Set before a worker imports app.config. These are benchmark-only values.
    return {**os.environ, "APP_MODE": "local", "APP_DATA": str(root / "store"),
            "SOURCE_MAX_ARCHIVE_BYTES": str(size + 64 * 1024**2),
            "SOURCE_MAX_EXPANDED_BYTES": str(size + 1024 * 1024),
            "SOURCE_MAX_MEMBER_BYTES": str(16 * 1024**2),
            "SOURCE_MAX_FILES": "4000", "SOURCE_MIN_FREE_BYTES": "0",
            "SOURCE_RETENTION_SECONDS": "0", "AGENT_RUNTIME": "deterministic"}


def _worker(size, root):
    # Imports intentionally occur only after the parent has installed overrides.
    import hashlib
    import random
    from app.discovery import unpack
    from app.intake import snapshot
    from app.source_cache import ensure_source_cache, load_discovery
    from app.staging_lifecycle import cleanup, staging
    from app.store import LocalStore, digest, source_data
    from app.workflow import add_source, new_project

    root.mkdir(parents=True, exist_ok=True)
    source_dir = root / "source"
    source_dir.mkdir()
    code = ("**free\nDCL-S ITEM CHAR(32);\nDCL-S COUNT PACKED(9:0);\n"
            "EXEC SQL SELECT ITEM INTO :ITEM FROM INVENTORY WHERE STATUS = 'A';\n"
            "IF COUNT > 0;\n  CALLP PROCESS_ITEM(ITEM);\nENDIF;\n")
    text = "AS400 source fixture. Inventory interface record, operational note, and data mapping.\n"
    sizes = [64 * 1024, 2 * 1024**2, 16 * 1024**2]
    target = size
    index = 0
    while target > 0:
        amount = min(sizes[index % 3], target)
        kind = index % 4
        path = source_dir / f"AREA{index // 100:03}/MEMBER{index:05}{'.RPGLE' if kind in (1, 2) else '.DAT'}"
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("wb") as output:
            if kind == 0:
                block = (text * (min(amount, 256 * 1024) // len(text) + 1)).encode()[:min(amount, 256 * 1024)]
                for _ in range((amount + len(block) - 1) // len(block)):
                    output.write(block[:amount - output.tell()])
            elif kind in (1, 2):
                block = (code * (min(amount, 256 * 1024) // len(code) + 1)).encode()[:min(amount, 256 * 1024)]
                while output.tell() < amount:
                    output.write(block[:amount - output.tell()])
            else:
                rng = random.Random(0xA5400 + index)
                remaining = amount
                while remaining:
                    chunk = rng.randbytes(min(256 * 1024, remaining))
                    output.write(chunk)
                    remaining -= len(chunk)
        target -= amount
        index += 1
    (source_dir / "source_members.csv").write_text("path,member\n", encoding="utf-8")

    store = LocalStore(root / "store")
    project = new_project("Storage benchmark", "isolated benchmark project", "benchmark")
    store.create(project)
    original = None
    original_source_key = None
    measurements = []
    snapshots = set()
    for run_number in range(1, 5):
        if run_number == 4:
            member = next(source_dir.rglob("*.RPGLE"))
            with member.open("ab") as output:
                output.write(b"// benchmark-only source modification\n")
        phase = {}
        with staging(root / "staging", retention=3600) as (work, _bind):
            started = time.perf_counter()
            _, archive, _ = snapshot(source_dir, workspace=work)
            phase["snapshot_s"] = time.perf_counter() - started
            started = time.perf_counter()
            files = unpack(archive, validate_only=True)
            phase["validation_s"] = time.perf_counter() - started
            started = time.perf_counter()
            sha = digest(archive)
            phase["hash_s"] = time.perf_counter() - started
            if run_number < 4 and original is None:
                original = (sha, archive.stat().st_size)
            if run_number == 4 and sha == original[0]:
                raise AssertionError("Modified ingestion did not change snapshot hash")
            puts = []
            real_put = store.put
            def timed_put(key, data):
                begin = time.perf_counter()
                result = real_put(key, data)
                puts.append(time.perf_counter() - begin)
                return result
            store.put = timed_put
            started = time.perf_counter()
            updated = add_source(store, project["id"], "source", archive, "benchmark", "benchmark")
            source = updated["source"]
            if original_source_key is None:
                original_source_key = source["key"]
            phase["add_source_s"] = time.perf_counter() - started
            phase["persistence_s"] = sum(puts)
            store.put = real_put
            snapshots.add(source["key"])
            started = time.perf_counter()
            discovery, _, cold = load_discovery(store, project["id"], source)
            phase["discovery_cold_s"] = time.perf_counter() - started
            started = time.perf_counter()
            warm, _, warm_metrics = load_discovery(store, project["id"], source)
            phase["discovery_warm_s"] = time.perf_counter() - started
            _validate_discovery_cache(discovery, warm, cold, warm_metrics, sha)
            started = time.perf_counter()
            ensure_source_cache(store, project["id"], source, discovery, archive)
            phase["source_cache_s"] = time.perf_counter() - started
            if run_number == 4:
                assert digest(source_data(store, original_source_key)) == original[0]
            measurements.append({"ingestion": run_number, "sha256": sha, "archive_bytes": archive.stat().st_size,
                                 "expanded_bytes": sum(row.stat().st_size for row in source_dir.rglob("*") if row.is_file()),
                                 "files": len(files), "phases": phase})
    blob_root = store.root / "blobs"
    source_blobs = list((blob_root / project["id"] / "sources").glob("*.zip"))
    if len(source_blobs) != 2 or len(snapshots) != 2:
        raise AssertionError(f"expected exactly two persistent source snapshots, found {len(source_blobs)}")
    staging_root = root / "staging" / "source-work"
    incomplete_markers = sum(1 for marker in staging_root.glob("*.lease")
                             if marker.stat().st_size < len((marker.stem + "\n").encode()))
    abandoned_writes = sum(1 for path in (store.root / "blobs").rglob("*.tmp"))
    first_blob_bytes = next(path.stat().st_size for path in source_blobs if path.stem == original[0])
    historical_growth = sum(path.stat().st_size for path in source_blobs) - first_blob_bytes
    retained_before_cleanup = sum(p.stat().st_size for p in root.rglob("*") if p.is_file())
    started = time.perf_counter()
    cleanup(root / "staging" / "source-work", retention=0)
    cleanup_s = time.perf_counter() - started
    retained_after_cleanup = sum(p.stat().st_size for p in root.rglob("*") if p.is_file())
    return {"target_expanded_bytes": size, "actual_expanded_bytes": measurements[-1]["expanded_bytes"],
            "ingestions": measurements, "persistent_source_snapshots": len(source_blobs),
            "compression_ratio": measurements[0]["archive_bytes"] / measurements[0]["expanded_bytes"],
            "retained_storage_bytes": retained_after_cleanup,
            "temporary_storage_bytes_at_peak": 0,
            "unchanged_source_snapshot_count": 1,
            "modified_source_artifact_growth_bytes": historical_growth,
            "incomplete_lease_markers_observed": incomplete_markers,
            "abandoned_store_writes_observed": abandoned_writes,
            "persistent_rendering_markers_in_benchmark_scope": 0,
            "reclaimed_bytes": max(0, retained_before_cleanup - retained_after_cleanup),
            "cleanup_s": cleanup_s, "cleanup_limitations": [
                "incomplete lease headers are ignored and may persist",
                "rendering lease markers are outside staging cleanup",
                "historical source snapshots are intentionally retained",
                "an interrupted LocalStore temporary write may leave an orphan if process termination bypasses finally"]}


def _sample_tree(process, root):
    import psutil
    rss = 0
    processes = []
    if process is not None:
        processes = [process]
        try:
            processes.extend(process.children(recursive=True))
        except psutil.NoSuchProcess:
            pass
    for proc in processes:
        try:
            rss += proc.memory_info().rss
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    disk = sum(path.stat().st_size for path in root.rglob("*") if path.is_file())
    return rss, disk


def _validated_worker_payload(payload, size):
    if not isinstance(payload, dict):
        raise ValueError("worker result must be a JSON object")
    if payload.get("target_expanded_bytes") != size:
        raise ValueError("worker result target size does not match the requested size")
    ingestions = payload.get("ingestions")
    if not isinstance(ingestions, list) or len(ingestions) != 4:
        raise ValueError("worker result must contain four ingestion measurements")
    if payload.get("persistent_source_snapshots") != 2:
        raise ValueError("worker result did not verify exactly two source snapshots")
    if any(not isinstance(row, dict) or not isinstance(row.get("sha256"), str)
           or not isinstance(row.get("phases"), dict) for row in ingestions):
        raise ValueError("worker result contains incomplete ingestion measurements")
    return payload


def _run_worker(label, size, workroot, budget_memory, budget_disk, result):
    import psutil
    env = _environment(size, workroot)
    repo_root = str(Path(__file__).resolve().parents[1])
    available = shutil.disk_usage(workroot.parent).free
    required = size * 3 + 128 * 1024**2
    if available < required or required > budget_disk:
        result.update(status="blocked", reason=f"disk preflight needs {required} bytes; free={available}; budget={budget_disk}")
        return
    command = [sys.executable, "-m", "scripts.storage_benchmark", "--worker", str(size), str(workroot)]
    process = subprocess.Popen(command, cwd=repo_root, env=env,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        child = psutil.Process(process.pid)
    except psutil.NoSuchProcess:
        child = None
    try:
        base_memory, base_disk = _sample_tree(child, workroot)
    except psutil.NoSuchProcess:
        base_memory, base_disk = 0, 0
    peak_memory, peak_disk = base_memory, base_disk
    while process.poll() is None:
        try:
            memory, disk = _sample_tree(child, workroot)
        except psutil.NoSuchProcess:
            # A worker can exit after poll() and before psutil finishes sampling.
            # Keep the last valid sample and let poll()/returncode decide success.
            memory, disk = peak_memory, peak_disk
        peak_memory, peak_disk = max(peak_memory, memory), max(peak_disk, disk)
        if peak_memory > budget_memory or peak_disk > budget_disk:
            try:
                child.kill()
                for descendant in child.children(recursive=True):
                    descendant.kill()
            except psutil.Error:
                pass
            process.wait()
            result.update(status="blocked", reason="configured memory or disk safety budget exceeded",
                          baseline_tree_rss_bytes=base_memory, peak_tree_rss_bytes=peak_memory,
                          peak_disk_bytes=peak_disk)
            return
        time.sleep(.1)
    stdout, stderr = process.communicate()
    if process.returncode:
        result.update(status="failed", reason=(stderr[-2000:] or stdout[-2000:]),
                      exit_code=process.returncode, baseline_tree_rss_bytes=base_memory,
                      peak_tree_rss_bytes=peak_memory, peak_disk_bytes=peak_disk)
        return
    try:
        payload = _validated_worker_payload(json.loads(stdout), size)
    except (json.JSONDecodeError, ValueError) as exc:
        result.update(status="failed", reason=f"Invalid worker result: {exc}; stderr={stderr[-1000:]}; "
                      f"stdout={stdout[-1000:]}", exit_code=process.returncode,
                      baseline_tree_rss_bytes=base_memory, peak_tree_rss_bytes=peak_memory,
                      peak_disk_bytes=peak_disk)
        return
    result.update(payload, status="completed", exit_code=process.returncode,
                  baseline_tree_rss_bytes=base_memory,
                  peak_tree_rss_bytes=peak_memory, peak_disk_bytes=peak_disk)
    result["temporary_storage_bytes_at_peak"] = max(
        0, peak_disk - result.get("retained_storage_bytes", 0))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--smoke", action="store_true", help="run a 2 MiB local integration smoke pass")
    parser.add_argument("--sizes", nargs="+", choices=SIZES, default=list(SIZES))
    parser.add_argument("--output", type=Path, default=Path("storage-benchmark-results"))
    parser.add_argument("--memory-budget-gib", type=float, default=4)
    parser.add_argument("--disk-budget-gib", type=float, default=8)
    parser.add_argument("--worker", nargs=2, metavar=("BYTES", "ROOT"), help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.worker:
        size, root = int(args.worker[0]), Path(args.worker[1])
        print(json.dumps(_worker(size, root)))
        return 0
    if args.smoke:
        SIZES["smoke"] = 2 * 1024**2
        labels = ["smoke"]
    else:
        labels = args.sizes
    args.output.mkdir(parents=True, exist_ok=True)
    import psutil
    disk = shutil.disk_usage(args.output)
    rows = []
    for label in labels:
        size = SIZES[label]
        tmp = Path(tempfile.mkdtemp(prefix=f"as400-storage-{label}-"))
        row = {"size": label, "status": "starting"}
        try:
            _run_worker(label, size, tmp, int(args.memory_budget_gib * 1024**3),
                        int(args.disk_budget_gib * 1024**3), row)
        except Exception as exc:
            if row["status"] == "starting":
                row["status"] = "failed"
                row["reason"] = f"{type(exc).__name__}: {exc}"
        finally:
            _record_workspace_cleanup(row, tmp)
        rows.append(row)
        print(f"{label}: {row['status']}" + (f" - {row.get('reason')}" if row.get("reason") else ""), flush=True)
    json_path = args.output / "results.json"
    json_path.write_text(json.dumps({"schema": "as400-storage-benchmark/v1", "host": {
        "os": platform.platform(), "python": sys.version, "processor": platform.processor(),
        "logical_cpus": os.cpu_count(), "physical_memory_bytes": psutil.virtual_memory().total,
        "filesystem_capacity_bytes": disk.total, "filesystem_free_bytes_at_start": disk.free,
        "filesystem_root": str(args.output.resolve()),
        "sampling": "100 ms psutil process-tree RSS and recursive file-size polling",
        "memory_budget_bytes": int(args.memory_budget_gib * 1024**3),
        "disk_budget_bytes": int(args.disk_budget_gib * 1024**3),
        "overrides": "SOURCE_MAX_ARCHIVE_BYTES=size+64MiB; SOURCE_MAX_EXPANDED_BYTES=size+1MiB; "
                     "SOURCE_MAX_MEMBER_BYTES=16MiB; SOURCE_MAX_FILES=4000; SOURCE_MIN_FREE_BYTES=0; "
                     "SOURCE_RETENTION_SECONDS=0; APP_MODE=local; AGENT_RUNTIME=deterministic"}, "results": rows}, indent=2), encoding="utf-8")
    with (args.output / "results.csv").open("w", newline="", encoding="utf-8") as output:
        writer = csv.DictWriter(output, fieldnames=["size", "status", "reason", "cleanup_status", "cleanup_error",
                                                   "peak_tree_rss_bytes",
                                                   "peak_disk_bytes", "persistent_source_snapshots",
                                                   "retained_storage_bytes", "reclaimed_bytes"])
        writer.writeheader()
        writer.writerows({key: row.get(key, "") for key in writer.fieldnames} for row in rows)
    completed = sum(row["status"] == "completed" for row in rows)
    blocked = sum(row["status"] == "blocked" for row in rows)
    failed = sum(row["status"] == "failed" or row.get("cleanup_status") == "failed" for row in rows)
    print(f"Summary: completed={completed}, blocked={blocked}, failed={failed}")
    print(f"Results: {json_path} and {args.output / 'results.csv'}")
    return 0 if all(row["status"] == "completed" and row.get("cleanup_status") == "completed"
                    for row in rows) else 2


if __name__ == "__main__":
    raise SystemExit(main())
