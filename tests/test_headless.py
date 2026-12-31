import json
import shutil
from argparse import Namespace
from pathlib import Path
from zipfile import ZipFile

import pytest

from app import cli, stage
from app.agents import TITLES, blueprint, contexts_for, run_agent
from app.discovery import discover, unpack
from app.intake import snapshot
from app.source_evidence import SourceEvidence
from app.store import LocalStore, digest
from app.workflow import add_source, new_project

BENCHMARK = Path(__file__).resolve().parent / "fixtures" / "AS400_CLMAPP_Synthetic_Source.zip"


def test_mapped_snapshot_preserves_members_and_remains_immutable(tmp_path):
    root = tmp_path / "staged"
    original = unpack(BENCHMARK.read_bytes())
    for relative, data in original.items():
        member = root / relative
        member.parent.mkdir(parents=True, exist_ok=True)
        member.write_bytes(data)
    mapped = snapshot(root)
    assert mapped[2] == "mapped folder"
    assert snapshot(BENCHMARK)[2] == "zip"
    assert unpack(mapped[1]) == original
    assert snapshot(root)[1] == mapped[1]
    (root / "CLMAPP/README.md").write_text("Changed staging file.", encoding="utf-8")
    assert digest(snapshot(root)[1]) != digest(mapped[1])
    assert len(discover(mapped[1])["inventory"]) == 102


def test_repeated_mapped_source_reuses_persistent_snapshot(tmp_path):
    root = tmp_path / "staged"
    root.mkdir()
    member = root / "README.md"
    member.write_bytes(b"Original source.\n")
    store = LocalStore(tmp_path / "store")
    project = new_project("Example", "Snapshot reuse", "tester")
    store.create(project)

    sources = []
    for _ in range(3):
        name, data, origin = snapshot(root)
        sources.append(add_source(store, project["id"], name, data, origin, "tester")["source"])

    assert len({source["sha256"] for source in sources}) == 1
    assert len({source["key"] for source in sources}) == 1
    source_dir = store.root / "blobs" / project["id"] / "sources"
    assert len(list(source_dir.glob("*.zip"))) == 1

    previous = store.read(sources[0]["key"])
    member.write_bytes(b"Updated source.\n")
    name, data, origin = snapshot(root)
    changed = add_source(store, project["id"], name, data, origin, "tester")["source"]

    assert changed["sha256"] != sources[0]["sha256"]
    assert changed["key"] != sources[0]["key"]
    assert len(list(source_dir.glob("*.zip"))) == 2
    assert store.read(sources[0]["key"]) == previous
    assert unpack(store.read(changed["key"]))["README.md"] == b"Updated source.\n"


def test_start_rejects_superseded_source_metadata_for_identical_bytes(tmp_path, monkeypatch):
    store = LocalStore(tmp_path / "store")
    project = new_project("Example", "Concurrent ingestion", "first")
    store.create(project)
    project_id = project["id"]
    args = Namespace(project=project_id, source=BENCHMARK, allow_partial=False)

    def interleave(store, project_id, name, data, origin, actor):
        first = add_source(store, project_id, name, data, origin, actor)
        second = add_source(store, project_id, "replacement.zip", data, origin, "second")
        assert first["source"]["key"] == second["source"]["key"]
        return first

    monkeypatch.setattr(cli, "add_source", interleave)
    with pytest.raises(cli.Conflict, match="source record was superseded"):
        cli.start(store, args, "first")

    saved = store.get(project_id)
    assert saved["runs"] == []
    replacement = saved["source"]
    assert (replacement["name"], replacement["uploaded_by"]) == ("replacement.zip", "second")
    started = cli.add_run(store, project_id, [], "second", expected_source=replacement)
    assert cli.current(started)["source"] == replacement


