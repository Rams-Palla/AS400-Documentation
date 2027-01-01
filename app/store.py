import copy
import shutil
import hashlib
import json
import os
import sqlite3
from functools import lru_cache
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from uuid import uuid4

from .config import DATA, MODE, credential, required


def digest(data):
    if isinstance(data, Path):
        with data.open("rb") as stream:
            return hashlib.file_digest(stream, "sha256").hexdigest()
    return hashlib.sha256(data).hexdigest()


_active_download = ContextVar("source_download", default=None)


@contextmanager
def download_scope(store, run_id):
    if not isinstance(store, AzureStore):
        yield
        return
    from .staging_lifecycle import staging
    with staging(DATA) as (folder, bind):
        bind(run_id)
        token = _active_download.set(folder)
        try:
            yield
        finally:
            _active_download.reset(token)


def source_data(store, key, expected=None):
    if isinstance(store, LocalStore):
        return store.root / "blobs" / key
    folder = _active_download.get()
    if isinstance(store, AzureStore) and folder is not None:
        from .config import MIN_FREE, MAX_ARCHIVE
        target = folder / digest(key.encode())
        expected = expected or Path(key).stem
        if target.exists():
            if digest(target) != expected:
                raise ValueError("Staged artifact checksum mismatch.")
            return target
        temporary = folder / (target.name + "." + uuid4().hex + ".tmp")
        try:
            hasher = hashlib.sha256()
            with temporary.open("xb") as stream:
                for chunk in store.blobs.download_blob(key, max_concurrency=1).chunks():
                    if key.endswith(".zip") and "/sources/" in key and stream.tell() + len(chunk) > MAX_ARCHIVE:
                        raise ValueError("Remote ZIP exceeds archive policy.")
                    if shutil.disk_usage(folder).free < MIN_FREE + len(chunk):
                        raise ValueError("Insufficient download disk space.")
                    stream.write(chunk)
                    hasher.update(chunk)
            if hasher.hexdigest() != expected:
                raise ValueError("Downloaded artifact checksum mismatch.")
            try:
                # Linking publishes atomically and fails instead of replacing another writer's file.
                os.link(temporary, target)
            except FileExistsError:
                if digest(target) != expected:
                    raise ValueError("Staged artifact checksum mismatch.")
            return target
        finally:
            temporary.unlink(missing_ok=True)
    return store.read(key)


def verify_blob(store, key, expected):
    """Verify persisted artifact bytes with bounded memory use."""
    hasher = hashlib.sha256()
    if isinstance(store, LocalStore):
        with (store.root / "blobs" / key).open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                hasher.update(chunk)
    elif isinstance(store, AzureStore):
        for chunk in store.blobs.download_blob(key, max_concurrency=1).chunks():
            hasher.update(chunk)
    else:
        data = store.read(key)
        if isinstance(data, Path):
            with data.open("rb") as stream:
                for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                    hasher.update(chunk)
        else:
            hasher.update(data)
    if hasher.hexdigest() != expected:
        raise ValueError("Persisted source artifact checksum mismatch.")


def data_size(data):
    return data.stat().st_size if isinstance(data, Path) else len(data)


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()


class Conflict(ValueError):
    pass


class LocalStore:
    def __init__(self, root):
        self.root = Path(root).absolute()
        if os.name == "nt" and self.root.drive.endswith(":"):
            self.root = Path("\\\\?\\" + str(self.root))
        self.root.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("CREATE TABLE IF NOT EXISTS project (id TEXT PRIMARY KEY, body TEXT NOT NULL)")

    def connect(self):
        return sqlite3.connect(self.root / "projects.db", timeout=30)

    def list(self):
        with self.connect() as db:
            return [json.loads(row[0]) for row in db.execute("SELECT body FROM project")]

    def get(self, key):
        with self.connect() as db:
            row = db.execute("SELECT body FROM project WHERE id=?", (key,)).fetchone()
        if row is None:
            raise KeyError(key)
        return json.loads(row[0])

    def create(self, project):
        with self.connect() as db:
            db.execute("INSERT INTO project VALUES (?,?)", (project["id"], encode(project)))

    def edit(self, key, update):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT body FROM project WHERE id=?", (key,)).fetchone()
            if row is None:
                raise KeyError(key)
            old = json.loads(row[0])
            new = copy.deepcopy(old)
            update(new)
            if new != old:
                db.execute("UPDATE project SET body=? WHERE id=?", (encode(new), key))
            return new

    def put(self, key, data):
        path = self.root / "blobs" / key
        if path.exists():
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(uuid4().hex + ".tmp")
        tmp.touch(exist_ok=False)
        try:
            if isinstance(data, Path):
                shutil.copyfile(data, tmp)
            else:
                tmp.write_bytes(data)
            with self.connect() as db:
                db.execute("BEGIN IMMEDIATE")
                if not path.exists():
                    os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)

    def read(self, key):
        try:
            return (self.root / "blobs" / key).read_bytes()
        except FileNotFoundError as exc:
            raise KeyError(key) from exc

    def exists(self, key):
        return (self.root / "blobs" / key).is_file()


class AzureStore:
    def __init__(self):
        from azure.data.tables import TableClient
        from azure.storage.blob import ContainerClient
        account, = required("ARTIFACT_ACCOUNT")
        identity = credential()
        self.table = TableClient(f"https://{account}.table.core.windows.net", "projects", credential=identity)
        self.blobs = ContainerClient(f"https://{account}.blob.core.windows.net", "artifacts", credential=identity)

    def list(self):
        return [self.read_project(row) for row in self.table.query_entities("PartitionKey eq 'project'")]

    def entity(self, key):
        from azure.core.exceptions import ResourceNotFoundError
        try:
            return self.table.get_entity("project", key)
        except ResourceNotFoundError as exc:
            raise KeyError(key) from exc

    def read_project(self, row):
        return json.loads(self.read(row["State"]))

    def get(self, key):
        return self.read_project(self.entity(key))

    def record(self, value):
        data = encode(value)
        key = f'{value["id"]}/state/{digest(data)}.json'
        self.put(key, data)
        return {"PartitionKey": "project", "RowKey": value["id"], "State": key}

    def create(self, project):
        self.table.create_entity(self.record(project))

    def edit(self, key, update):
        from azure.core import MatchConditions
        from azure.core.exceptions import ResourceModifiedError
        for _ in range(8):
            row = self.entity(key)
            old = self.read_project(row)
            new = copy.deepcopy(old)
            update(new)
            if new == old:
                return new
            try:
                self.table.update_entity(self.record(new), etag=row.metadata["etag"],
                                         match_condition=MatchConditions.IfNotModified)
                return new
            except ResourceModifiedError:
                continue
        raise Conflict("Concurrent updates. Reload and try again.")

    def put(self, key, data):
        from azure.core.exceptions import ResourceExistsError
        try:
            if isinstance(data, Path):
                with data.open("rb") as stream:
                    self.blobs.upload_blob(key, stream)
            else:
                self.blobs.upload_blob(key, data)
        except ResourceExistsError:
            pass

    def read(self, key):
        from azure.core.exceptions import ResourceNotFoundError
        try:
            return self.blobs.download_blob(key).readall()
        except ResourceNotFoundError as exc:
            raise KeyError(key) from exc

    def exists(self, key):
        return self.blobs.get_blob_client(key).exists()


@lru_cache
def get_store():
    return AzureStore() if MODE == "azure" else LocalStore(DATA)
