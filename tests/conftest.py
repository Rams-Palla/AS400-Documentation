"""Keep tests independent of deployment credentials and existing renderer work."""
import os

import pytest

os.environ["APP_MODE"] = "local"
os.environ["AGENT_RUNTIME"] = "deterministic"
os.environ["PYTHON_DOTENV_DISABLED"] = "1"


@pytest.fixture(autouse=True)
def isolate_renderer(monkeypatch, tmp_path):
    from app import assembly
    from app import cli
    monkeypatch.setattr(assembly, "PACKAGE_ROOT", tmp_path)
    monkeypatch.setattr(cli, "DATA", tmp_path / "data")
