"""Only registered private staging directories can be reclaimed."""
import json
import os
import re
import shutil
import time
from contextlib import contextmanager
from uuid import uuid4

from .config import RETENTION
from .intake import regular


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
        if not re.fullmatch("[0-9a-f]{32}", key) or not regular(marker.lstat()):
            continue
        path = root / key
        event = {"staging_id": key}
        try:
            with marker.open("r+b") as stream, lease(stream):
                if stream.read(33) != (key + "\n").encode():
                    continue
                event["run_id"] = stream.read().decode()
                if time.time() - marker.stat().st_mtime < retention:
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
def staging(data, retention=RETENTION):
    root = data / "source-work"
    root.mkdir(parents=True, exist_ok=True)
    if not regular(root.lstat()):
        raise ValueError("Unsafe staging folder")
    cleanup(root, retention=retention)
    key = uuid4().hex
    marker = root / (key + ".lease")
    path = root / key
    try:
        with marker.open("x+b") as stream, lease(stream):
            stream.write((key + "\n").encode())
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
