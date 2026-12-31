import multiprocessing
import os
import tarfile
from contextlib import contextmanager
from functools import partial
from io import BytesIO
from pathlib import Path
from unittest.mock import MagicMock, Mock

import pytest

from app import cli
from app.config import remote_source_settings
from app import stage as stage_module
from app.staging_lifecycle import SSH_REGISTRY, cleanup, staging


def test_remote_source_settings_reads_legacy_sftp_configuration(monkeypatch):
    for name in ("HOST", "USER", "PORT", "REMOTE_PATH", "IDENTITY_FILE", "KNOWN_HOSTS"):
        monkeypatch.delenv(f"SOURCE_SSH_{name}", raising=False)
    monkeypatch.setenv("SOURCE_SFTP_HOST", "20.81.197.15")
    monkeypatch.setenv("SOURCE_SFTP_USER", "azureuser")
    monkeypatch.setenv("SOURCE_SFTP_PORT", "443")
    monkeypatch.setenv("SOURCE_SFTP_REMOTE_PATH", "/home/azureuser/AS400-Documentation/sourcefiles")
    monkeypatch.setenv("SOURCE_SFTP_IDENTITY_FILE", "C:/AS400/brandnew-AS400_key.pem")
    monkeypatch.setenv("SOURCE_SFTP_KNOWN_HOSTS", "C:/keys/known_hosts")

    settings = remote_source_settings()

    assert settings == {
        "host": "20.81.197.15", "user": "azureuser", "port": 443,
        "remote": "/home/azureuser/AS400-Documentation/sourcefiles",
        "identity": Path("C:/AS400/brandnew-AS400_key.pem"),
        "known_hosts": Path("C:/keys/known_hosts"),
    }


def test_remote_source_settings_prefers_ssh_names_and_keeps_legacy_aliases(monkeypatch):
    monkeypatch.setenv("SOURCE_SSH_HOST", "ssh.example")
    monkeypatch.setenv("SOURCE_SSH_USER", "operator")
    monkeypatch.setenv("SOURCE_SSH_PORT", "2222")
    monkeypatch.setenv("SOURCE_SSH_REMOTE_PATH", "/srv/export")
    monkeypatch.setenv("SOURCE_SSH_IDENTITY_FILE", "ssh-key")
    monkeypatch.setenv("SOURCE_SSH_KNOWN_HOSTS", "ssh-known-hosts")

    settings = remote_source_settings()

    assert settings["host"] == "ssh.example"
    assert settings["user"] == "operator"
    assert settings["port"] == 2222
    assert settings["remote"] == "/srv/export"


def test_run_remote_parser_accepts_review_parameters():
    args = cli.parser().parse_args([
        "run-remote", "--name", "Remote AS400", "--interactive", "--port", "8030",
    ])

    assert args.command == "run-remote"
    assert args.name == "Remote AS400"
    assert args.interactive is True
    assert args.port == 8030


def test_start_remote_stages_folder_then_invokes_normal_pipeline(monkeypatch):
    settings = {
        "host": "vm.example", "user": "operator", "port": 443,
        "remote": "/home/operator/sourcefiles", "identity": Path("identity.pem"),
        "known_hosts": Path("known_hosts"),
    }
    monkeypatch.setattr(cli, "remote_source_settings", lambda: settings)
    staged = {}

    class StagingContext:
        def __enter__(self):
            return "C:/safe/staging", lambda _: None

        def __exit__(self, *_args):
            return False

    monkeypatch.setattr(cli, "staging", lambda _data: StagingContext())

    def fake_stage(host, user, port, remote, destination, identity, known_hosts):
        staged.update(host=host, user=user, port=port, remote=remote, destination=destination,
                      identity=identity, known_hosts=known_hosts)
        return destination

    seen = {}

    def fake_start(store, args, actor):
        seen.update(source=args.source, actor=actor, exists=args.source.is_dir())
        return "started"

    monkeypatch.setattr("app.stage.stage", fake_stage)
    monkeypatch.setattr(cli, "start", fake_start)
    args = cli.parser().parse_args(["run-remote"])

    result = cli.start_remote(object(), args, "tester")

    assert result == "started"
    assert staged["port"] == 443
    assert staged["remote"] == "/home/operator/sourcefiles"
    assert seen["source"].name == "sourcefiles"
    assert seen["exists"] is False


