"""Local run diagnostics. Only explicit counters and identifiers enter the log."""
import json
import math
import os
import sys
import time
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from threading import Lock
from uuid import uuid4

_context = ContextVar("run_log", default=None)
_lock = Lock()


def active():
    return _context.get() is not None


def _warn():
    try:
        print("as400: could not write run telemetry", file=sys.stderr)
    except (OSError, ValueError):
        pass


def _append(folder, name, line):
    with (folder / name).open("a", encoding="utf-8") as stream:
        stream.write(line + "\n")


def emit(event, **fields):
    if not active():
        return
    folder, labels = _context.get()
    row = {**labels, "timestamp": datetime.now(timezone.utc).isoformat(), "event": event, **fields}
    with _lock:
        try:
            line = json.dumps(row, allow_nan=False)
            folder.mkdir(parents=True, exist_ok=True)
            _append(folder, "application.log", line)
            if event == "usage":
                _append(folder, "token_usage.jsonl", line)
            if "duration_ms" in fields:
                _append(folder, "performance.log", line)
            if "error_type" in fields:
                _append(folder, "errors.log", line)
            if event == "checkpoint":
                line = json.dumps(_summarize(folder, row))
            if event not in {"http_request", "http_response"}:
                print(line, file=sys.stderr, flush=True)
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            _warn()


@contextmanager
def scope(store, task, agent=None):
    if not hasattr(store, "root"):
        yield
        return
    labels = {key: task[key] for key in ("project_id", "run_id", "revision", "phase", "attempt")}
    if agent:
        labels["agent"] = agent
    token = _context.set((store.root / "logs" / labels["run_id"], labels))
    try:
        yield
    finally:
        _context.reset(token)


@contextmanager
def span(name, **fields):
    start = time.monotonic()
    emit(name + "_started", **fields)
    try:
        yield
    except BaseException as exc:
        emit(name + "_failed", **fields, error_type=type(exc).__name__,
             duration_ms=round((time.monotonic() - start) * 1000))
        raise
    else:
        emit(name + "_completed", **fields, duration_ms=round((time.monotonic() - start) * 1000))


async def request_hook(request):
    request.extensions["as400_start"] = time.monotonic()
    attempt = request.headers.get("x-stainless-retry-count", "0")
    emit("http_request", retry=attempt != "0")


async def response_hook(response):
    status = response.status_code
    start = response.request.extensions.get("as400_start", time.monotonic())
    emit("http_response", status_code=status, duration_ms=round((time.monotonic() - start) * 1000),
         **({"error_type": "HTTPError"} if status >= 400 else {}))


def _cost(inputs, outputs):
    try:
        rates = [float(os.environ[f"FOUNDRY_{key}_USD_PER_M"]) for key in ("INPUT", "OUTPUT")]
        if all(math.isfinite(rate) and rate >= 0 for rate in rates):
            value = (inputs * rates[0] + outputs * rates[1]) / 1e6
            if math.isfinite(value):
                return round(value, 10)
    except (KeyError, ValueError):
        pass
    return None


async def model_response(agent, prompt, options, role, model, attempt):
    if not active():
        return await agent.run(prompt, options=options)
    folder, labels = _context.get()
    fields = dict(agent=role, model=model, call_id=uuid4().hex, validation_attempt=attempt + 1)
    token = _context.set((folder, {**labels, **fields}))
    try:
        with span("model", **fields):
            response = await agent.run(prompt, options=options)
            usage = response.usage_details or {}
            inputs = usage.get("input_token_count")
            outputs = usage.get("output_token_count")
            if inputs is not None and outputs is not None:
                emit("usage", input_tokens=inputs, output_tokens=outputs, total_tokens=inputs + outputs,
                     cached_tokens=usage.get("cache_read_input_token_count", usage.get("openai.cached_input_tokens")),
                     reasoning_tokens=usage.get("reasoning_output_token_count", usage.get("openai.reasoning_tokens")),
                     estimated_cost_usd=_cost(inputs, outputs))
            else:
                emit("usage_unavailable")
            return response
    finally:
        _context.reset(token)


def _counts():
    return dict(input_tokens=0, output_tokens=0, total_tokens=0, api_requests=0, http_retries=0,
                http_errors=0, validation_retries=0, model_attempts=0, model_failures=0,
                usage_reports=0, cached_tokens=None, reasoning_tokens=None, estimated_cost_usd=None)


def _add(counts, row):
    event = row["event"]
    if event == "usage":
        for key in ("input_tokens", "output_tokens", "total_tokens"):
            counts[key] += row[key]
        for key in ("cached_tokens", "reasoning_tokens"):
            if row.get(key) is not None:
                counts[key] = (counts[key] or 0) + row[key]
        cost = row["estimated_cost_usd"]
        if cost is None or (counts["usage_reports"] and counts["estimated_cost_usd"] is None):
            counts["estimated_cost_usd"] = None
        else:
            counts["estimated_cost_usd"] = round((counts["estimated_cost_usd"] or 0) + cost, 10)
        counts["usage_reports"] += 1
    elif event == "http_request":
        counts["api_requests"] += 1
        counts["http_retries"] += int(row["retry"])
    elif event == "http_response" and row["status_code"] >= 400:
        counts["http_errors"] += 1
    elif event == "model_started":
        counts["model_attempts"] += 1
        counts["validation_retries"] += int(row["validation_attempt"] > 1)
    elif event == "model_failed":
        counts["model_failures"] += 1


def _summarize(folder, checkpoint):
    # Rebuild from append-only events so resuming a checkpoint preserves prior usage.
    summary = {**checkpoint, "event": "run_summary", "agents": {}, "totals": _counts(),
               "phase_failures": 0, "phase_retries": 0, "processing_ms": 0}
    with (folder / "application.log").open(encoding="utf-8") as stream:
        for line in stream:
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if row["event"] == "checkpoint":
                summary["phase_failures"] += int("error_type" in row)
                summary["phase_retries"] += int(row["attempt"] > 1)
                summary["processing_ms"] += row["duration_ms"]
            _add(summary["totals"], row)
            if row.get("agent"):
                _add(summary["agents"].setdefault(row["agent"], _counts()), row)
    temp = folder / "run_summary.tmp"
    temp.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    temp.replace(folder / "run_summary.json")
    return summary
