from copy import deepcopy

import pytest

from app.calculation_control import boolean_shape
from app.store import digest, encode
from app.workflow_prerequisites import effective_narratives, possible, validate_publication
from scripts.evaluate_workflow_prerequisites import ACTIONS, APPROVAL, FINANCIAL, caller_errors, invocation_errors


def test_action_predicates_distinguish_excluded_paths_from_unknown_runtime_values():
    limit = boolean_shape("(operation='AD' or operation='PA') and %abs(amount)>limit")
    assert possible(limit, ("OPERATION", "'PA'")) == {False, True}
    assert possible(limit, ("OPERATION", "'IS'")) == {False}
    claim = boolean_shape("result='OK' and operation<>'CREATE'")
    assert possible(claim, ("OPERATION", "'CREATE'")) == {False}
    assert possible(claim, ("OPERATION", "'OPEN'")) == {False, True}


def benchmark_records():
    records = {}
    for code in sorted(ACTIONS):
        state, result, literal = {"RG": (None, None, None), "RO": ("closed", "NOTCLOSED", "C")}.get(code, ("open", "NOTOPEN", "O"))
        records[code] = {"title": code, "preconditions": [
            {"kind": "authorization", "action": code, "active_actor_required": True,
             "financial_required": code in FINANCIAL, "additional_approval_applicable": code in APPROVAL,
             "canonical_source": {"line": 54}},
            {"kind": "claim", "action": code, "applies": code != "RG", "existence_required": code != "RG",
             "version_match_required": code != "RG", "required_state": state, "state_result": result, "required_state_value": literal,
             "sources": [{"line": n} for n in (55, 56, 57, 59, 60, 61)]}]}
    return records


def test_benchmark_prerequisites_accept_all_twelve_actions():
    assert caller_errors(list(benchmark_records().values())) == []


@pytest.mark.parametrize(("code", "index", "field", "wrong"), [
    ("PI", 0, "additional_approval_applicable", True),
    ("PI", 0, "financial_required", False),
    ("DC", 0, "financial_required", True),
    ("DC", 0, "active_actor_required", False),
    ("RG", 1, "applies", True),
    ("RO", 1, "required_state", "open"),
    ("RO", 1, "required_state_value", "O"),
    ("RO", 1, "version_match_required", False),
])
def test_benchmark_mutation_rejects_incorrect_action_policy(code, index, field, wrong):
    records = benchmark_records()
    records[code]["preconditions"][index][field] = wrong
    assert caller_errors(list(records.values()))


def test_missing_canonical_coverage_fails():
    records = benchmark_records()
    records["DC"]["preconditions"].clear()
    assert caller_errors(list(records.values()))


def test_invocation_is_context_and_preserves_processing_prose():
    context = {"text": "Direct call or queued job submission.", "direct": {
        "command": "CALL PGM(CLMSYN/CLMNIGHT)", "mode": "synchronous",
        "sources": [{"path": "app/operations/RUNBOOK.md", "line": 15}]},
        "submission": {"mode": "asynchronous", "queue": "QGPL/QBATCH",
                       "sources": [{"line": 2}, {"line": 3}]},
        "scheduler": {"implemented": False, "runtime_configuration_verified": False,
                      "sources": [{"path": "app/README.md", "line": 27}]}}
    published = {"invocation_context": context, "preconditions": []}
    note = {"trigger": "Typically nightly", "prerequisites": [{"owner": "local", "text": "Invoked by an operator or scheduler."}],
            "stages": ["Existing processor calls stay in their source order."]}
    effective = effective_narratives({"batch": note}, {"preconditions": {}, "invocation": {"batch": context}})["batch"]
    assert effective["trigger"] == context["text"]
    assert effective["prerequisites"] == []
    assert effective["stages"] == note["stages"]
    assert invocation_errors(published) == []
    for path, key, value in (("direct", "mode", "asynchronous"), ("submission", "queue", "BATCH/WRONG"),
                             ("scheduler", "implemented", True)):
        mutated = deepcopy(published)
        mutated["invocation_context"][path][key] = value
        assert invocation_errors(mutated)
    published["preconditions"] = note["prerequisites"]
    assert invocation_errors(published)


def test_dedicated_gate_rejects_html_and_structured_mismatches():
    graph = {"nodes": [], "transitions": []}
    checks = [{"id": "auth", "owner": "caller", "kind": "authorization", "text": "An active actor is required.",
               "steps": [], "sources": [{"path": "caller", "line": 4}], "canonical_source": {"path": "caller", "line": 4}}]
    note = {"prerequisites": checks, "stages": [], "transactions": [], "outcomes": [],
            "graph_sha256": digest(encode(graph))}
    workflow = {"id": "operation", "page": "operation.html", "preconditions": checks,
                "prerequisites": [{"role": "authorization dependency", "caller": "caller", "line": 4}],
                "invocation_context": None, "shared_preconditions": [], "graph": graph, "narrative": note}
    projection = {"shared": {}, "invocation": {}, "preconditions": {"operation": checks}}
    assets = {"operation.html": b'<h2 id="operation_functional">Processing</h2><p id="auth">Caller \xc2\xb7 An active actor is required.</p>'
                                b'<a href="source.html#L4">Source</a>'}

    def validate(site_record, html):
        return validate_publication(projection, [workflow], [site_record], html, lambda path, line: "source.html#L4")

    assert validate(workflow, assets)["status"] == "PASS"
    assert validate({**workflow, "preconditions": []}, assets)["status"] == "FAIL"
    assert validate(workflow, {"operation.html": assets["operation.html"].replace(b"required", b"optional")})["status"] == "FAIL"
    assert validate(workflow, {"operation.html": assets["operation.html"].replace(b"#L4", b"#L5")})["status"] == "FAIL"
    workflow["prerequisites"] = []
    assert validate(workflow, assets)["status"] == "FAIL"