@pytest.fixture
def workspaces(monkeypatch):
    paths = []

    @contextmanager
    def tracked(*args, **kwargs):
        with staging(*args, **kwargs) as (path, bind):
            paths.append(path)
            yield path, bind

    monkeypatch.setattr(stage_module, "staging", tracked)
    return paths


def publication_entries(parent):
    registry = parent / SSH_REGISTRY
    assert set(registry.iterdir()) == {registry / "cleanup.jsonl"}
    return set(parent.iterdir()) - {registry}


@pytest.mark.parametrize("retention", [0, 60], ids=["immediate", "retained"])
@pytest.mark.parametrize("scenario, error, message", [
    ("nonzero_exit", ValueError, r"SSH failed during remote tar or source path \(exit 1\)"),
    ("invalid_member", ValueError, "archive contains an unsafe path"),
    ("transfer_timeout", ValueError, "SSH transfer timed out"),
    ("keyboard_interrupt", KeyboardInterrupt, "interrupted SSH wait"),
], ids=["nonzero_exit", "invalid_member", "transfer_timeout", "keyboard_interrupt"])
def test_ssh_stage_failure(tmp_path, monkeypatch, retention, scenario, error, message):
    key = tmp_path / "identity"
    key.write_bytes(b"fixture")
    destination = tmp_path / "staged"
    registry = tmp_path / SSH_REGISTRY
    archive = BytesIO()
    with tarfile.open(fileobj=archive, mode="w") as tar:
        member = tarfile.TarInfo("PROGRAM.RPGLE")
        member.size = len(b"source")
        tar.addfile(member, BytesIO(b"source"))
        if scenario == "invalid_member":
            tar.addfile(tarfile.TarInfo("../escape"))
    archive.seek(0)

    process = MagicMock(stdout=archive, returncode=None)
    process.__enter__.return_value = process
    popen = Mock(return_value=process)
    timer = Mock()
    make_timer = Mock(return_value=timer)
    timer.is_alive.return_value = True

    def wait():
        if scenario == "keyboard_interrupt":
            raise KeyboardInterrupt("interrupted SSH wait")
        if scenario == "transfer_timeout":
            timer.is_alive.return_value = False
            _, expire = make_timer.call_args.args
            expire()
        else:
            process.returncode = 1
        return process.returncode

    def kill():
        assert process.returncode is None
        process.returncode = -1

    def check_partial_payload(*_exc):
        workspace = popen.call_args.kwargs["cwd"]
        assert (workspace / "payload" / "PROGRAM.RPGLE").read_bytes() == b"source"
        assert not (workspace / "escape").exists()
        return False

    process.wait.side_effect = wait
    process.kill.side_effect = kill
    process.poll.side_effect = lambda: process.returncode
    process.__exit__.side_effect = check_partial_payload
    monkeypatch.setattr(stage_module.subprocess, "Popen", popen)
    monkeypatch.setattr(stage_module, "Timer", make_timer)
    monkeypatch.setattr(stage_module.shutil, "which", lambda _name: "ssh")
    monkeypatch.setattr(stage_module, "staging", partial(staging, retention=retention))

    # Fix the lease's release time and advance only the lifecycle clock for expiry.
    released = 1_700_000_000
    clock = Mock()
    clock.time.return_value = released
    real_touch = Path.touch

    def touch(path, *args, **kwargs):
        real_touch(path, *args, **kwargs)
        if path.suffix == ".lease":
            os.utime(path, (released, released))

    monkeypatch.setattr("app.staging_lifecycle.time", clock)
    monkeypatch.setattr(Path, "touch", touch)
    with pytest.raises(error, match=message):
        stage_module.stage("host.example", "reader", 22, "/export", destination, key, key)

    make_timer.assert_called_once_with(stage_module.SSH_TIMEOUT, process.kill)
    timer.start.assert_called_once_with()
    timer.cancel.assert_called_once_with()
    if scenario == "nonzero_exit":
        process.kill.assert_not_called()
    else:
        process.kill.assert_called_once_with()
    assert archive.closed
    assert destination not in tmp_path.iterdir()
    if retention:
        workspace = popen.call_args.kwargs["cwd"]
        marker = workspace.with_suffix(".lease")
        assert set(registry.iterdir()) == {workspace, marker, registry / "cleanup.jsonl"}
        assert (workspace / "payload" / "PROGRAM.RPGLE").read_bytes() == b"source"
        clock.time.return_value = released + retention - 1
        assert [event["outcome"] for event in cleanup(registry, retention=retention)] == ["retained"]
        clock.time.return_value = released + retention
        assert [event["outcome"] for event in cleanup(registry, retention=retention)] == ["removed"]
    assert publication_entries(tmp_path) == {key}


