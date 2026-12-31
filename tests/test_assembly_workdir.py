import pytest

from app import assembly


def test_package_workdir_is_retained_until_cleanup_for_a_new_run(monkeypatch):
    root = assembly.PACKAGE_ROOT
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


def test_cleanup_with_stale_active_run_ids_preserves_render_in_progress():
    with assembly._package_workdir("current", 1) as workdir:
        output = workdir / "documentation.dox"
        output.write_bytes(b"render in progress")
        assembly.cleanup_package_work({"previous"})
        assert output.read_bytes() == b"render in progress"


def test_concurrent_same_revision_access_preserves_workspace():
    with assembly._package_workdir("current", 1) as workdir:
        output = workdir / "documentation.dox"
        output.write_bytes(b"first render")
        with pytest.raises(RuntimeError, match="already in use"):
            with assembly._package_workdir("current", 1):
                pytest.fail("Concurrent render entered the active workspace")
        assert output.read_bytes() == b"first render"
        with assembly._package_workdir("current", 2) as other:
            assert other != workdir

    with assembly._package_workdir("current", 1) as replacement:
        assert replacement == workdir
        assert not output.exists()


def test_cleanup_removes_expired_inactive_workspace():
    with assembly._package_workdir("finished", 1) as workdir:
        (workdir / "documentation.dox").touch()
    # Workspaces retained by earlier versions have no lease marker yet.
    legacy = workdir.parent / "run-legacy-revision-1"
    legacy.mkdir()
    assembly.cleanup_package_work({"next"})
    assert not workdir.exists()
    assert not legacy.exists()