def test_contexts_group_dependencies_and_consolidate_a3_once():
    evidence = discover(BENCHMARK.read_bytes())
    contexts = list(contexts_for("A1", evidence, [], "", list(TITLES)))
    program = next(c for c in contexts if c.scope.endswith("/CLMNIGHT.CLLE"))
    assert any(e["path"] == program.scope for e in program.evidence)
    assert any(e["path"].endswith("/CLMIMPORT.SQLRPGLE") for e in program.evidence)
    prior = [run_agent(role, evidence, [], "") for role in ("A1", "A2")]
    consolidated, = contexts_for("A3", evidence, prior, "Check source inventory.", list(TITLES))
    assert consolidated.scope == "Consolidated application data points"
    assert len(consolidated.model_dump_json().encode()) < 75000
    assert {"programs", "database", "inventory"} <= {c["section"] for c in consolidated.claims}
    assert consolidated.gaps and consolidated.feedback


def test_direct_author_batches_keep_section_evidence_and_overview_context():
    discovery = discover(BENCHMARK.read_bytes())
    sections = blueprint("A3")[0]["sections"]
    analysis = [run_agent(role, discovery, [], "") for role in ("A1", "A2")]
    original, = contexts_for("A3", discovery, analysis, "", sections)
    batches = list(contexts_for("A3", discovery, analysis, "Check source inventory.", sections, "direct"))
    assert set(sections) == {batch.sections[0] for batch in batches}
    assert all(len(batch.sections) == 1 and len(batch.model_dump_json().encode()) < 9000 for batch in batches)
    assert all(batch.feedback == "Check source inventory." for batch in batches)
    assert all(set(claim["evidence"]) <= {fact["id"] for fact in batch.evidence}
               for batch in batches for claim in batch.claims)
    assert all(any(claim in batch.claims for batch in batches if batch.sections == [claim["section"]])
               for claim in original.claims)
    assert any(batch.sections == ["overview"] and batch.claims for batch in batches)
    assert any(batch.sections == ["architecture"] and batch.claims for batch in batches)


def test_direct_author_batches_all_findings_past_old_input_cutoff():
    discovery = {"inventory": [], "facts": [], "edges": [], "gaps": []}
    claims = [{"section": "programs", "text": f"Finding {number}: " + "description " * 50, "evidence": []}
              for number in range(150)]
    prior = [{"claims": claims, "gaps": []}]
    batches = contexts_for("A3", discovery, prior, "", ["programs"], "direct")
    assert [claim for batch in batches for claim in batch.claims] == claims


def test_published_maintenance_reference_keeps_source_round_trip_and_impact(tmp_path, monkeypatch, capsys):
    store = LocalStore(tmp_path / "store")
    monkeypatch.setattr(cli, "get_store", lambda: store)
    source = tmp_path / "maintenance.zip"
    with ZipFile(source, "w") as archive:
        archive.writestr("DEMO/QCLSRC/TOP.CLLE", "PGM\nCALL PGM(MIDDLE)\nMONMSG MSGID(CPF0000)\nENDPGM\n")
        archive.writestr("DEMO/QCLSRC/MIDDLE.CLLE", "PGM\nCALL PGM(ACCOUNT)\nENDPGM\n")
        archive.writestr("DEMO/QRPGLESRC/ACCOUNT.RPGLE",
                         "**free\ndcl-pi *n packed(7:0);\n  id char(12) const;\nend-pi;\nreturn 0;\n")
    assert cli.main(["run", str(source)]) == 0
    result = approve_source(capsys)
    project = result["project"]
    assert cli.main(["approve", project, "--accept-partial", "--revision", "1"]) == 0
    capsys.readouterr()
    assert cli.main(["publish", project]) == 0
    release = json.loads(capsys.readouterr().out)["releases"][0]
    output = tmp_path / "maintenance-release.zip"
    assert cli.main(["export", project, str(output)]) == 0
    with ZipFile(output) as archive:
        artifact = json.loads(archive.read("documentation.json"))
        assert len(artifact["sections"]) == 15 and artifact["quality"]["validated_links"] > 0
        reference = artifact["maintenance"]
        account = next(row for row in reference["members"] if row["member"] == "ACCOUNT")
        assert account["impact"] == ["DEMO/QCLSRC/MIDDLE.CLLE", "DEMO/QCLSRC/TOP.CLLE"]
        contract, = account["contracts"]
        assert contract["returns"] == "packed(7:0)"
        assert contract["parameters"] == [{"name": "ID", "type": "CHAR(12)", "line": 3,
                                            "passing": "Read-only reference", "direction": "Input"}]
        assert any(row["messages"] == ["CPF0000"] for row in reference["runbook"])
        site = json.loads(archive.read("site-model.json"))
        destination = next(row for row in site["files"] if row["path"] == account["path"])
        object_html = archive.read(destination["reference"]).decode()
        source_path = destination["source"]
        assert f'{source_path}#L3' in object_html
        source_html = archive.read(source_path).decode()
        assert f'{destination["reference"]}#{contract["symbol"]}' in source_html
        assert '<span class="syntax-token">dcl-pi</span>' in source_html
        assert archive.testzip() is None and artifact["source_sha256"] == result["source"]["sha256"]


