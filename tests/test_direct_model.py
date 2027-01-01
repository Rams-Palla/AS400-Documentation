import asyncio
import json
import io
import os
import time
from pathlib import Path
from zipfile import ZipFile

import pytest

from app import agents, cli, direct, rework, workflow
from app.agent_runner import alias_request_evidence, restore_evidence_ids
from app.agent_runner import scoped_author_contract
from pydantic import ValidationError
from app.discovery import discover
from app.source_evidence import SourceEvidence
from app.store import LocalStore, digest


@pytest.fixture
def incomplete_responses():
    return {}


@pytest.fixture
def model_wire(monkeypatch, incomplete_responses):
    openai = pytest.importorskip("openai")
    pytest.importorskip("agent_framework.openai")
    from azure.core.credentials import AccessToken
    from httpx2 import AsyncClient, MockTransport, Response

    monkeypatch.setenv("AZURE_OPENAI_ENDPOINT", "https://example.services.ai.azure.com/openai/v1/responses")
    monkeypatch.setenv("AZURE_OPENAI_DEPLOYMENT", "gpt-5-mini")
    monkeypatch.delenv("AZURE_OPENAI_RESOURCE_ID", raising=False)
    monkeypatch.setenv("FOUNDRY_TPM_PER_LANE", "1000000000")
    monkeypatch.delenv("AZURE_OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("API_KEY", raising=False)
    for module in (agents, cli, rework, workflow):
        monkeypatch.setattr(module, "AGENT_RUNTIME", "direct")
    called = []
    real_client = openai.AsyncOpenAI

    class Identity:
        def get_token(self, scope):
            assert scope == direct.SCOPE
            return AccessToken("fixture-access-token", int(time.time()) + 900)

        def close(self):
            pass

    def send(request):
        assert request.method == "POST"
        assert str(request.url) == "https://example.services.ai.azure.com/openai/v1/responses"
        expected = "fixture-resource-key" if os.getenv("AZURE_OPENAI_API_KEY") else "fixture-access-token"
        if request.headers.get("authorization") != f"Bearer {expected}":
            pytest.fail("Mock Azure request used unexpected credentials")
        payload = json.loads(request.content)
        assert payload["store"] is False
        assert "max_output_tokens" not in payload
        assert payload["truncation"] == "disabled"
        response_format = payload["text"]["format"]
        assert response_format["type"] == "json_schema"
        schema = response_format["schema"]["properties"]
        if "phase" in schema:
            output = {"phase": "discovery", "reason": "Verify the inventory."}
        elif "operations" in schema:
            assert payload["model"] == "gpt-5-mini"
            assert not payload.get("tools")
            output = {"modules": [], "operations": [], "components": []}
        else:
            assert payload["model"] == "gpt-5-mini"
            assert payload["tools"][0]["name"] == "lookup_evidence"
            output = {"claims": [], "gaps": []}
            if "dependencies" in schema:
                output["dependencies"] = []
                assert "read_source" in {tool["name"] for tool in payload["tools"]}
        messages = [part["text"] for message in payload["input"] if message.get("role") == "user"
                    for part in message["content"] if part.get("type") == "input_text"]
        context = json.loads(messages[0].split("\nReturn one concise")[0])
        if "operations" in schema:
            for hint in context["static_hints"]:
                if hint.get("path") == "DEMO/INQUIRY.RPGLE":
                    output["modules"].append({"name": "Account inquiry", "purpose": "Review an account", "domain": None})
                    output["operations"].append({"module": "Account inquiry", "name": "Look up account",
                        "purpose": "Handle an account selection", "trigger": "The user selects an account",
                        "outcome": "Blank account selection exits", "dispatch": [], "supporting": [],
                        "implementation": [{"member": hint["member"], "start": 2, "end": 4,
                                            "responsibility": "Test the account selection"}]})
        if context.get("scope") == "DEMO/INQUIRY.RPGLE" and "dependencies" in schema and "programs" in context["sections"]:
            evidence, = context["evidence"]
            for section, heading in (("programs", "Load account details"), ("rules", "Reject empty selection")):
                output["claims"].append({"section": section, "text": "The inquiry returns when the account is blank.",
                                         "feature": "Account inquiry", "heading": heading, "certainty": "observed",
                                         "evidence": [evidence["id"]]})
        if context.get("scope", "").startswith(("Application-level documentation", "Member authoring:")) and "claims" in schema:
            assert "Business module documentation contract" in str(payload)
            for entry in context["claims"]:
                if entry.get("heading") in {"Load account details", "Reject empty selection"} and entry["section"] in context["sections"]:
                    claim = {k: entry[k] for k in ("section", "text", "heading", "evidence")}
                    claim.update(feature="Account inquiry", certainty="observed",
                                 detail={"kind": "business policy", "capability_type": "business"})
                    if context["feedback"]:
                        claim["text"] = "A blank account selection ends the inquiry before processing."
                    output["claims"].append(claim)
        tool_request = False
        if "dependencies" in schema and context["scope"] == "DEMO/NOHINT.MBR":
            evidence, = context["evidence"]
            assert "chosenPgm = 'MISSINGPGM';" in evidence["source"] and not context["static_hints"]
            if "dependencies" in context["sections"]:
                output["dependencies"].append({"target": "MISSINGPGM", "category": "program call",
                                               "target_path": None, "certainty": "unresolved",
                                               "evidence": [evidence["id"]]})
            else:
                output["claims"].append({"section": "rules", "text": "The member sets a target value.",
                                         "certainty": "observed", "evidence": [evidence["id"]]})
        if "dependencies" in schema and context["scope"] == "DEMO/TOOLMAIN.MBR" and "dependencies" in context["sections"]:
            evidence, = context["evidence"]
            tool_results = [item for item in payload["input"] if item.get("type") == "function_call_output"]
            if tool_results:
                related = json.loads(tool_results[0]["output"])
                assert related["source"] == "**free\nreturn;"
                output["dependencies"].append({"target": "TARGET", "category": "program call",
                                               "target_path": related["path"], "certainty": "observed",
                                               "evidence": [evidence["id"], related["id"]]})
            else:
                tool_request = True
        if "dependencies" in schema and context.get("scope") == "DEMO/DEPTEST.CLLE":
            evidence = next(ref for ref in context["evidence"] if ref["path"] == context["scope"])
            assert any(ref["path"] == "DEMO/WORKER.RPGLE" for ref in context["evidence"])
            output["dependencies"] = [
                {"target": "WORKER", "category": "program call", "target_path": "DEMO/WORKER.RPGLE",
                 "certainty": "observed", "evidence": [evidence["id"]], "start": 2},
                {"target": "INVENTED", "category": "program call", "target_path": "DEMO/WORKER.RPGLE",
                 "certainty": "observed", "evidence": [evidence["id"]], "start": 3},
            ]
        called.append(payload["model"])
        incomplete = incomplete_responses.get(len(called))
        result = {
            "id": f"resp_{len(called)}", "object": "response", "created_at": 1775000001,
            "model": payload["model"], "status": "completed",
            "output": [{"id": "msg_1", "type": "message", "status": "completed", "role": "assistant",
                        "content": [{"type": "output_text", "text": json.dumps(output), "annotations": []}]}],
            "usage": {"input_tokens": 32, "output_tokens": 19, "total_tokens": 51,
                      "input_tokens_details": {"cached_tokens": 0}, "output_tokens_details": {"reasoning_tokens": 0}},
        }
        if incomplete:
            result["status"] = "incomplete"
            result["incomplete_details"] = {"reason": "max_output_tokens"}
            if incomplete == "invalid":
                result["output"][0]["content"][0]["text"] = '{"claims": [{"text": "partial source content'
        if tool_request:
            result["output"] = [{"type": "function_call", "id": "fc_read", "call_id": "call_read",
                                 "name": "read_source", "arguments": '{"member":"TARGET","line":1}',
                                 "status": "completed"}]
        return Response(200, json=result)

    monkeypatch.setattr(direct, "credential", Identity)
    monkeypatch.setattr(openai, "DefaultAsyncHttpxClient",
                        lambda **kwargs: AsyncClient(transport=MockTransport(send), **kwargs))

    def model_client(**kwargs):
        if "http_client" not in kwargs:
            kwargs["http_client"] = AsyncClient(transport=MockTransport(send))
        return real_client(**kwargs)

    monkeypatch.setattr(openai, "AsyncOpenAI", model_client)
    return called


def test_stubbed_direct_dependency_coordinates_reject_invented_target(model_wire):
    source = io.BytesIO()
    with ZipFile(source, "w") as archive:
        archive.writestr("DEMO/DEPTEST.CLLE", "PGM\nCALL PGM(WORKER)\nCALL PGM(WORKER)\nENDPGM\n")
        archive.writestr("DEMO/WORKER.RPGLE", "**free\nreturn;\n")
    data = source.getvalue()
    discovery = discover(data)
    snapshot = SourceEvidence(data, discovery)
    contexts = agents.source_contexts(discovery, snapshot, "", agents.blueprint("A1")[0]["sections"], "A1")
    output, _, _ = asyncio.run(agents.remote_analysis("A1", contexts, sources=snapshot))
    findings, rejected = agents.collect_dependencies(output, snapshot, discovery, with_diagnostics=True)
    supported, = [row for row in findings if row["target"] == "WORKER"]
    invented, = [row for row in rejected if row["target"] == "INVENTED"]
    assert (supported["start"], supported["resolved"]) == (2, "DEMO/WORKER.RPGLE")
    assert invented["resolved"] == "" and invented["resolution"] == "unsupported binding"
    assert model_wire and set(model_wire) == {"gpt-5-mini"}


def test_request_local_evidence_ids_restore_citations_without_rewriting_source():
    original = 'S' + 'e' * 32 + '-1'
    request = agents.AgentContext(evidence=[{'id': original, 'source': original}],
                                  claims=[{'id': 'C1', 'evidence': [original], 'text': original}],
                                  feedback='', sections=['programs'])
    context, mapping = alias_request_evidence(request)
    short = context.evidence[0]['id']
    assert short != original and len(short) < 10
    assert context.evidence[0]['source'] == context.claims[0]['text'] == original
    assert context.claims[0]['evidence'] == [short]
    value = {'claims': [{'evidence': [short, 'invented'], 'detail': {'evidence_locations': [{'evidence_id': short}]}}]}
    restored = restore_evidence_ids(value, mapping)
    assert restored['claims'][0]['evidence'] == [original, 'invented']
    assert restored['claims'][0]['detail']['evidence_locations'][0]['evidence_id'] == original


def test_authoring_retries_when_every_model_citation_is_invalid(model_wire, monkeypatch):
    attempts = []

    async def model(agent, payload, **kwargs):
        attempts.append(payload)
        evidence = 'bad-id' if len(attempts) == 1 else payload['evidence'][0]['id']
        return direct.InvocationResult(role='A3', model='gpt-5-mini', input_tokens=10, output_tokens=5,
            data={'claims': [{'section': 'programs', 'text': 'The fixture returns.', 'evidence': [evidence]}], 'gaps': []})

    monkeypatch.setattr(direct.DirectAgent, 'invoke', model)
    ctx = agents.AgentContext(evidence=[{'id': 'true-id', 'path': 'source'}], claims=[], feedback='', sections=['programs'])
    responses, metrics, _ = asyncio.run(agents.remote_analysis('A3', [ctx]))
    assert len(attempts) == 2 and len(responses) == 1
    assert responses[0]['claims'][0]['evidence'] == ['true-id']
    assert metrics['requests'] == 2 and metrics['input_tokens'] == 20 and metrics['scope_retries'] == 1


def test_application_synthesis_schema_requires_requested_section_and_allowed_citations():
    schema = scoped_author_contract(('overview',), ('R1', 'R2'))
    finding = {'section': 'programs', 'text': 'Supported overview observation.', 'certainty': 'observed',
               'evidence': ['R1']}
    with pytest.raises(ValidationError):
        schema.model_validate({'claims': [finding], 'gaps': []})
    finding['section'] = 'overview'
    with pytest.raises(ValidationError):
        schema.model_validate({'claims': [{**finding, 'evidence': ['R3']}], 'gaps': []})
    assert schema.model_validate({'claims': [finding], 'gaps': []}).claims[0].section == 'overview'


def test_rejects_a_different_primary_deployment(model_wire, monkeypatch, capsys):
    monkeypatch.setenv("AZURE_OPENAI_DEPLOYMENT", "gpt-5.1")
    assert cli.main(["check-model"]) == 1
    assert model_wire == []
    assert "is gpt-5-mini." in capsys.readouterr().err


def test_evidence_phase_uses_no_model_calls(model_wire, monkeypatch, tmp_path, capsys):
    store = LocalStore(tmp_path / "store")
    monkeypatch.setattr(cli, "get_store", lambda: store)
    archive = tmp_path / "sample.zip"
    with ZipFile(archive, "w") as z:
        z.writestr("DEMO/INQUIRY.RPGLE", "**free\nif account = *blanks;\n return;\nendif;")
    assert cli.main(["run", str(archive)]) == 0
    state = approve_source(capsys)
    assert state["status"] == "awaiting_review"
    before = list(model_wire)
    assert cli.main(["rerun", state["project"], "--phase", "evidence"]) == 0
    rerun = json.loads(capsys.readouterr().out)
    assert rerun["artifacts"]["evidence"]["runtime"]["requests"] == 0
    assert model_wire == before


def test_interactive_review_revises_only_selected_section_and_publishes(model_wire, monkeypatch, tmp_path, capsys):
    store = LocalStore(tmp_path / "store")
    monkeypatch.setattr(cli, "get_store", lambda: store)
    choices = iter(["approve", "reject", "Clarify the rule outcome.", "revise rules", "Clarify the rule outcome.",
                    "approve", "approve-partial", "proceed"])
    monkeypatch.setattr("builtins.input", lambda _: next(choices))
    source = tmp_path / "input.zip"
    with ZipFile(source, "w") as archive:
        archive.writestr("DEMO/INQUIRY.RPGLE", "**free\nif account = *blanks;\n  return;\nendif;\n")
    assert cli.main(["run", str(source), "--interactive"]) == 0
    result = json.loads("{" + capsys.readouterr().out.split("{", 1)[1])
    assert (result["status"], result["revision"]) == ("published", 2)
    assert {"record_rejection", "rerun", "approve", "publish"} <= {entry["action"] for entry in result["history"]}
    original_run = workflow.current(store.get(result["project"]))
    drafts = [row for row in original_run["versions"] if row["phase"] == "assembly" and row.get("bundle")]
    before, after = [json.loads(ZipFile(io.BytesIO(store.read(row["bundle"]))).read("documentation.json")) for row in drafts]
    first = {section["id"]: section["claims"] for section in before["sections"]}
    second = {section["id"]: section["claims"] for section in after["sections"]}
    assert first["programs"] == second["programs"]
    assert first["rules"] != second["rules"]
    with ZipFile(io.BytesIO(store.read(result["releases"][0]["bundle"]))) as archive:
        site = json.loads(archive.read("site-model.json"))
        module, = site["modules"]
        html = archive.read(module["page"]).decode()
        assert "Functional Documentation" in html and "Technical Documentation" in html
        assert "Reject empty selection" in html and "A blank account selection" in html
        sources = [row["source"] for row in site["files"] if row["source"]]
        assert len(sources) == 1 and b'id="L3"' in archive.read(sources[0])
        assert after["quality"]["validated_links"] > 0


@pytest.mark.parametrize("use_key", [False, True])
def test_check_model_calls_all_roles_without_creating_project(model_wire, monkeypatch, capsys, use_key):
    if use_key:
        monkeypatch.setenv("AZURE_OPENAI_API_KEY", "fixture-resource-key")
        monkeypatch.setattr(direct, "credential", lambda: pytest.fail("API-key inference must work without Azure CLI sign-in."))
    monkeypatch.setattr(cli, "get_store", lambda: pytest.fail("The live check must not access the project store."))
    assert cli.main(["check-model"]) == 0
    check = json.loads(capsys.readouterr().out)
    assert [row["role"] for row in check["roles"]] == ["A1", "A2", "A3"]
    assert model_wire == ["gpt-5-mini"] * 3
    assert all(row["input_tokens"] == 32 and row["output_tokens"] == 19 for row in check["roles"])


@pytest.mark.parametrize("second_incomplete", [None, "invalid", "valid"])
def test_check_model_handles_truncated_structured_output(model_wire, incomplete_responses, capsys, second_incomplete):
    incomplete_responses[1] = second_incomplete or "valid"
    if second_incomplete:
        incomplete_responses[2] = second_incomplete
    assert cli.main(["check-model"]) == int(bool(second_incomplete))
    output = capsys.readouterr()
    assert len(model_wire) == (2 if second_incomplete else 4)
    if second_incomplete:
        assert ("Structured output failed validation after one retry (json_invalid)" if second_incomplete == "invalid"
                else "Azure reached its response token limit after one retry") in output.err
        assert "partial source content" not in output.err
    else:
        assert len(json.loads(output.out)["roles"]) == 3


@pytest.mark.parametrize("role", ["A1", "A2"])
def test_analysis_splits_invalid_source_response_after_model_retry(model_wire, incomplete_responses, role):
    incomplete_responses.update({1: "invalid", 2: "invalid"})
    buffer = io.BytesIO()
    with ZipFile(buffer, "w") as archive:
        archive.writestr("DEMO/SPLIT.RPGLE", "**free\n" + "field = 1;\n" * 16)
    data = buffer.getvalue()
    discovery = discover(data)
    sources = SourceEvidence(data, discovery)
    sections = agents.blueprint(role)[0]["sections"]
    contexts = agents.source_contexts(discovery, sources, "", sections, role)
    output, metrics, _ = asyncio.run(agents.remote_analysis(role, contexts, sources=sources))
    assert len(output) == 2 and metrics["split_batches"] == 1 and metrics["requests"] == 2
    assert model_wire == ["gpt-5-mini"] * 4


def test_data_analysis_splits_a_timed_out_source_batch(model_wire, monkeypatch):
    original = direct.DirectAgent.invoke
    sizes = []

    async def timeout_once(agent, payload, **kwargs):
        sizes.append(len(payload["evidence"]))
        if len(sizes) == 1:
            raise direct.ModelInvocationTimeout("Azure request timed out.")
        return await original(agent, payload, **kwargs)

    monkeypatch.setattr(direct.DirectAgent, "invoke", timeout_once)
    buffer = io.BytesIO()
    with ZipFile(buffer, "w") as archive:
        archive.writestr("DEMO/DATA.RPGLE", "**free\n" + "field = 1;\n" * 16)
    data = buffer.getvalue()
    discovery = discover(data)
    sources = SourceEvidence(data, discovery)
    contexts = agents.source_contexts(discovery, sources, "", agents.blueprint("A2")[0]["sections"], "A2")
    output, metrics, _ = asyncio.run(agents.remote_analysis("A2", contexts, sources=sources))
    assert len(output) == 2 and sizes == [2, 1, 1]
    assert metrics["failed_invocations"] == metrics["split_batches"] == 1


def test_author_documentation_splits_a_timed_out_batch(model_wire, monkeypatch):
    original = direct.DirectAgent.invoke
    sizes = []

    async def timeout_once(agent, payload, **kwargs):
        sizes.append(len(payload["claims"]))
        if len(sizes) == 1:
            raise direct.ModelInvocationTimeout("Azure request timed out.")
        return await original(agent, payload, **kwargs)

    monkeypatch.setattr(direct.DirectAgent, "invoke", timeout_once)
    source = io.BytesIO()
    with ZipFile(source, "w") as archive:
        archive.writestr("DEMO/WORK.RPGLE", "**free\nif ready; return; endif;\n")
    data = source.getvalue()
    snapshot = SourceEvidence(data, discover(data))
    ref, = snapshot.spans("DEMO/WORK.RPGLE")
    context = agents.AgentContext(evidence=[ref], claims=[
        {"text": "The program checks its readiness.", "evidence": [ref["id"]]},
        {"text": "The program returns when ready.", "evidence": [ref["id"]]},
    ], feedback="", sections=["programs"], scope="Author one executable member")
    _, metrics, _ = asyncio.run(agents.remote_analysis("A3", [context], sources=snapshot))
    assert sizes == [2, 1, 1]
    assert metrics["split_batches"] == 1 and metrics["requests"] == 2


def test_direct_model_source_zip_to_published_release(model_wire, tmp_path, monkeypatch, capsys):
    store = LocalStore(tmp_path / "store")
    monkeypatch.setattr(cli, "get_store", lambda: store)
    source = tmp_path / "sourcefiles.zip"
    with ZipFile(source, "w") as archive:
        archive.writestr("DEMO/INQUIRY.RPGLE", "**free\nif account = *blanks;\n return;\nendif;")
        archive.writestr("DEMO/START.CLLE", "PGM\nCALL PGM(MAIN)\nENDPGM\n")
        archive.writestr("DEMO/MAIN.RPGLE", "**free\ndcl-f ITEMS;\nif qty < 0; return; endif;\n")
        archive.writestr("DEMO/ITEMS.PF", "A          R ITEMREC\nA            QTY 5P 0\n")
    assert cli.main(["run", str(source), "--name", "Direct model fixture"]) == 0
    first = approve_source(capsys)
    assert first["status"] == "awaiting_review"
    assert first["agent_runtime"] == "direct"
    project = first["project"]
    with monkeypatch.context() as changed:
        changed.setenv("AZURE_OPENAI_DEPLOYMENT", "different")
        assert cli.main(["approve", project, "--revision", "1"]) == 1
        assert "is gpt-5-mini." in capsys.readouterr().err
    before = len(model_wire)
    phase, policy = rework.recommend("Check discovery inventory.", ["discovery", "analysis", "documentation"])
    assert phase == "discovery" and policy["engine"] == "Local rules" and len(model_wire) == before
    assert cli.main(["rerun", project, "--automatic", "--comment", "Please take another look at what we received."]) == 0
    second = approve_source(capsys)
    assert second["revision"] == 2 and second["status"] == "awaiting_review"
    assert any(entry.get("engine", "").startswith("A3 via ") for entry in second["history"])
    assert cli.main(["approve", project, "--accept-partial", "--revision", "2"]) == 0
    capsys.readouterr()
    assert cli.main(["publish", project]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "published"
    release = tmp_path / "release.zip"
    assert cli.main(["export", project, str(release)]) == 0
    with ZipFile(release) as archive:
        assert archive.testzip() is None
        doc = json.loads(archive.read("documentation.json"))
    assert doc["source_sha256"] == digest(source.read_bytes())
    assert len(doc["sections"]) == 15
    coverage = doc["quality"]["repository_completeness"]
    assert coverage["status"] == "PARTIAL"
    for agent in ("A1", "A2"):
        stats = coverage["evidence_processing"][agent]
        assert stats["spans_expected"] == stats["spans_submitted"] > 0
        assert stats["complete"] and not stats["spans_failed"]
    roles = doc["quality"]["model_execution"]["roles"]
    assert set(roles) == {"A1", "A2", "A3"}
    assert all(row["requests"] + row["cache_hits"] > 0 for row in roles.values())
    assert all(row["requests"] > 0 and row["input_tokens"] > 0 for row in first["quality"]["model_execution"]["roles"].values())
    assert len(model_wire) > 5


def test_ai_first_publishes_dependency_absent_from_regex_hints(model_wire, tmp_path, monkeypatch, capsys):
    store = LocalStore(tmp_path / "store")
    monkeypatch.setattr(cli, "get_store", lambda: store)
    source = tmp_path / "no-hints.zip"
    buffer = io.BytesIO()
    with ZipFile(buffer, "w") as archive:
        archive.writestr("DEMO/NOHINT.MBR", "**free\nchosenPgm = 'MISSINGPGM';\n")
        archive.writestr("DEMO/TOOLMAIN.MBR", "**free\nchosenPgm = 'TARGET';\n")
        archive.writestr("DEMO/TARGET.RPGLE", "**free\nreturn;\n")
    source.write_bytes(buffer.getvalue())
    assert cli.main(["run", str(source), "--name", "Original source fixture"]) == 0
    draft = approve_source(capsys)
    assert draft["analysis_input"] == "source-v1"
    assert cli.main(["approve", draft["project"], "--accept-partial", "--revision", "1"]) == 0
    capsys.readouterr()
    assert cli.main(["publish", draft["project"]]) == 0
    release = json.loads(capsys.readouterr().out)
    with ZipFile(io.BytesIO(store.read(release["releases"][0]["bundle"]))) as archive:
        doc = json.loads(archive.read("documentation.json"))
        site = json.loads(archive.read("site-model.json"))
        reference = next(row["reference"] for row in site["files"] if row["path"] == "DEMO/NOHINT.MBR")
        html = archive.read(reference).decode()
    edges = {edge["target"]: edge for edge in doc["edges"]}
    edge = edges["MISSINGPGM"]
    assert edge["resolution"] == "unresolved"
    assert edge["id"].startswith("S") and edge["path"] == "DEMO/NOHINT.MBR"
    assert doc["quality"]["claims_by_certainty"]["unresolved"] >= 1
    assert "MISSINGPGM" in html
    assert any(ref["sha256"] == digest(b"**free\nchosenPgm = 'MISSINGPGM';\n")
               for row in doc["traceability"] for ref in row["evidence"])
    assert edges["TARGET"]["resolved"] == "DEMO/TARGET.RPGLE"
    assert edges["TARGET"]["category"] == "program target declaration"
    assert edges["TARGET"]["resolution"] == "runtime binding unverified"
    assert len(edges["TARGET"]["evidence"]) == 2
    assert edges["TARGET"]["path"] == "DEMO/TOOLMAIN.MBR" and edges["TARGET"]["start"] == 2
    assert not any(edge["path"] == "DEMO/TARGET.RPGLE" and edge["target"] == "TARGET"
                   for edge in doc["edges"])
    graph_target = next(edge for edge in doc["dependency_graph"]["edges"] if edge["symbol"] == "TARGET")
    assert graph_target["resolution"] == "runtime binding unverified"
    assert graph_target["candidate_target_path"] == "DEMO/TARGET.RPGLE"
    assert graph_target["target_is_export_member"] is False


def approve_source(capsys):
    prepared = json.loads(capsys.readouterr().out)
    assert prepared["status"] == "awaiting_dox_review", prepared.get("error")
    assert cli.main(["approve", prepared["project"], "--accept-partial", "--revision", str(prepared["revision"])]) == 0
    return json.loads(capsys.readouterr().out)


def test_component_reuse_across_snapshots(model_wire, tmp_path):
    from app.repository_manifest import build_manifest, dependency_graph, source_changes
    cache = (LocalStore(tmp_path), "responses")

    def analyze(field, previous=None, feedback=""):
        raw = io.BytesIO()
        with ZipFile(raw, "w") as z:
            z.writestr("DEMO/INQUIRY.RPGLE", "**free\nif account = *blanks;\n return;\nendif;")
            z.writestr("DEMO/UNRELATED.PF", "     A          R ITEM\n     A            " + field + " 10A")
        data = raw.getvalue()
        d = discover(data)
        d["repository_manifest"] = build_manifest(d, data)
        d["dependency_graph"] = dependency_graph(d)
        src = SourceEvidence(data, d)
        if previous:
            src.change_plan = source_changes(previous, d)
        result = agents.run_agent("A1", d, [], feedback, cache, src)
        return d, result["metrics"]

    first, initial = analyze("FIELD")
    assert initial["requests"] == 1
    second, reused = analyze("OTHER", first)
    assert reused.get("component_cache_hits") == 1 and reused["requests"] == 0
    _, refreshed = analyze("LAST", second, "Describe the return condition.")
    assert refreshed["requests"] == 1

@pytest.mark.parametrize("repaired", [True, False])
def test_a3_invalid_ranges_retry_and_cache(model_wire, monkeypatch, tmp_path, repaired):
    from types import SimpleNamespace
    from app.agent_validation import validate_agent_output
    ref = {"id": "S1", "path": "A", "start": 10, "end": 12}
    source = SimpleNamespace(archive_sha256="abc", policy_signature="policy", resolve={"S1": ref}.get)
    ctx = agents.AgentContext(evidence=[ref], claims=[], feedback="", sections=["overview", "inventory"])
    attempts = []

    async def invoke(agent, payload, **kwargs):
        attempts.append(payload)
        end = 12 if repaired and len(attempts) > 1 else 13
        claim = {"section": "overview", "text": "Review", "certainty": "observed", "evidence": ["S1"]}
        invalid = {**claim, "text": "Check", "detail": {"kind": "control logic", "evidence_locations": [
            {"evidence_id": "S1", "start": 10, "end": end, "role": "direct"}]}}
        return direct.InvocationResult(role="A3", model="gpt-5-mini", input_tokens=1, output_tokens=1,
            data={"claims": [claim, {**claim, "section": "inventory"}, invalid], "gaps": []})

    monkeypatch.setattr(direct.DirectAgent, "invoke", invoke)
    cache = (LocalStore(tmp_path), "responses")
    def run():
        return asyncio.run(agents.remote_analysis("A3", [ctx], cache, source, lane_rate=10000000))
    outputs, metrics, _ = run()
    assert metrics["requests"] == 2 and "absolute source lines" in attempts[1]["feedback"]
    doc = outputs[0]
    assert len(doc["claims"]) == (3 if repaired else 2)
    validation = validate_agent_output("A3", doc, {"inventory": [{"path": "A", "line_count": 15}]}, source)
    if repaired:
        assert run()[1]["requests"] == 0
        key = metrics["execution_events"][0]["input"]
        assert key["evidence_count"] == 1
        for path in tmp_path.rglob("*.json"):
            saved = json.loads(path.read_bytes())
            saved["claims"][-1]["detail"]["evidence_locations"][0]["end"] = 20
            path.write_text(json.dumps(saved))
        assert run()[1]["requests"] == 1
        assert run()[1]["requests"] == 0
    else:
        assert validation["status"] == "INCOMPLETE" and doc["gaps"]
        assert not list(tmp_path.rglob("*.json"))


@pytest.mark.parametrize("role,section", [("A1", "programs"), ("A2", "database")])
@pytest.mark.parametrize("spans,invalid_range,repaired_ranges", [
    (((1, 12), (13, 14)), (12, 13), ((12, 12), (13, 14))),
    (((1, 12), (13, 19)), (12, 17), ((12, 12), (13, 17))),
    (((73, 84), (85, 96)), (85, 96), ((82, 84), (85, 89))),
])
@pytest.mark.parametrize("repaired", [True, False])
def test_analyst_direct_coordinate_boundaries_retry_and_preserve_observations(
        model_wire, monkeypatch, tmp_path, role, section, spans, invalid_range, repaired_ranges, repaired):
    from types import SimpleNamespace
    from app.agent_validation import validate_agent_output

    refs = [{"id": f"S{i}", "path": "A", "start": start, "end": end, "sha256": "test-member"}
            for i, (start, end) in enumerate(spans, 1)]
    source = SimpleNamespace(archive_sha256="abc", policy_signature="policy", paths={},
                             resolve={ref["id"]: ref for ref in refs}.get)
    context = agents.AgentContext(evidence=refs, claims=[], feedback="", sections=[section], scope="A")
    kind, effects = ("outcome", "outputs") if role == "A1" else ("database", "affected_data")
    good = {"section": section, "text": "Supported finding", "certainty": "observed",
            "evidence": ["S1"], "detail": {"kind": "control logic" if role == "A1" else "data lineage",
                                           effects: ["good"],
                                           "evidence_locations": [
                {"evidence_id": "S1", "start": spans[0][0], "end": spans[0][0], "role": "direct"}]}}

    def finding(locations):
        return {"section": section, "text": "Boundary finding", "certainty": "observed",
                "evidence": ["S1", "S2"], "detail": {"kind": "control logic" if role == "A1" else "data lineage",
                                                effects: ["boundary"],
                                                "evidence_locations": [
                    {"evidence_id": key, "start": start, "end": end, "role": "direct", "effect": "boundary"}
                    for key, start, end in locations]}}

    bad = finding([("S1", *invalid_range)])
    corrected = finding([(f"S{i}", *span) for i, span in enumerate(repaired_ranges, 1)])
    observations = [{"path": "A", "start": start, "end": end, "kind": kind,
                     "proposition": text, "outcome": text, "evidence_id": "S1",
                     "status": "supported", "claim_index": index}
                    for index, (text, (start, end)) in enumerate(
                        (("good", (spans[0][0], spans[0][0])), ("boundary", repaired_ranges[0])), 1)]
    attempts = []

    async def invoke(agent, payload, **kwargs):
        attempts.append(payload)
        first = len(attempts) == 1
        return direct.InvocationResult(role=role, model="gpt-5-mini", input_tokens=1, output_tokens=1,
            data={"claims": [good, bad] if first else [corrected if repaired else bad],
                  "gaps": [], "dependencies": [],
                   "material_observations": observations if first else [{**observations[1], "claim_index": 1,
                       "replaces_observation_index": 2 if repaired else None}]})

    monkeypatch.setattr(direct.DirectAgent, "invoke", invoke)
    cache = (LocalStore(tmp_path), "responses")
    output, metrics, _ = asyncio.run(agents.remote_analysis(role, [context], cache, source,
                                                             lane_rate=10000000))
    claims = output[0]["claims"]
    assert len(attempts) == 2 and metrics["scope_retries"] == 1
    assert "absolute source lines" in attempts[1]["feedback"]
    assert {row["text"] for row in claims} == ({"Supported finding", "Boundary finding"} if repaired
                                              else {"Supported finding"})
    for row in output[0]["material_observations"]:
        if row["claim_index"] is not None:
            assert claims[row["claim_index"] - 1]["text"] == (
                "Supported finding" if row["proposition"] == "good" else "Boundary finding")
            assert row["original_claim_index"] == 1
            assert row["origin_batch"] in {"1", "1r"}
            assert row["claim_exclusion_reason"] is None
    good_row, = [row for row in output[0]["material_observations"] if row["proposition"] == "good"]
    assert (good_row["origin_batch"], good_row["observation_index"]) == ("1", 1)
    if repaired:
        assert output[0]["gaps"] == []
        replay, replay_metrics, _ = asyncio.run(agents.remote_analysis(role, [context], cache, source,
                                                                        lane_rate=10000000))
        assert replay_metrics["requests"] == 0
        assert [(row["origin_batch"], row["original_claim_index"]) for row in
                replay[0]["material_observations"]] == [(row["origin_batch"], row["original_claim_index"])
                                                     for row in output[0]["material_observations"]]
    else:
        assert any("citation review required" in gap for gap in output[0]["gaps"])
        assert not list(tmp_path.rglob("*.json"))
        replay = validate_agent_output(role, output[0],
                                       {"inventory": [{"path": "A", "line_count": spans[-1][1]}]}, source)
        assert replay["status"] == "INCOMPLETE"
        assert any("source locations excluded" in warning for warning in replay["warnings"])
    raw_review = validate_agent_output(role, {"claims": [{**bad, "id": "bad"}], "gaps": []},
                                       {"inventory": [{"path": "A", "line_count": spans[-1][1]}]}, source)
    assert "claims 1 invalid direct coordinates" in raw_review["errors"]


@pytest.mark.parametrize("role,section", [("A1", "programs"), ("A2", "database")])
def test_analyst_invalid_cached_coordinates_repair_without_overwrite(
        model_wire, monkeypatch, tmp_path, role, section):
    from types import SimpleNamespace

    ref = {"id": "S1", "path": "A", "start": 10, "end": 12}
    source = SimpleNamespace(archive_sha256="abc", policy_signature="policy", paths={},
                             resolve={"S1": ref}.get)
    context = agents.AgentContext(evidence=[ref], claims=[], feedback="", sections=[section], scope="A")
    good = {"section": section, "text": "Keep this", "certainty": "observed", "evidence": ["S1"]}
    boundary = {"section": section, "text": "Repair this", "certainty": "observed",
                "evidence": ["S1"], "detail": {"kind": "control logic" if role == "A1" else "data lineage",
                                               "evidence_locations": [
                    {"evidence_id": "S1", "start": 11, "end": 12, "role": "direct"}]}}
    attempts = []

    async def invoke(agent, payload, **kwargs):
        attempts.append(payload)
        return direct.InvocationResult(role=role, model="gpt-5-mini", input_tokens=1, output_tokens=1,
            data={"claims": [good, boundary] if len(attempts) == 1 else [boundary],
                  "gaps": [], "dependencies": []})

    monkeypatch.setattr(direct.DirectAgent, "invoke", invoke)
    cache = (LocalStore(tmp_path), "responses")
    def run():
        return asyncio.run(agents.remote_analysis(role, [context], cache, source, lane_rate=10000000))

    run()
    original, = list(tmp_path.rglob("*.json"))
    historical = json.loads(original.read_text(encoding="utf-8"))
    historical["claims"][1]["detail"]["evidence_locations"][0]["end"] = 13
    original.write_text(json.dumps(historical), encoding="utf-8")
    repaired, metrics, _ = run()
    assert metrics["requests"] == 1
    assert any(event["status"] == "invalid_cached_citations" for event in metrics["execution_events"])
    assert {claim["text"] for claim in repaired[0]["claims"]} == {"Keep this", "Repair this"}
    assert json.loads(original.read_text(encoding="utf-8")) == historical
    assert run()[1]["requests"] == 0


@pytest.mark.parametrize("defect,repair", [
    ("decorated_id", True), ("no_direct_location", True), ("wrong_section", False),
    ("wrong_outcome", False), ("wrong_condition", False), ("wrong_member", False),
])
def test_material_retry_preserves_valid_rpg_branch_and_bounds_corrections(model_wire, monkeypatch, defect, repair):
    from copy import deepcopy
    from types import SimpleNamespace

    path = "SHIP/QRPGLESRC/ROUTE.RPGLE"
    ref = {"id": "S-route", "path": path, "start": 4, "end": 8, "sha256": "route-hash",
           "source": "select;\nwhen qty < 0; rc = 'NEG'; return;\n"
                     "when qty = 0; rc = 'EMPTY'; return;\nendsl;\nreturn;"}
    source = SimpleNamespace(archive_sha256="archive", policy_signature="policy",
                             paths={path: ref}, resolve={ref["id"]: ref}.get)
    context = agents.AgentContext(evidence=[ref], claims=[], feedback="", sections=["rules", "programs"], scope=path)

    def branch(line, condition, code, claim_index):
        effect = {"condition": condition, "action": f"Assign {code} to rc and return",
                  "outcome": f"Return with rc = {code}"}
        location = {"evidence_id": ref["id"], "start": line, "end": line, "role": "direct"}
        claim = {"section": "rules", "text": condition, "certainty": "observed", "evidence": [ref["id"]],
                 "detail": {"kind": "control logic", "evidence_locations": [location], "branches": [effect]}}
        observation = {"kind": "branch", "path": path, "start": line, "end": line, "evidence_id": ref["id"],
                       "proposition": condition, **effect, "status": "supported", "claim_index": claim_index}
        return claim, observation

    valid, good = branch(5, "qty < 0", "NEG", 1)
    correct, corrected = branch(6, "qty = 0", "EMPTY", 2)
    bad, wrong = deepcopy((correct, corrected))
    if defect == "decorated_id":
        bad["evidence"] = [f"{ref['id']}: line 6"]
    elif defect == "no_direct_location":
        bad["detail"]["evidence_locations"][0]["role"] = "context"
    elif defect == "wrong_section":
        bad["section"] = "programs"
    elif defect == "wrong_outcome":
        wrong["outcome"] = "Return with rc = OK"
    elif defect == "wrong_condition":
        wrong["condition"] = "qty < 0"
    else:
        wrong["path"] = "SHIP/QRPGLESRC/OTHER.RPGLE"
    attempts = []

    async def invoke(agent, payload, **kwargs):
        attempts.append(payload)
        if len(attempts) == 1:
            claims, observations = [valid, bad], [good, wrong]
        else:
            claims = [correct if repair else bad]
            observations = [{**(corrected if repair else wrong), "claim_index": 1,
                             "replaces_observation_index": 2 if repair else None}]
        return direct.InvocationResult(role="A1", model="gpt-5-mini", input_tokens=7, output_tokens=13,
            data={"claims": claims, "material_observations": observations, "dependencies": [], "gaps": []})

    monkeypatch.setattr(direct.DirectAgent, "invoke", invoke)
    output, metrics, _ = asyncio.run(agents.remote_analysis("A1", [context], None, source, lane_rate=10000000))
    batch, = output
    assert len(attempts) == metrics["requests"] == 2
    assert metrics["scope_retries"] == 1
    assert metrics["input_tokens"] == 14 and metrics["output_tokens"] == 26
    retry, = [event for event in metrics["execution_events"] if event["status"] == "material_retry"]
    assert retry["defects"] and all(code in attempts[1]["feedback"] for code in retry["defects"])
    assert '"observation_index": 2' in attempts[1]["feedback"]
    assert "replaces_observation_index" in attempts[1]["feedback"]
    observations = {item["proposition"]: item for item in batch["material_observations"]}
    retained = observations["qty < 0"]
    assert retained["status"] == "supported"
    assert (retained["origin_batch"], retained["observation_index"], retained["original_claim_index"]) == ("1", 1, 1)
    assert batch["claims"][retained["claim_index"] - 1]["detail"]["branches"][0]["outcome"] == good["outcome"]
    other = observations["qty = 0"]
    if repair:
        assert other["status"] == "supported"
        assert batch["claims"][other["claim_index"] - 1]["detail"]["branches"][0]["outcome"] == corrected["outcome"]
    else:
        assert other["status"] == "unresolved"
        assert other["claim_index"] is None
        assert other["reason"]


@pytest.mark.parametrize("role,path,section,source_text,preconditions,effects,rejected", [
    ("A1", "STOCK/QCLSRC/RUNSTK.CLLE", "batch",
     "IF COND(&HOLD *EQ 'Y') THEN(RETURN)\nCALL PGM(STOCK/LOAD)\nCALL PGM(STOCK/AUDIT)",
     ["&HOLD is not Y and control continues", "Control continues after STOCK/LOAD"],
     [("call", 2, 2, "&HOLD is not Y and control continues", "CALL STOCK/LOAD is specified"),
      ("call", 3, 3, "Control continues after STOCK/LOAD", "CALL STOCK/AUDIT is specified"),
      ("call", 2, 3, "&HOLD is not Y and control continues",
       "CALL STOCK/LOAD precedes CALL STOCK/AUDIT on sequential execution")], None),
    ("A2", "STOCK/QSQLSRC/RECOUNT.SQL", "database",
     "UPDATE STOCK S SET QTY = (SELECT C.QTY FROM COUNTLOG C\n"
     " WHERE C.SITE = S.SITE AND C.ITEM = S.ITEM) WHERE S.STATE = 'OPEN';\n"
     "DELETE FROM STOCK WHERE STATE = 'CLOSED';",
     ["STOCK.STATE = 'OPEN'", "STOCK.STATE = 'CLOSED'"],
     [("database", 1, 2, "STOCK.STATE = 'OPEN'",
       "UPDATE STOCK.QTY from COUNTLOG.QTY on SITE and ITEM equality"),
      ("database", 3, 3, "STOCK.STATE = 'CLOSED'", "DELETE matching STOCK rows")], None),
    ("A2", "STOCK/QSQLSRC/PRUNE.SQL", "database",
     "UPDATE STOCK SET QTY = 0 WHERE STATE = 'OPEN';\n"
     "DELETE FROM STOCK WHERE STATE = 'CLOSED';\nCOMMIT;",
     ["STOCK.STATE = 'OPEN'", "STOCK.STATE = 'CLOSED'"],
     [("database", 1, 1, "STOCK.STATE = 'OPEN'", "UPDATE matching STOCK rows"),
      ("database", 2, 2, "STOCK.STATE = 'CLOSED'", "DELETE matching STOCK rows")], "swap_location"),
    ("A2", "STOCK/QDDSSRC/ITEMKEY.LF", "structures",
     "     A          R ITEMREC                   PFILE(STOCKPF)\n"
     "     A          K SITE\n     A          K ITEM",
     [], [("database", 1, 3, None, "DDS declares SITE then ITEM key fields for ITEMREC over STOCKPF")], None),
    ("A2", "STOCK/QDDSSRC/RUNTIME.LF", "structures",
     "     A          R ITEMREC                   PFILE(STOCKPF)\n"
     "     A          K SITE\n     A          K ITEM",
     [], [("database", 1, 3, None, "DDS declares SITE then ITEM key fields for ITEMREC over STOCKPF")],
     "The job resolves STOCKPF to the production library"),
    ("A2", "STOCK/QRPGLESRC/COUNT.RPGLE", "interfaces",
     "dcl-pi *n; req char(10) const; qty packed(7:0); end-pi;\n"
     "qty = lookup(req);\nreturn;",
     [], [("interface", 1, 1, None, "Position 1 req is a read-only input"),
          ("interface", 2, 2, None, "Position 2 qty is written by the callee; caller consumption is unverified")],
     None),
    ("A2", "STOCK/QRPGLESRC/CONSUMER.RPGLE", "interfaces",
     "dcl-pi *n; qty packed(7:0); end-pi;\nqty = countStock();\nreturn;",
     [], [("interface", 2, 2, None, "Position 1 qty is written by the callee")],
     "The caller consumes returned qty"),
])
def test_material_batch_links_ibmi_source_effects_to_exact_locations(
        model_wire, monkeypatch, role, path, section, source_text, preconditions, effects, rejected):
    from types import SimpleNamespace

    key = "S-stock"
    ref = {"id": key, "path": path, "sha256": "stock-hash", "start": 1, "end": 3, "source": source_text}
    source = SimpleNamespace(archive_sha256="archive", policy_signature="policy",
                             paths={path: ref}, resolve={key: ref}.get)
    context = agents.AgentContext(evidence=[ref], claims=[], feedback="", sections=[section], scope=path)
    observations = []
    detail = {"kind": {"batch": "control logic", "interfaces": "interface"}.get(section, "data lineage"),
              "preconditions": preconditions, "evidence_locations": []}
    for kind, start, end, condition, outcome in effects:
        detail["evidence_locations"].append({"evidence_id": key, "start": start, "end": end,
                                              "role": "direct", "effect": outcome, "condition": condition})
        field = {"call": "steps", "database": "affected_data", "interface": "lineage"}[kind]
        detail.setdefault(field, []).append(outcome)
        observations.append({"kind": kind, "path": path, "start": start, "end": end, "evidence_id": key,
                             "proposition": outcome, "condition": condition, "outcome": outcome,
                             "status": "supported", "claim_index": 1})
    if rejected == "swap_location":
        observations[-1].update(start=1, end=1)
    elif rejected:
        observations[-1]["outcome"] = rejected
    claim = {"section": section, "text": "Material effects of the member", "certainty": "observed",
             "evidence": [key], "detail": detail}

    async def invoke(*args, **kwargs):
        return direct.InvocationResult(role=role, model="gpt-5-mini", input_tokens=1, output_tokens=1,
            data={"claims": [claim], "material_observations": observations, "dependencies": [], "gaps": []})

    monkeypatch.setattr(direct.DirectAgent, "invoke", invoke)
    output, metrics, _ = asyncio.run(agents.remote_analysis(role, [context], None, source, lane_rate=10000000))
    batch, = output
    assert metrics["requests"] == (2 if rejected else 1)
    claim, = batch["claims"]
    assert claim["certainty"] == ("unresolved" if rejected and len(effects) == 1 else "observed")
    observed = {row["proposition"]: row for row in batch["material_observations"]}
    for index, (_, start, end, _, outcome) in enumerate(effects):
        row = observed[outcome]
        if rejected and index == len(effects) - 1:
            assert (row["status"], row["claim_index"]) == ("unresolved", None)
        else:
            assert (row["start"], row["end"], row["outcome"], row["status"], row["claim_index"]) == (
                start, end, outcome, "supported", 1)


def test_material_retry_keeps_independent_review_outside_source_payload(model_wire, monkeypatch):
    from app.repository_manifest import build_manifest

    path = "STOCK/QRPGLESRC/HOLD.RPGLE"
    stream = io.BytesIO()
    with ZipFile(stream, "w") as archive:
        archive.writestr(path, "**free\nif hold = 'Y';\nreturn;\nendif;\n")
    raw = stream.getvalue()
    discovery = discover(raw)
    discovery["repository_manifest"] = build_manifest(discovery, raw)
    sentinel = "independent review only"
    discovery.update(material_obligations=[{"proposition": sentinel}], material_equivalences=[{"id": sentinel}],
                     material_review={"reviewer": sentinel})
    source = SourceEvidence(raw, discovery)
    attempts = []

    async def invoke(agent, payload, **kwargs):
        attempts.append(payload)
        ref = next(row for row in payload["evidence"] if row["path"] == path)
        return direct.InvocationResult(role="A1", model="gpt-5-mini", input_tokens=1, output_tokens=1,
            data={"claims": [], "dependencies": [], "gaps": [], "material_observations": [
                {"kind": "branch", "path": path, "start": 2, "end": 3, "evidence_id": ref["id"],
                 "proposition": "Hold exits", "condition": "hold = 'Y'", "action": "RETURN",
                 "outcome": "Exits the program", "status": "supported", "claim_index": 1}]})

    monkeypatch.setattr(direct.DirectAgent, "invoke", invoke)
    try:
        context = next(agents.contexts_for("A1", discovery, [], "", ["rules"], "direct", source))
        asyncio.run(agents.remote_analysis("A1", [context], None, source, lane_rate=10000000))
    finally:
        source.files.close()
    assert len(attempts) == 2
    assert all(sentinel not in json.dumps(payload) for payload in attempts)


def test_a3_single_batch_timeout_is_bounded(model_wire, monkeypatch):
    attempts = []
    async def invoke(*args, **kwargs):
        attempts.append(1)
        raise agents.ModelInvocationTimeout("timed out")
    monkeypatch.setattr(direct.DirectAgent, "invoke", invoke)
    ctx = agents.AgentContext(evidence=[], claims=[], feedback="", sections=["overview"])
    with pytest.raises(agents.DirectModelError, match="timed out"):
        asyncio.run(agents.remote_analysis("A3", [ctx], lane_rate=10000000))
    assert len(attempts) == 2
