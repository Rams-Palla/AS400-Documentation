"""Only registered private staging directories can be reclaimed."""
import json
import os
import re
import shutil
import stat
import time
from contextlib import contextmanager
from uuid import uuid4

from .config import RETENTION
from .intake import regular


SSH_REGISTRY = ".as400-ssh-work"


def log(root, **event):
    with (root / "cleanup.jsonl").open("a", encoding="utf8") as output:
        output.write(json.dumps(dict(event, time=time.time())) + "\n")


@contextmanager
def lease(stream):
    stream.seek(0)
    if os.name == "nt":
        import msvcrt
        msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl
        fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
    yield  # Closing the caller's handle releases the OS lock even after a crash.


def cleanup(root, *, dry_run=False, retention=RETENTION):
    events = []
    if not root.exists() or not regular(root.lstat()):
        return events
    for marker in root.glob("*.lease"):
        key = marker.stem
        if not re.fullmatch("[0-9a-f]{32}", key):
            continue
        header = (key + "\n").encode("ascii")
        try:
            info = marker.lstat()
        except FileNotFoundError:
            continue
        if not regular(info) or info.st_size < len(header):
            continue
        path = root / key
        event = {"staging_id": key}
        try:
            try:
                stream = marker.open("r+b")
            except FileNotFoundError:
                continue
            with stream, lease(stream):
                if stream.read(len(header)) != header:
                    continue
                event["run_id"] = stream.read().decode()
                if time.time() - os.fstat(stream.fileno()).st_mtime < retention:
                    event["outcome"] = "retained"
                elif dry_run:
                    event["outcome"] = "would_remove"
                else:
                    if path.exists():
                        if not regular(path.lstat()) or not path.is_dir():
                            raise ValueError("Unsafe staging target")
                        shutil.rmtree(path)
                    event["outcome"] = "removed"
            if event["outcome"] == "removed":
                marker.unlink(missing_ok=True)
        except (ValueError, OSError) as exc:
            event.update(outcome="active_or_locked" if isinstance(exc, (PermissionError, BlockingIOError))
                         else "failed", error=type(exc).__name__)
        events.append(event)
        if not dry_run:
            log(root, **event)
    return events


@contextmanager
def staging(data, retention=RETENTION, *, registry_root=None):
    root = data / "source-work" if registry_root is None else registry_root
    if registry_root is None:
        root.mkdir(parents=True, exist_ok=True)
    else:
        if root != data / SSH_REGISTRY:
            raise ValueError("Unsafe SSH staging registry")
        try:
            root.mkdir(mode=0o700)
        except FileExistsError:
            pass  # Validate the existing registry before cleanup.
    info = root.lstat()
    if not regular(info) or not stat.S_ISDIR(info.st_mode):
        raise ValueError("Unsafe staging folder")
    if registry_root is not None:
        if os.name == "posix" and (info.st_uid != os.geteuid() or info.st_mode & 0o022):
            raise ValueError("Unsafe SSH staging registry permissions")
        if info.st_dev != data.stat().st_dev or os.path.ismount(root):
            raise ValueError("SSH staging registry must be on the destination filesystem")
        audit = root / "cleanup.jsonl"
        if os.path.lexists(audit):
            info = audit.lstat()
            if not regular(info) or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ValueError("Unsafe SSH staging log")
    cleanup(root, retention=retention)
    key = uuid4().hex
    marker = root / (key + ".lease")
    path = root / key
    try:
        with marker.open("x+b") as stream, lease(stream):
            stream.write((key + "\n").encode("ascii"))
            stream.flush()
            path.mkdir(mode=0o700)
            log(root, staging_id=key, outcome="created")
            def bind(run_id):
                stream.write(run_id.encode())
                stream.flush()
                log(root, staging_id=key, run_id=run_id, outcome="bound")
            try:
                yield path, bind
            finally:
                marker.touch()
    finally:
        cleanup(root, retention=retention)
