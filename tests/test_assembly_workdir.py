from pathlib import Path

import pytest

from app import assembly


def test_package_workdir_is_retained_until_cleanup_for_a_new_run(monkeypatch):
    root = Path(__file__).resolve().parents[1]
    monkeypatch.setattr(assembly, "ROOT", root)
    with assembly._package_workdir("run-current", 2) as workdir:
        assert workdir.parent == root / ".runtime" / "package-work"
        assert workdir.is_dir()
        (workdir / "renderer-output.txt").write_text("temporary", encoding="utf-8")
    assert workdir.exists()

    with pytest.raises(RuntimeError, match="renderer failed"):
        with assembly._package_workdir("run-failed", 1) as failed_workdir:
            raise RuntimeError("renderer failed")
    assert failed_workdir.exists()

    assembly.cleanup_package_work({"run-current"})

    assert workdir.exists()
    assert not failed_workdir.exists()

    assembly.cleanup_package_work({"run-next"})
    assert not workdir.exists()
