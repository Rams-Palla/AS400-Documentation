import asyncio
import json
from tempfile import TemporaryDirectory
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app import run_log


def test_usage_retries_and_failure_redaction(monkeypatch, capsys):
    monkeypatch.setenv("FOUNDRY_INPUT_USD_PER_M", "1")
    monkeypatch.setenv("FOUNDRY_OUTPUT_USD_PER_M", "2")
    task = dict(project_id="project", run_id="run", phase="analysis", revision=1, attempt=1)
    response = SimpleNamespace(usage_details=dict(input_token_count=100, output_token_count=50,
                                                 cache_read_input_token_count=20, reasoning_output_token_count=5))
    agent = SimpleNamespace(run=AsyncMock(side_effect=[response, TimeoutError("secret")]))
    with TemporaryDirectory() as directory:
        store = SimpleNamespace(root=Path(directory))
        with run_log.scope(store, task):
            asyncio.run(run_log.model_response(agent, "secret", {}, "A1", "gpt-5-mini", 0))
            with pytest.raises(TimeoutError):
                asyncio.run(run_log.model_response(agent, "secret", {}, "A1", "gpt-5-mini", 1))
            run_log.emit("checkpoint", status="failed", duration_ms=20, error_type="TimeoutError")
        logs = store.root / "logs" / "run"
        summary = json.loads((logs / "run_summary.json").read_text())
        totals = summary["totals"]
        assert totals == summary["agents"]["A1"]
        assert totals["total_tokens"] == 150
        assert totals["cached_tokens"] == 20 and totals["reasoning_tokens"] == 5
        assert totals["estimated_cost_usd"] == 0.0002
        assert totals["validation_retries"] == totals["model_failures"] == 1
        assert summary["phase_failures"] == 1
        assert (logs / "errors.log").is_file()
        assert all("secret" not in path.read_text() for path in logs.iterdir())
        captured = capsys.readouterr()
        assert not captured.out and "secret" not in captured.err


def test_no_pricing(monkeypatch):
    monkeypatch.delenv("FOUNDRY_INPUT_USD_PER_M", raising=False)
    assert run_log._cost(10, 5) is None