def test_ssh_stage_renames_payload_without_copy_and_cleans_workspace(tmp_path, monkeypatch, workspaces):
    key = tmp_path / "identity"
    hosts = tmp_path / "known_hosts"
    key.write_text("key")
    hosts.write_text("host")
    monkeypatch.setattr(stage_module.shutil, "which", lambda _name: "ssh")

    def transfer(_args, _workspace, payload):
        (payload / "PROGRAM.RPGLE").write_text("**free\nreturn;\n")

    monkeypatch.setattr(stage_module, "_transfer", transfer)
    copytree_calls = []
    real_copytree = stage_module.shutil.copytree

    def copytree(*args, **kwargs):
        copytree_calls.append(args)
        return real_copytree(*args, **kwargs)

    monkeypatch.setattr(stage_module.shutil, "copytree", copytree)

    destination = tmp_path / "staged"
    result = stage_module.stage("host.example", "reader", 22, "/export", destination, key, hosts)

    assert result == destination
    assert (destination / "PROGRAM.RPGLE").read_text() == "**free\nreturn;\n"
    assert copytree_calls == []
    assert len(workspaces) == 1 and not workspaces[0].exists()


def test_ssh_stage_copytree_fallback_preserves_content_and_cleans_workspace(tmp_path, monkeypatch, workspaces):
    key = tmp_path / "identity"
    hosts = tmp_path / "known_hosts"
    key.write_text("key")
    hosts.write_text("host")
    monkeypatch.setattr(stage_module.shutil, "which", lambda _name: "ssh")

    def transfer(_args, _workspace, payload):
        nested = payload / "nested"
        nested.mkdir()
        (nested / "PROGRAM.RPGLE").write_bytes(b"**free\nreturn;\n")

    monkeypatch.setattr(stage_module, "_transfer", transfer)

    real_rename = Path.rename
    rename_attempts = []
    monkeypatch.setattr(stage_module, "platform", "win32")

    def deny_payload_rename(path, target):
        if path.name == "payload":
            rename_attempts.append((path, target))
            raise PermissionError("simulated Windows ACL")
        return real_rename(path, target)

    monkeypatch.setattr(Path, "rename", deny_payload_rename)
    copytree_calls = []
    real_copytree = stage_module.shutil.copytree

    def copytree(*args, **kwargs):
        source, target = args[:2]
        if Path(source).name == "payload":
            copytree_calls.append((Path(source), Path(target)))
        return real_copytree(*args, **kwargs)

    monkeypatch.setattr(stage_module.shutil, "copytree", copytree)
    destination = tmp_path / "staged"

    result = stage_module.stage("host.example", "reader", 22, "/export", destination, key, hosts)

    assert result == destination
    assert (destination / "nested").is_dir()
    assert (destination / "nested" / "PROGRAM.RPGLE").read_bytes() == b"**free\nreturn;\n"
    assert len(rename_attempts) == 1
    assert len(copytree_calls) == 1
    assert copytree_calls[0][0].name == "payload"
    assert copytree_calls[0][1] == workspaces[1]
    assert workspaces[1].parent == destination.parent / SSH_REGISTRY
    assert len(workspaces) == 2 and all(not path.exists() for path in workspaces)


