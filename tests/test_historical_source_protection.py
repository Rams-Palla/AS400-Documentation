import io
from zipfile import ZipFile

import pytest

from app import workflow
from app.staging_lifecycle import cleanup, staging
from app.store import AzureStore, LocalStore, _active_download, digest, source_data


def archive(label):
    output = io.BytesIO()
    with ZipFile(output, "w") as bundle:
        bundle.writestr("MAIN.RPGLE", f"**free\n// {label}\nreturn;\n")
    return output.getvalue()


class Downloader:
    def __init__(self, chunks):
        self.values = chunks

    def chunks(self):
        for value in self.values:
            if isinstance(value, Exception):
                raise value
            yield value


class BlobClient:
    def __init__(self, chunks):
        self.values = chunks

    def download_blob(self, _key, **_kwargs):
        return Downloader(self.values)


def azure_store(chunks):
    store = object.__new__(AzureStore)
    store.blobs = BlobClient(chunks)
    return store


def test_interrupted_azure_download_does_not_publish_partial_file(tmp_path):
    store = azure_store([b"partial", OSError("interrupted")])
    token = _active_download.set(tmp_path)
    try:
        with pytest.raises(OSError, match="interrupted"):
            source_data(store, "project/sources/key.zip", "a" * 64)
    finally:
        _active_download.reset(token)
    assert list(tmp_path.iterdir()) == []


def test_invalid_existing_staged_download_is_rejected_without_removal(tmp_path):
    store = azure_store([b"valid"])
    key = "project/sources/key.zip"
    target = tmp_path / digest(key.encode())
    target.write_bytes(b"invalid")
    token = _active_download.set(tmp_path)
    try:
        with pytest.raises(ValueError, match="Staged artifact checksum mismatch"):
            source_data(store, key, digest(b"valid"))
    finally:
        _active_download.reset(token)
    assert target.read_bytes() == b"invalid"


def test_azure_download_checksum_mismatch_leaves_no_staged_artifact(tmp_path):
    store = azure_store([b"wrong", b"bytes"])
    token = _active_download.set(tmp_path)
    try:
        with pytest.raises(ValueError, match="Downloaded artifact checksum mismatch"):
            source_data(store, "project/sources/key.zip", digest(b"expected"))
    finally:
        _active_download.reset(token)
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("kind", ["local", "azure"])
def test_add_source_rejects_corrupt_existing_source_and_preserves_project(kind, tmp_path):
    raw = archive("new snapshot")
    project = workflow.new_project("Sample", "", "tester")
    if kind == "local":
        store = LocalStore(tmp_path / "local")
        store.create(project)
        put_corrupt = lambda key: (store.root / "blobs" / key).parent.mkdir(parents=True, exist_ok=True)
        corrupt = lambda key: (store.root / "blobs" / key).write_bytes(b"corrupt immutable blob")
    else:
        store = object.__new__(AzureStore)
        blobs = {}
        class ExistingBlobClient:
            def upload_blob(self, key, _data):
                if key not in blobs:
                    blobs[key] = _data.read() if hasattr(_data, "read") else _data

            def download_blob(self, key, **_kwargs):
                return Downloader([blobs[key]])

        store.blobs = ExistingBlobClient()
        store.project = project
        store.get = lambda _key: store.project.copy()
        store.edit = lambda _key, update: (update(store.project), store.project)[1]
        put_corrupt = lambda key: None
        corrupt = lambda key: blobs.__setitem__(key, b"corrupt immutable blob")
    key = f"{project['id']}/sources/{digest(raw)}.zip"
    put_corrupt(key)
    corrupt(key)
    before = store.get(project["id"])
    with pytest.raises(ValueError, match="Persisted source artifact checksum mismatch"):
        workflow.add_source(store, project["id"], "new.zip", raw, "upload", "tester")
    assert store.get(project["id"]) == before


def test_two_source_versions_keep_original_run_and_release_references_after_cleanup(tmp_path):
    store = LocalStore(tmp_path / "store")
    project = workflow.new_project("Sample", "", "tester")
    store.create(project)
    first_bytes, second_bytes = archive("first"), archive("second")
    workflow.add_source(store, project["id"], "first.zip", first_bytes, "upload", "tester")
    first_source = store.get(project["id"])["source"]
    workflow.add_run(store, project["id"], [], "tester")
    first_run = workflow.current(store.get(project["id"]))
    references = {
        "evidence": f"{project['id']}/{first_run['id']}/evidence.json",
        "independent": f"{project['id']}/{first_run['id']}/agent-reruns/job/A1-data.json",
        "recovery": f"{project['id']}/{first_run['id']}/recovery/bundle.json",
        "approval": f"{project['id']}/{first_run['id']}/approved/draft.json",
        "release": f"{project['id']}/releases/{first_run['id']}-v1.zip",
    }
    artifact_bytes = {name: (name + " original").encode() for name in references}
    for name, key in references.items():
        store.put(key, artifact_bytes[name])
    def publish(p):
        p["runs"][0]["status"] = "published"
        p["runs"][0]["agent_reruns"] = [{"status": "SUCCEEDED", "source_sha256": first_source["sha256"],
                                             "input_refs": {"source_snapshot": first_source["key"],
                                                            "evidence": references["evidence"]},
                                             "artifact_ref": references["independent"]}]
        p["runs"][0]["recovery_ref"] = references["recovery"]
        p["runs"][0]["approvals"]["assembly"] = {"key": references["approval"]}
        p["releases"].append({"id": "first-release", "bundle": references["release"]})
    store.edit(project["id"], publish)

    workflow.add_source(store, project["id"], "second.zip", second_bytes, "upload", "tester")
    with staging(tmp_path / "staging", retention=0) as (_active, _bind):
        pass
    cleanup(tmp_path / "staging" / "source-work", retention=0)

    current = store.get(project["id"])
    original = current["runs"][0]
    assert original["source"] == first_source
    assert digest(source_data(store, first_source["key"])) == first_source["sha256"]
    assert digest(source_data(store, current["source"]["key"])) == digest(second_bytes)
    assert original["agent_reruns"][0]["input_refs"]["source_snapshot"] == first_source["key"]
    assert original["agent_reruns"][0]["source_sha256"] == first_source["sha256"]
    assert original["recovery_ref"] == references["recovery"]
    assert original["approvals"]["assembly"]["key"] == references["approval"]
    assert current["releases"][0]["bundle"] == references["release"]
    for name, key in references.items():
        assert store.read(key) == artifact_bytes[name]