def test_cli_review_handoff_and_version_gated_publication(tmp_path, monkeypatch, capsys):
    store = LocalStore(tmp_path / "store")
    monkeypatch.setattr(cli, "get_store", lambda: store)
    wait_run = cli.wait_run

    def verify_start_notice(active_store, project_id, timeout):
        notice = capsys.readouterr()
        assert not notice.out
        assert f"project {project_id}" in notice.err
        return wait_run(active_store, project_id, timeout)

    with monkeypatch.context() as start_only:
        start_only.setattr(cli, "wait_run", verify_start_notice)
        assert cli.main(["run", str(BENCHMARK), "--name", "Generic IBM i documentation"]) == 0
    first = approve_source(capsys)
    project = first["project"]
    assert first["status"] == "awaiting_review"
    (tmp_path / "review.txt").write_text("Review highlights.", encoding="utf-8")
    packet = tmp_path / "feedback.json"
    packet.write_text(json.dumps({"draft_revision": 1, "items": [
        {"section": "database", "lane": "engineering", "phase": "discovery",
         "comment": "Review the parser's cross-file DDS context.",
         "source_path": "CLMAPP/CLMDATA/QDDSSRC/CCLMPOL.LF", "source_line": 1,
         "attachments": ["review.txt"]},
        {"section": "overview", "lane": "agent", "comment": "Clarify the executive summary."}
    ]}), encoding="utf-8")
    assert cli.main(["feedback", project, str(packet)]) == 0
    review = json.loads(capsys.readouterr().out)["review_feedback"][0]
    item = review["items"][0]["id"]
    assert len(review["items"]) == 2
    assert cli.main(["approve", project, "--revision", "1"]) == 1
    assert "engineering feedback" in capsys.readouterr().err
    assert cli.main(["attachment", project, str(tmp_path / "download.txt"), item]) == 0
    capsys.readouterr()
    assert (tmp_path / "download.txt").read_text() == "Review highlights."
    assert cli.main(["address", project, item, "--change-ref", "Fixture change record"]) == 0
    capsys.readouterr()
    assert cli.main(["rerun", project, "--phase", "documentation", "--item", item]) == 1
    assert "required phase" in capsys.readouterr().err
    assert cli.main(["rerun", project, "--phase", "discovery", "--item", item]) == 0
    assert approve_source(capsys)["revision"] == 2
    assert cli.main(["approve", project, "--revision", "1"]) == 1
    capsys.readouterr()
    assert cli.main(["approve", project, "--accept-partial", "--revision", "2"]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "awaiting_publication"
    assert cli.main(["publish", project]) == 0
    released = json.loads(capsys.readouterr().out)
    assert released["status"] == "published" and released["revision"] == 2
    file = tmp_path / "release.zip"
    assert cli.main(["export", project, str(file)]) == 0
    with ZipFile(file) as archive:
        assert len(json.loads(archive.read("documentation.json"))["sections"]) == 15


def test_ssh_tar_handoff_uses_pinned_host_and_extracts_only_source_files(monkeypatch):
    import io
    import tarfile

    root = Path(__file__).parent / ".ssh-tar-test-work"
    shutil.rmtree(root, ignore_errors=True)
    root.mkdir()
    key = root / "test-key"
    hosts = root / "known_hosts"
    key.write_text("fixture")
    hosts.write_text("fixture")
    monkeypatch.setattr(stage.shutil, "which", lambda _: "ssh")

    class Workspace:
        def __enter__(self):
            return str(workspace)

        def __exit__(self, *_args):
            return False

    workspace = root / "ssh-workspace"
    workspace.mkdir()
    monkeypatch.setattr(stage, "TemporaryDirectory", lambda **_kwargs: Workspace())
    original_rename = Path.rename

    def deny_payload_rename(path, target):
        if path.name == "payload":
            raise PermissionError("simulated Windows temporary-folder ACL")
        return original_rename(path, target)

    monkeypatch.setattr(Path, "rename", deny_payload_rename)

    def transfer(command, cwd, stdout, **kwargs):
        assert command[0] == "ssh"
        assert "-p" in command and command[command.index("-p") + 1] == "22"
        assert "StrictHostKeyChecking=yes" in command
        assert "UserKnownHostsFile=pinned_hosts" in command
        assert command[-1].endswith("exec tar -C /exports/application -cf - .")
        data = b"**free\nreturn;\n"
        with tarfile.open(fileobj=stdout, mode="w") as archive:
            item = tarfile.TarInfo("PROGRAM.RPGLE")
            item.size = len(data)
            archive.addfile(item, io.BytesIO(data))

    from unittest.mock import MagicMock
    def popen(command, cwd, **kwargs):
        process = MagicMock()
        process.__enter__.return_value = process
        process.stdout = io.BytesIO()
        transfer(command, cwd, process.stdout)
        process.stdout.seek(0)
        process.wait.return_value = 0
        return process
    monkeypatch.setattr(stage.subprocess, "Popen", popen)
    try:
        target = stage.stage("fixture.example", "reader", 22, "/exports/application", root / "staged", key, hosts)
        assert snapshot(target)[2] == "mapped folder"
    finally:
        shutil.rmtree(root, ignore_errors=True)


def test_ssh_tar_extraction_rejects_parent_traversal():
    import io
    import tarfile

    root = Path(__file__).parent / ".ssh-tar-test-work"
    shutil.rmtree(root, ignore_errors=True)
    root.mkdir()
    archive_path = root / "unsafe.tar"
    with tarfile.open(archive_path, "w") as archive:
        item = tarfile.TarInfo("../escape.txt")
        item.size = 1
        archive.addfile(item, io.BytesIO(b"x"))

    try:
        with pytest.raises(ValueError, match="unsafe path"):
            stage._extract_source_tar(archive_path, root / "payload")
    finally:
        shutil.rmtree(root, ignore_errors=True)


def test_source_lookup_is_archive_scoped_and_verifies_member_hashes(tmp_path):
    archive = tmp_path / "lookup.zip"
    with ZipFile(archive, "w") as exported:
        exported.writestr("A/SHOW.RPGLE", "**free\n" + "c" * 2000 + "\nreturn;\n")
        exported.writestr("B/SHOW.RPGLE", "**free\nreturn;\n")
    data = archive.read_bytes()
    discovery = discover(data)
    sources = SourceEvidence(data, discovery)
    assert sources.read("SHOW", 1)["status"] == "ambiguous"
    assert sources.read("../outside.rpgle", 1)["status"] == "missing"
    assert sources.read("A/SHOW.RPGLE", 60)["status"] == "unavailable"
    record = sources.read("A/SHOW.RPGLE", 2)
    assert sources.resolve(record["id"]) == record and record["start"] == record["end"] == 2
    fragments = [span for span in sources.spans("A/SHOW.RPGLE") if span.get("column")]
    assert "".join(span["source"] for span in fragments) == "c" * 2000
    with pytest.raises(ValueError, match="archive does not match"):
        SourceEvidence(data + b"extra", discovery)
    for entry in discovery["inventory"]:
        if entry["path"] == "A/SHOW.RPGLE":
            entry["sha256"] = "0" * 64
    with pytest.raises(ValueError, match="member does not match"):
        SourceEvidence(data, discovery).spans("A/SHOW.RPGLE")


def approve_source(capsys):
    prepared = json.loads(capsys.readouterr().out)
    assert prepared["status"] == "awaiting_dox_review", prepared.get("error")
    assert cli.main(["approve", prepared["project"], "--accept-partial", "--revision", str(prepared["revision"])]) == 0
    return json.loads(capsys.readouterr().out)