def test_ssh_stage_partial_copy_cleans_up_and_retries(tmp_path, monkeypatch):
    key = tmp_path / "identity"
    key.write_bytes(b"fixture")
    destination = tmp_path / "staged"
    args = ("host.example", "reader", 22, "/export", destination, key, key)
    files = {"first": b"one", "second": b"two"}

    def transfer(_args, _workspace, payload):
        for name, content in files.items():
            (payload / name).write_bytes(content)

    real_rename = Path.rename

    def deny_payload_rename(source, target):
        if source.name == "payload":
            raise PermissionError("simulated Windows ACL")
        return real_rename(source, target)

    def partial_copy(source, target, **_kwargs):
        first = Path(target) / "first"
        first.parent.mkdir(exist_ok=True)
        first.write_bytes((source / "first").read_bytes())
        raise OSError("interrupted copy")

    monkeypatch.setattr(stage_module, "platform", "win32")
    monkeypatch.setattr(stage_module.shutil, "which", lambda _name: "ssh")
    monkeypatch.setattr(stage_module, "_transfer", transfer)
    monkeypatch.setattr(Path, "rename", deny_payload_rename)
    with monkeypatch.context() as failure:
        failure.setattr(stage_module.shutil, "copytree", partial_copy)
        with pytest.raises(OSError, match="interrupted copy"):
            stage_module.stage(*args)

    assert publication_entries(tmp_path) == {key}
    assert stage_module.stage(*args) == destination
    assert {p.name: p.read_bytes() for p in destination.iterdir()} == files
    assert publication_entries(tmp_path) == {key, destination}


@pytest.fixture
def publication_args(tmp_path, monkeypatch):
    key = tmp_path / "identity"
    key.write_bytes(b"fixture")

    def transfer(_args, _workspace, payload):
        (payload / "PROGRAM.RPGLE").write_bytes(b"source")

    monkeypatch.setattr(stage_module, "_transfer", transfer)
    monkeypatch.setattr(stage_module.shutil, "which", lambda _name: "ssh")
    return "host.example", "reader", 22, "/export", tmp_path / "staged", key, key


def test_ssh_stage_final_rename_failure_cleans_workspace(tmp_path, monkeypatch, publication_args):
    destination, key = publication_args[4:6]

    def fail_rename(source, target):
        assert target == destination
        if source.name == "payload":
            raise PermissionError("force fallback")
        assert (source / "PROGRAM.RPGLE").read_bytes() == b"source"
        assert not destination.exists()
        raise OSError("final rename failed")

    monkeypatch.setattr(stage_module, "platform", "win32")
    monkeypatch.setattr(Path, "rename", fail_rename)
    with pytest.raises(OSError, match="final rename failed"):
        stage_module.stage(*publication_args)
    assert publication_entries(tmp_path) == {key}


