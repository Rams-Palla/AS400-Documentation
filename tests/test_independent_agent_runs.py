import copy
import json

import pytest

from app import cli, workflow
from app.store import Conflict, encode


class Store:
    def __init__(self, project, blobs):
        self.project = project
        self.blobs = dict(blobs)

    def get(self, _project_id):
        return copy.deepcopy(self.project)

    def edit(self, _project_id, update):
        update(self.project)
        return copy.deepcopy(self.project)

    def read(self, key):
        return self.blobs[key]

    def put(self, key, value):
        self.blobs.setdefault(key, value)

    def exists(self, key):
        return key in self.blobs


def project_state(analysis=True):
    project_id, run_id = "project", "run"
    discovery = {"inventory": [], "facts": [], "edges": [], "archive_sha256": "source-hash",
                 "repository_manifest": {"inventory": []}}
    blobs = {"discovery-artifact": encode(discovery)}
    artifacts = {"discovery": {"key": "discovery-artifact"}}
    if analysis:
        upstream = {"metrics": {"validation": {"status": "PASSED"}}, "claims": [], "gaps": []}
        analysis_result = {"A1": upstream, "A2": upstream,
                           "completeness_gate": {"status": "PARTIAL"}}
        blobs["analysis-artifact"] = encode(analysis_result)
        artifacts["analysis"] = {"key": "analysis-artifact"}
    run = {"id": run_id, "source": {"sha256": "source-hash"}, "analysis_input": "facts-v1",
           "status": "awaiting_review", "artifacts": artifacts, "agent_reruns": [], "history": []}
    return {"id": project_id, "name": "Synthetic", "runs": [run], "releases": []}, blobs


def test_independent_agent_run_persists_result_without_replacing_workflow_artifacts(monkeypatch):
    project, blobs = project_state()
    store = Store(project, blobs)
    monkeypatch.setattr(workflow, "check_run_runtime", lambda _run: None)
    monkeypatch.setattr(workflow, "run_agent", lambda agent, *_args, **_kwargs: {
        "claims": [], "gaps": [], "metrics": {"agent": agent,
            "validation": {"status": "PASSED"}, "requests": 0}})

    outcome = workflow.run_agent_independently(store, "project", "A1", "Test an isolated rerun", "tester")

    assert outcome["status"] == "SUCCEEDED"
    assert store.project["runs"][0]["artifacts"]["analysis"]["key"] == "analysis-artifact"
    assert store.project["runs"][0]["agent_reruns"][0]["agent"] == "A1"
    trace = workflow.execution_trace(store, store.get("project"))
    assert trace["independent_agent_runs"][0]["status"] == "SUCCEEDED"


def test_independent_a3_requires_saved_a1_and_a2(monkeypatch):
    project, blobs = project_state(analysis=False)
    store = Store(project, blobs)
    monkeypatch.setattr(workflow, "check_run_runtime", lambda _run: None)
    monkeypatch.setattr(workflow, "run_agent", lambda *_args, **_kwargs: pytest.fail("A3 must be blocked"))

    with pytest.raises(Conflict, match="A3 requires completed A1 and A2"):
        workflow.run_agent_independently(store, "project", "A3", "Try without upstream", "tester")


def test_independent_a3_recomputes_graph_after_a1_override_before_gate(monkeypatch):
    project, blobs = project_state()
    discovery = json.loads(blobs["discovery-artifact"])
    discovery["inventory"] = [{"path": "MAIN", "kind": "RPGLE"}, {"path": "WORKER", "kind": "RPGLE"}]
    discovery["edges"] = [{"id": "E1", "path": "MAIN", "start": 2,
                           "category": "program call", "target": "WORKER",
                           "resolved": "WORKER", "resolution": "export candidate"}]
    blobs["discovery-artifact"] = encode(discovery)
    override = {"claims": [], "gaps": [], "dependencies": [{"id": "S1", "path": "MAIN", "start": 3,
                "category": "program call", "target": "INVENTED", "resolved": "WORKER",
                "resolution": "export candidate", "evidence": []}],
                "metrics": {"validation": {"status": "PASSED"}}}
    blobs["override-a1"] = encode(override)
    project["runs"][0]["agent_reruns"] = [{"agent": "A1", "status": "SUCCEEDED", "revision": None,
        "source_sha256": "source-hash", "artifact_ref": "override-a1", "id": "override"}]
    store = Store(project, blobs)
    monkeypatch.setattr(workflow, "check_run_runtime", lambda _run: None)
    seen = {}
    from app import agent_validation

    def gate(_discovery, analysis):
        seen["graph"] = analysis["dependency_graph"]
        return {"status": "COMPLETE"}

    def run_agent(agent, _discovery, prior, *_args, **_kwargs):
        seen["prior"] = prior
        return {"claims": [], "gaps": [], "metrics": {"validation": {"status": "PASSED"}}}

    monkeypatch.setattr(agent_validation, "completeness_gate", gate)
    monkeypatch.setattr(workflow, "run_agent", run_agent)
    workflow.run_agent_independently(store, "project", "A3", "Check override", "tester")
    assert seen["graph"]["summary"]["edges"] == 2
    assert seen["graph"]["reconciled_dependencies"]["A1"][0]["resolution"] == "unsupported binding"
    assert seen["prior"][0]["dependencies"][0]["resolved"] == ""


def test_agent_run_cli_requires_agent_and_reason():
    args = cli.parser().parse_args(["agent-run", "project", "--agent", "A2", "--reason", "isolated check"])

    assert args.command == "agent-run"
    assert args.agent == "A2"
    assert args.reason == "isolated check"
