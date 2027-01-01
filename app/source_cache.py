"""Content-addressed source-member caches scoped to one project and source snapshot."""

import json
from threading import Lock
import zlib
from functools import lru_cache

from .config import ROOT
from .source_evidence import SOURCE_KINDS, SourceEvidence, _decoded_status, has_rejected_controls
from .store import digest, encode, source_data, data_size

CACHE_SCHEMA = "decoded-source-v2"
_LOAD_LOCK = Lock()


def inventory_signature(discovery):
    rows = sorted((row["path"], row["kind"], row["sha256"], row["line_count"],
                   row.get("bytes"), row.get("encoding"), row.get("ccsid"))
                  for row in discovery["inventory"] if row["kind"] in SOURCE_KINDS)
    return digest(encode(rows))


def processing_signature():
    """Invalidate decoded data if any source decoder or evidence policy code changes."""
    paths = [ROOT / "app" / name for name in ("discovery.py", "manual.py", "source_evidence.py")]
    paths.append(ROOT / "requirements.txt")
    return digest(encode([(path.name, digest(path.read_bytes())) for path in paths]))


def load_discovery(store, project_id, source):
    """Reuse discovery only when the immutable snapshot and discovery code both match."""
    from .discovery import discover

    code_hash = digest((ROOT / "app" / "discovery.py").read_bytes())
    fingerprint = digest(encode(["discovery-v1", source["sha256"], code_hash]))
    key = f"{project_id}/dc/{fingerprint}.json"
    if store.exists(key):
        result = json.loads(store.read(key))
        if result.get("archive_sha256") != source["sha256"]:
            raise ValueError("Discovery checkpoint does not match the source archive.")
        return result, None, {"status": "persistent-hit", "archive_reads": 0}
    archive = source_data(store, source["key"])
    if digest(archive) != source["sha256"]:
        raise ValueError("Stored source archive does not match its recorded fingerprint.")
    result = discover(archive)
    store.put(key, encode(result))
    return result, archive, {"status": "created", "archive_reads": 1,
                             "archive_bytes_read": data_size(archive)}


def cache_index_key(project_id, source_sha256, discovery, policy_signature):
    if discovery.get("archive_sha256") != source_sha256:
        raise ValueError("Discovery fingerprint does not match the active source cache snapshot.")
    inventory = inventory_signature(discovery)
    processing = processing_signature()
    fingerprint = digest(encode([CACHE_SCHEMA, source_sha256, inventory, policy_signature, processing]))
    return (f"{project_id}/sc/{fingerprint}/index.json",
            {"schema": CACHE_SCHEMA, "source_sha256": source_sha256, "inventory_signature": inventory,
             "policy_signature": policy_signature, "processing_signature": processing})


def _write_cache(store, project_id, source, discovery, archive):
    policy = SourceEvidence.current_policy_signature()
    index_key, identity = cache_index_key(project_id, source["sha256"], discovery, policy)
    if store.exists(index_key):
        index = store.read(index_key)
        return {"index_key": index_key, "status": "persistent-hit", "members": len(json.loads(index)["entries"]),
                "bytes_read_from_source": 0, "index_sha256": digest(index)}

    archive_reads = 0
    if archive is None:
        archive = source_data(store, source["key"])
        archive_reads = data_size(archive)
    snapshot = SourceEvidence(archive, discovery)
    folder = index_key.rsplit("/", 1)[0]
    entries = {}
    for path, member in snapshot.paths.items():
        record = {"path": path, "sha256": member["sha256"], "kind": member["kind"],
                  "line_count": member["line_count"], "status": snapshot.source_status(path),
                  "lines": snapshot.lines(path)}
        compressor = zlib.compressobj(6)
        parts = []
        for token in json.JSONEncoder(ensure_ascii=False, separators=(",", ":")).iterencode(record):
            block = compressor.compress(token.encode())
            if block:
                parts.append(block)
        payload = b"".join([*parts, compressor.flush()])
        member_key = f"{folder}/m/{digest(path.encode())[:32]}.z"
        store.put(member_key, payload)
        entries[path] = {"key": member_key, "payload_sha256": digest(payload),
                         "source_sha256": member["sha256"], "line_count": member["line_count"]}
    index = {**identity, "project_id": project_id, "entries": entries}
    raw_index = encode(index)
    store.put(index_key, raw_index)
    return {"index_key": index_key, "status": "created", "members": len(entries),
            "bytes_read_from_source": archive_reads, "index_sha256": digest(raw_index)}