def test_ssh_stage_final_rename_preserves_concurrent_destination(tmp_path, monkeypatch, publication_args):
    destination, key = publication_args[4:6]
    native_platform = stage_module.platform
    real_copytree = stage_module.shutil.copytree
    real_rename = Path.rename
    competing_directory = None

    def deny_payload_rename(source, target):
        if source.name == "payload":
            raise PermissionError("force fallback")
        return real_rename(source, target)

    def copy_with_competing_destination(source, candidate, **kwargs):
        nonlocal competing_directory
        destination.mkdir()
        competing_directory = destination.stat()
        monkeypatch.setattr(stage_module, "platform", native_platform)
        return real_copytree(source, candidate, **kwargs)

    monkeypatch.setattr(stage_module, "platform", "win32")
    monkeypatch.setattr(Path, "rename", deny_payload_rename)
    monkeypatch.setattr(stage_module.shutil, "copytree", copy_with_competing_destination)
    with pytest.raises(FileExistsError):
        stage_module.stage(*publication_args)
    assert destination.stat().st_ino == competing_directory.st_ino
    assert list(destination.iterdir()) == []
    assert publication_entries(tmp_path) == {key, destination}


def _stage_until_killed(args, crash_point, connection):
    def pause(directory):
        (directory / "incomplete").write_bytes(b"partial")
        connection.send(directory)
        connection.recv()

    def transfer(_args, _workspace, payload):
        if crash_point == "transfer":
            pause(payload)
        (payload / "PROGRAM.RPGLE").write_bytes(b"source")

    def deny_rename(_source, _target):
        raise PermissionError("force fallback")

    def copytree(_source, candidate, **_kwargs):
        pause(candidate)

    with connection, pytest.MonkeyPatch.context() as patch:
        patch.setattr(stage_module.shutil, "which", lambda _name: "ssh")
        patch.setattr(stage_module, "_transfer", transfer)
        patch.setattr(stage_module, "platform", "win32")
        patch.setattr(Path, "rename", deny_rename)
        patch.setattr(stage_module.shutil, "copytree", copytree)
        stage_module.stage(*args)


@pytest.mark.parametrize("crash_point, count", [("transfer", 1), ("fallback-copy", 2)])
def test_ssh_stage_recovers_after_process_kill(tmp_path, monkeypatch, publication_args, crash_point, count):
    destination = publication_args[4]
    registry = tmp_path / SSH_REGISTRY
    registry.mkdir(mode=0o700)
    protected = [tmp_path / ".as400-stage-unrelated", tmp_path / "existing", registry / ("f" * 32)]
    for directory in protected:
        directory.mkdir()
        (directory / "keep").write_bytes(b"original")

    ctx = multiprocessing.get_context("spawn")
    parent, child = ctx.Pipe()
    process = ctx.Process(target=_stage_until_killed, args=(publication_args, crash_point, child))
    process.start()
    child.close()
    try:
        assert parent.poll(30), "stage did not reach the crash point"
        partial_dir = parent.recv()
        markers = set(registry.glob("*.lease"))
        work = {marker.with_suffix("") for marker in markers}
        assert len(work) == count
        assert (partial_dir.parent if crash_point == "transfer" else partial_dir) in work
        events = cleanup(registry, retention=0)
        assert {(e["staging_id"], e["outcome"]) for e in events} == {
            (path.name, "active_or_locked") for path in work
        }
        assert all(path.exists() for path in work | markers)
        assert (partial_dir / "incomplete").read_bytes() == b"partial"
    finally:
        process.kill()
        process.join(10)
        parent.close()
    assert process.exitcode not in (None, 0)
    assert not destination.exists()
    assert all(path.exists() for path in work | markers)

    def retry_transfer(_args, _workspace, payload):
        assert all(not path.exists() for path in work | markers)
        (payload / "complete").write_bytes(b"complete")

    monkeypatch.setattr(stage_module, "staging", partial(staging, retention=0))
    monkeypatch.setattr(stage_module, "_transfer", retry_transfer)
    assert stage_module.stage(*publication_args) == destination
    assert {p.name: p.read_bytes() for p in destination.iterdir()} == {"complete": b"complete"}
    assert set(registry.iterdir()) == {registry / "cleanup.jsonl", protected[-1]}
    for directory in protected:
        assert (directory / "keep").read_bytes() == b"original"


