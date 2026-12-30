from pathlib import Path

from app import cli
from app.config import remote_source_settings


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
