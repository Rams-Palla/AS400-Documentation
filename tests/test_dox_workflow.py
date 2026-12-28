import io
import shutil
from pathlib import Path
from zipfile import ZipFile

from app.store import LocalStore, digest
from app.workflow import add_run, add_source, command, commit, current, new_project, start_step


def test_dox_approval_resumes_assembly_before_final_html_review():
    root = Path(__file__).parent / ".dox-workflow-test"
    shutil.rmtree(root, ignore_errors=True)
    archive = io.BytesIO()
    with ZipFile(archive, "w") as source:
        source.writestr("APP.RPGLE", "      dcl-s x char(1);\n")
    store = LocalStore(root)
    project = new_project("Doxygen approval", "", "test")
    store.create(project)
    add_source(store, project["id"], "source.zip", archive.getvalue(), "test", "test")
    run = current(add_run(store, project["id"], [], "test"))
    run_id = run["id"]

    def at_first_assembly(p):
        run = current(p)
        run.update(phase=5, revision=1, attempt=1, status="running")

    store.edit(project["id"], at_first_assembly)
    task = {"project_id": project["id"], "run_id": run_id, "phase": "assembly", "revision": 1, "attempt": 1}
    review_key = f'{project["id"]}/{run_id}/v1/1/documentation.dox'
    commit(store, task, output={"key": "artifact", "bundle": None,
                                "runtime": {"dox_review": {"key": review_key, "sha256": "prepared",
                                                           "path": "documentation.dox", "doxygen_executed": False}},
                                "quality": {}, "duration_ms": 1})
    assert current(store.get(project["id"]))["status"] == "awaiting_dox_review"

    approved = b"/**\n@mainpage Reviewed\n*/\n"
    approved_sha = digest(approved)
    approved_key = f'{project["id"]}/{run_id}/v1/dox-approved/{approved_sha}.dox'
    store.put(approved_key, approved)
    command(store, project["id"], run_id, "approve", None, "", "sme", 1, "assembly", "approve-dox",
            dox_key=approved_key, dox_sha256=approved_sha)
    run = current(store.get(project["id"]))
    assert run["status"] == "queued" and run["phase"] == 5
    assert run["dox_approval"]["sha256"] == approved_sha

    task = start_step(store, project["id"], run_id)
    assert task["stage"] == "dox-approved"
    commit(store, task, output={"key": "artifact-rendered", "bundle": "bundle-key",
                                "runtime": {"dox_review": {"approved_sha256": approved_sha,
                                                           "doxygen_executed": True}},
                                "quality": {}, "duration_ms": 1})
    assert current(store.get(project["id"]))["status"] == "awaiting_review"
    shutil.rmtree(root, ignore_errors=True)