def test_ssh_stage_rejects_registry_collision(tmp_path, publication_args):
    registry = tmp_path / SSH_REGISTRY
    host, user, port, remote, destination, key, hosts = publication_args
    with pytest.raises(ValueError, match="registry"):
        stage_module.stage(host, user, port, remote, registry, key, hosts)
    assert not registry.exists()
    registry.write_bytes(b"existing")
    with pytest.raises(ValueError, match="Unsafe staging folder"):
        stage_module.stage(*publication_args)
    assert registry.read_bytes() == b"existing"
    assert not destination.exists()


def test_start_remote_creates_one_internal_zip_snapshot(tmp_path, monkeypatch):
    settings = {
        "host": "host.example", "user": "reader", "port": 22,
        "remote": "/exports/sourcefiles", "identity": Path("identity"),
        "known_hosts": Path("known_hosts"),
    }
    monkeypatch.setattr(cli, "remote_source_settings", lambda: settings)
    stage_calls = []

    def fake_stage(_host, _user, _port, _remote, destination, _identity, _known_hosts):
        stage_calls.append(Path(destination))
        Path(destination).mkdir()
        (Path(destination) / "PROGRAM.RPGLE").write_text("source")
        return destination

    monkeypatch.setattr("app.stage.stage", fake_stage)
    workspaces = iter([tmp_path / "remote-stage", tmp_path / "run-stage"])

    class StagingContext:
        def __init__(self, path):
            self.path = path

        def __enter__(self):
            self.path.mkdir()
            return self.path, lambda _run_id: None

        def __exit__(self, *_args):
            return False

    monkeypatch.setattr(cli, "staging", lambda _data: StagingContext(next(workspaces)))
    snapshots = []

    def snapshot(source, workspace):
        snapshots.append((Path(source), Path(workspace)))
        return "sourcefiles.zip", b"zip-bytes", "mapped folder"

    monkeypatch.setattr(cli, "snapshot", snapshot)
    monkeypatch.setattr(cli, "DATA", tmp_path / "data")
    monkeypatch.setattr(cli, "add_source", lambda *_args, **_kwargs:
                        {"source": {"sha256": "source-hash"}})
    monkeypatch.setattr(cli, "add_run", lambda *_args, **_kwargs: {"id": "project"})
    monkeypatch.setattr(cli, "current", lambda _project: {"id": "run-1", "status": "queued"})
    monkeypatch.setattr(cli, "dispatch", lambda *_args: None)
    monkeypatch.setattr(cli, "wait_run", lambda *_args: "finished")
    monkeypatch.setattr(cli, "cleanup_package_work", lambda _active: None, raising=False)
    monkeypatch.setattr("app.assembly.cleanup_package_work", lambda _active: None)
    store = type("Store", (), {"list": lambda _self: []})()
    args = type("Args", (), {"project": "existing", "allow_partial": False, "timeout": 1,
                             "bind_remote": lambda _run_id: None})()

    result = cli.start_remote(store, args, "tester")

    assert result == "finished"
    assert len(stage_calls) == 1
    assert len(snapshots) == 1
    assert snapshots[0][0] == stage_calls[0]
def test_remote_root_exclusions(monkeypatch):
    import pytest
    from app.stage import remote_tar_command

    monkeypatch.delenv("SOURCE_SSH_EXCLUDE_ROOT", raising=False)
    assert "--exclude" not in remote_tar_command("/export")
    monkeypatch.setenv("SOURCE_SSH_EXCLUDE_ROOT", '[".venv","old *.zip"]')
    command = remote_tar_command("/export")
    assert "--exclude=./.venv" in command and "--exclude='./old *.zip'" in command
    for invalid in ("oops", "null", '["../outside"]', "[1]"):
        monkeypatch.setenv("SOURCE_SSH_EXCLUDE_ROOT", invalid)
        with pytest.raises(ValueError, match="SOURCE_SSH_EXCLUDE_ROOT"):
            remote_tar_command("/export")
