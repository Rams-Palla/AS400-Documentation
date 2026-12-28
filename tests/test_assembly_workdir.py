from pathlib import Path

import pytest

from app import assembly


def test_package_workdir_is_project_local_and_removed_on_success_and_error(monkeypatch):
    root = Path(__file__).resolve().parents[1]
    monkeypatch.setattr(assembly, "ROOT", root)
    with assembly._package_workdir() as workdir:
        assert workdir.parent == root / ".runtime" / "package-work"
        assert workdir.is_dir()
        (workdir / "renderer-output.txt").write_text("temporary", encoding="utf-8")
    assert not workdir.exists()

    with pytest.raises(RuntimeError, match="renderer failed"):
        with assembly._package_workdir() as failed_workdir:
            raise RuntimeError("renderer failed")
    assert not failed_workdir.exists()