def ensure_source_cache(store, project_id, source, discovery, archive=None):
    """Create cache entries once, after discovery, with an idempotent content key."""
    return _write_cache(store, project_id, source, discovery, archive)


@lru_cache(maxsize=1)
def _load_cached_source(store, index_key, source_sha256, policy_signature, expected_identity, inventory_payload):
    index = json.loads(store.read(index_key))
    if any(index.get(key) != value for key, value in json.loads(expected_identity).items()):
        raise ValueError("Persistent source cache fingerprints do not match the current processing version.")
    if (index.get("schema") != CACHE_SCHEMA or index.get("source_sha256") != source_sha256
            or index.get("policy_signature") != policy_signature):
        raise ValueError("Persistent source cache identity does not match the active source.")
    discovery = json.loads(inventory_payload)
    inventory = {row["path"]: row for row in discovery["inventory"] if row["kind"] in SOURCE_KINDS}
    if set(index["entries"]) != set(inventory) or any(
            entry.get("source_sha256") != inventory[path]["sha256"]
            or entry.get("line_count") != inventory[path]["line_count"]
            for path, entry in index["entries"].items()):
        raise ValueError("Persistent source cache index does not match the discovery inventory.")

    @lru_cache(maxsize=16)
    def load_member(path):
        entry = index["entries"][path]
        member = inventory[path]
        payload = store.read(entry["key"])
        if digest(payload) != entry["payload_sha256"]:
            raise ValueError("Persistent source cache member checksum mismatch.")
        record = json.loads(zlib.decompress(payload))
        if (record.get("path") != path or record.get("sha256") != entry["source_sha256"]
                or record.get("kind") != member["kind"] or record.get("line_count") != entry["line_count"]):
            raise ValueError("Persistent source cache member does not match its index.")
        lines, status = record.get("lines"), record.get("status")
        if not isinstance(lines, list) or not all(isinstance(line, str) for line in lines):
            raise ValueError("Cached lines must contain text.")
        if status == "evidence_projection_rejected":
            if lines or not member["line_count"] or member["kind"] == "Other":
                raise ValueError("Invalid cached evidence projection rejection.")
        elif (len(lines) != member["line_count"] or status != _decoded_status(member, member.get("encoding", ""), lines)
              or any(has_rejected_controls(line) or "\n" in line or "\r" in line for line in lines)):
            raise ValueError("Persistent source cache decoded evidence does not match the inventory.")
        return status, tuple(lines)

    return SourceEvidence.from_cached_lines(discovery, policy_signature,
                                            index["entries"], loader=load_member)


def load_source_evidence(store, project_id, source, discovery):
    policy = SourceEvidence.current_policy_signature()
    index_key, identity = cache_index_key(project_id, source["sha256"], discovery, policy)
    if store.exists(index_key):
        inventory_payload = encode({"archive_sha256": discovery["archive_sha256"],
                                    "repository_manifest": discovery.get("repository_manifest", {}),
                                    "inventory": discovery["inventory"]}).decode()
        with _LOAD_LOCK:
            snapshot = _load_cached_source(store, index_key, source["sha256"], policy,
                                           encode(identity).decode(), inventory_payload)
        snapshot.change_plan = discovery.get("source_changes", {})
        return snapshot, {"status": "persistent-hit", "members": len(snapshot.paths), "archive_reads": 0}
    archive = source_data(store, source["key"])
    snapshot = SourceEvidence(archive, discovery)
    snapshot.change_plan = discovery.get("source_changes", {})
    result = _write_cache(store, project_id, source, discovery, archive)
    return snapshot, {"status": result["status"], "members": result["members"],
                      "archive_reads": 1 if result["bytes_read_from_source"] else 0}


def clear_memory_cache():
    """Clear process-local decoded lines for deterministic cache tests and service recycling."""
    _load_cached_source.cache_clear()
