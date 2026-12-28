"""Local CLI diagnostics. Only pass operational metadata, never payloads or exception text."""
import sys
import time
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime
from threading import Event, Lock, Thread


_sink = ContextVar("progress_sink", default=None)
_lock = Lock()


_LABELS = {
    "phase_started": ("INFO", "Started"),
    "phase_completed": ("SUCCESS", "Completed"),
    "phase_failed": ("ERROR", "Phase failed"),
    "phase_heartbeat": ("RUNNING", "Still working"),
    "agent_started": ("RUNNING", "Agent started"),
    "agent_completed": ("SUCCESS", "Agent completed"),
    "checkpoint_reused": ("CACHE", "Reused checkpoint"),
    "request_started": ("RUNNING", "Request started"),
    "request_completed": ("SUCCESS", "Request completed"),
    "request_failed": ("ERROR", "Request failed"),
    "batch_cache_hit": ("CACHE", "Reused result"),
    "batch_split": ("INFO", "Split into smaller batches"),
    "rate_limit_wait": ("WAIT", "Token pacing"),
    "retry_scheduled": ("RETRY", "Retry scheduled"),
    "renderer_started": ("RUNNING", "Rendering"),
}


def write_event(stream, event, **fields):
    level, message = _LABELS.get(event, ("INFO", event.replace("_", " ")))
    if event == "status":
        message = fields["status"].replace("_", " ").capitalize()
        level = "ERROR" if fields.get("error_type") else "STATUS"
    parts = []
    if fields.get("agent"):
        parts.append(fields["agent"])
    if "batch" in fields:
        parts.append(f"Batch {fields['batch']}")
    parts.append(message)
    if event in {"phase_started", "status"}:
        parts.append(f"Revision {fields['revision']} | Attempt {fields['attempt']}")
    if event in {"phase_completed", "phase_failed", "phase_heartbeat"}:
        parts.append(f"{fields['elapsed_s']:g}s elapsed")
    if "duration_s" in fields:
        parts.append(f"{fields['duration_s']:g}s")
    if "delay_s" in fields:
        parts.append(f"{fields['delay_s']:g}s")
    if "project_cache_files" in fields:
        counts = "  ".join(f"{role}={count}" for role, count in fields["project_cache_files"].items())
        parts.append(f"Cached {counts}")
    for key in ("renderer", "error_type", "cause_type"):
        if fields.get(key):
            parts.append(fields[key])
    phase = fields["phase"].upper()
    with _lock:
        prefix = f"[{datetime.now():%H:%M:%S}] {f'[{level}]':9} {f'[{phase}]':15}"
        print(prefix, " | ".join(parts), file=stream, flush=True)


def report(event, **fields):
    sink = _sink.get()
    if sink:
        sink(event, **fields)


@contextmanager
def phase_log(task, interval=30):
    started = time.monotonic()
    done = Event()
    stream = sys.stderr

    def emit(event, **fields):
        try:
            write_event(stream, event, **task, elapsed_s=round(time.monotonic() - started, 2), **fields)
        except (OSError, ValueError):
            # A closed diagnostics stream must not fail a workflow step.
            pass

    def heartbeat():
        while not done.wait(interval):
            emit("phase_heartbeat")

    thread = Thread(target=heartbeat, daemon=True)
    emit("phase_started")
    thread.start()
    token = _sink.set(emit)
    try:
        yield
    finally:
        _sink.reset(token)
        done.set()
        thread.join()
