from copy import deepcopy

import pytest

from app.calculation_control import boolean_shape
from app.store import digest, encode
from app.workflow_prerequisites import (authorization, effective_narratives, invocation_context, possible, record_controls,
                                        validate_publication)
from scripts.evaluate_workflow_prerequisites import ACTIONS, APPROVAL, FINANCIAL, caller_errors, invocation_errors


def test_action_predicates_distinguish_excluded_paths_from_unknown_runtime_values():
    limit = boolean_shape("(operation='AD' or operation='PA') and %abs(amount)>limit")
    assert possible(limit, ("OPERATION", "'PA'")) == {False, True}
    assert possible(limit, ("OPERATION", "'IS'")) == {False}
    claim = boolean_shape("result='OK' and operation<>'CREATE'")
    assert possible(claim, ("OPERATION", "'CREATE'")) == {False}
    assert possible(claim, ("OPERATION", "'OPEN'")) == {False, True}


def test_prerequisites_discover_unrelated_bindings_and_result_values():
    def member(path, rows):
        return {"path": path, "graph": {"nodes": [
            {"source": {"path": path, "line": line, "end": line}, "ordinal": index, "statement": statement,
             "condition": condition, "result": result, "invocations": calls}
            for index, (line, statement, condition, result, calls) in enumerate(rows)]}}

    def statement(line, text):
        return line, text, None, None, []

    def guard(line, condition, result):
        return [(line, f"if {condition}", condition, None, []), (line, f"outcome='{result}'", None, result, [])]

    policy = member("BINPASS", [
        statement(1, "exec sql select REASON,UNITS into :purpose,:size from PICKREQ"),
        statement(2, "exec sql select CLEARANCE,PERMITTED,MAXLOAD into :checked,:release,:ceiling from BADGES"),
        *guard(3, "sqlcode=100", "MISSINGBADGE"),
        *guard(4, "checked<>'T'", "BADGEEXPIRED"),
        (5, "if purpose='VX'", "purpose='VX'", None, []),
        *guard(6, "release<>'P'", "PICKDENIED"),
        (7, "if purpose='VX' and %abs(size)>ceiling", "purpose='VX' and %abs(size)>ceiling", None, []),
        statement(8, "exec sql select CLEARANCE,PERMITTED,MAXLOAD into :checked,:release,:ceiling from BADGES"),
        *guard(9, "sqlcode<>0", "NEEDSUPERVISOR")])
    driver = member("PICKDRV", [
        (13, "BINPASS(task:outcome)", None, None, [{"target": "BINPASS"}]),
        (14, "if outcome='GO' and job<>'WX'", "outcome='GO' and job<>'WX'", None, []),
        statement(15, "exec sql select ETAG,DISPOSITION into :stored_tag,:stage from BINMAP"),
        *guard(16, "sqlcode=100", "UNKNOWNBIN"),
        *guard(17, "wanted_tag<>stored_tag", "CONFLICTTAG"),
        *guard(18, "job='VX' and stage<>'T'", "UNTIDY"),
        *guard(19, "job<>'VX' and stage<>'Z'", "WRONGZONE")])
    result, call = authorization({("JOB", "'VX'"): None, ("JOB", "'WX'"): None}, driver, policy, {"caller_line": 13})
    assert result["financial_actions"] == ["VX"]
    assert result["required_flag"] == "PERMITTED='P'"
    assert result["additional_approval_actions"] == ["VX"]
    assert "NEEDSUPERVISOR" in result["text"]
    assert result["account_flag"] == "CLEARANCE='T'"
    assert "nonblank" not in result["text"]
    record = record_controls(driver, call, [22, 23], "JOB")
    assert record["absence"] == "UNKNOWNBIN"
    assert record["mismatch"] == "CONFLICTTAG"
    assert [r["result"] for r in record["states"]] == ["UNTIDY", "WRONGZONE"]


@pytest.mark.parametrize(("pattern", "actor_guard", "result_guard", "result_value", "action"), [
    ("direct profile predicate", "profileClass='MGR'", "hasAccess<>'Y'", "ROLEBLOCK", "MOVE"),
    ("called role service", "answerCode<>'GRANT'", "taskResult='DENIED'", "AUTHFAIL", "EXPORT"),
])
def test_unrecognized_shared_prerequisite_patterns_are_reported_with_source_evidence(
        pattern, actor_guard, result_guard, result_value, action):
    from app.workflow_prerequisites import project_preconditions

    caller_path, target_path = "GENERIC/DRIVER.RPGLE", "SECURITY/ACCESS_GATE.RPGLE"
    def source_node(ident, path, line, statement, condition=None, result=None, invocations=()):
        return {"id": ident, "source": {"path": path, "line": line, "end": line}, "ordinal": line,
                "statement": statement, "condition": condition, "result": result,
                "invocations": list(invocations)}

    caller = {"id": "shared-driver", "path": caller_path, "operation": None, "graph": {"nodes": [
        source_node("authorize_call", caller_path, 10, "CALL ACCESS_GATE", invocations=[{"target": target_path}])],
        "transitions": []}, "prerequisites": [], "dispatch": []}
    target_nodes = [source_node("actor_check", target_path, 4, f"if {actor_guard}", actor_guard),
                    source_node("actor_result", target_path, 4, f"result='{result_value}'", result=result_value),
                    source_node("decision_check", target_path, 5, f"if {result_guard}", result_guard),
                    source_node("decision_result", target_path, 5, f"result='{result_value}'", result=result_value)]
    if pattern == "called role service":
        target_nodes[0]["statement"] = "CALL ROLE_ENGINE"
        target_nodes[0]["invocations"] = [{"target": "SECURITY/ROLE_ENGINE.RPGLE"}]
    target = {"id": "shared-access-gate", "path": target_path, "operation": None,
              "graph": {"nodes": target_nodes, "transitions": []}, "prerequisites": [], "dispatch": []}
    relationship = {"relationship_role": "authorization dependency", "caller_path": caller_path,
                    "caller_line": 10, "target_path": target_path, "target_line": 4,
                    "condition": f"task='{action}'", "condition_path": caller_path, "condition_line": 10,
                    "evidence": [{"path": caller_path, "line": 10, "role": "caller invocation"}]}
    operation = {"id": "operation", "path": "APP/ENTRY.RPGLE", "operation": "operation",
                 "graph": {"nodes": [], "transitions": []}, "prerequisites": [relationship],
                 "dispatch": [{"caller": caller_path, "line": 20, "condition": f"task='{action}'"}]}
    class Snapshot:
        def index(self): return []

    projection = project_preconditions([caller, target, operation], Snapshot())
    report = projection["recognition"]
    record, = report["records"]
    assert report["status"] == "QUALIFIED"
    assert record["status"] == "unresolved"
    assert record["caller_path"] == caller_path and record["caller_line"] == 10
    assert record["target_path"] == target_path and record["condition_path"] == caller_path
    assert record["evidence"]
    assert any(row["condition"] == result_guard and row["result"] == result_value
               for row in record["observed_guards_and_results"])
    assert "no prerequisite meaning was inferred" in record["reason"]


def test_invocation_configuration_is_inferred_from_commands_without_runbook_wording():
    class Snapshot:
        def index(self):
            return []

    target = "release/EXPORT.CLLE"
    paths = {target: {"id": "export", "path": target, "graph": {"nodes": []}}}
    for path, statement, calls in [
        ("release/QUEUE.CLLE", "SBMJOB CMD(CALL PGM(WARE/EXPORT)) JOBQ(WARE/PACKING)", [{"target": target}]),
        ("release/REGISTER.CLLE", "ADDJOBSCDE JOB(EXPORT) CMD(CALL PGM(WARE/EXPORT)) FRQ(*DAILY)", []),
    ]:
        paths[path] = {"id": path, "path": path, "graph": {"nodes": [{"source": {"path": path, "line": 2, "end": 2},
            "ordinal": 0, "statement": statement, "invocations": calls}]}}
    context = invocation_context(paths, Snapshot())["export"]
    assert context["direct"]["command"] == "CALL PGM(WARE/EXPORT)"
    assert context["submission"]["queue"] == "WARE/PACKING"
    assert context["scheduler"] == {"implemented": True, "runtime_configuration_verified": False,
                                    "sources": [{"path": "release/REGISTER.CLLE", "line": 2}]}


def benchmark_records():
    records = {}
    caller_path, target_path = "CLMAPP/CLMPGM/QRPGLESRC/CLMPROC.SQLRPGLE", "CLMAPP/CLMPGM/QRPGLESRC/CLMAUTH.SQLRPGLE"
    for code in sorted(ACTIONS):
        state, result, literal = {"RG": (None, None, None), "RO": ("closed", "NOTCLOSED", "C")}.get(code, ("open", "NOTOPEN", "O"))
        records[code] = {"title": code, "preconditions": [
            {"kind": "authorization", "action": code, "active_actor_required": True,
             "financial_required": code in FINANCIAL, "additional_approval_applicable": code in APPROVAL,
                "canonical_source": {"path": caller_path, "line": 54}, "caller_path": caller_path, "caller_line": 54,
                "target_path": target_path, "condition": "result='OK'", "condition_path": caller_path, "condition_line": 54,
                "relationship_role": "authorization dependency", "sources": [{"path": caller_path, "line": 54}]},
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
               "steps": [], "sources": [{"path": "caller", "line": 4}], "canonical_source": {"path": "caller", "line": 4},
               "caller_path": "caller", "caller_line": 4, "target_path": "target",
               "condition": "enabled='Y'", "condition_path": "caller", "condition_line": 4,
               "relationship_role": "authorization dependency"}]
    note = {"prerequisites": checks, "stages": [], "transactions": [], "outcomes": [],
            "graph_sha256": digest(encode(graph))}
    workflow = {"id": "operation", "page": "operation.html", "preconditions": checks,
                "prerequisites": [{"relationship_role": "authorization dependency", "caller_path": "caller",
                                   "caller_line": 4, "target_path": "target", "condition": "enabled='Y'",
                                   "condition_path": "caller", "condition_line": 4,
                                   "evidence": [{"path": "caller", "line": 4}]}],
                "invocation_context": None, "shared_preconditions": [], "graph": graph, "narrative": note}
    projection = {"shared": {}, "invocation": {}, "preconditions": {"operation": checks}}
    assets = {"operation.html": b'<h2 id="operation_functional">Processing</h2><p id="auth">Caller \xc2\xb7 An active actor is required.</p>'
                                b'<a href="caller.html#L4">Source</a>'}

    source_lines = {"caller": {4: "call"}, "target": {2: "entry", 4: "statement"}}
    def validate(site_record, html, source_inventory=source_lines):
        return validate_publication(projection, [workflow], [site_record], html,
                                     lambda path, line: f"{path}.html#L{line}"
                                     if line in source_inventory.get(path, {}) else None,
                                     source_lines=source_inventory)

    assert validate(workflow, assets)["status"] == "PASS"
    assert validate({**workflow, "preconditions": []}, assets)["status"] == "FAIL"
    assert validate(workflow, {"operation.html": assets["operation.html"].replace(b"required", b"optional")})["status"] == "FAIL"
    assert validate(workflow, {"operation.html": assets["operation.html"].replace(b"#L4", b"#L5")})["status"] == "FAIL"
    workflow["prerequisites"] = []
    assert validate(workflow, assets)["status"] == "FAIL"


def test_coordinate_validator_rejects_caller_line_bound_to_shorter_target_member():
    from app.workflow_prerequisites import validate_publication

    caller, target, call_line = "LONG/DRIVER.RPGLE", "SHORT/ACCESS.RPGLE", 8
    relation = {"relationship_role": "authorization dependency", "caller_path": target,
                "caller_line": call_line, "target_path": target, "condition": "enabled='Y'",
                "condition_path": caller, "condition_line": 4,
                "evidence": [{"path": target, "line": call_line, "role": "caller invocation"}]}
    row = {"id": "auth", "owner": "caller", "kind": "authorization", "text": "An active actor is required.",
           "steps": [], "sources": [{"path": target, "line": call_line}],
           "caller_sources": [{"path": target, "line": call_line}],
           "canonical_source": {"path": target, "line": call_line}, "caller_path": target,
           "caller_line": call_line, "target_path": target, "condition": "enabled='Y'",
           "condition_path": caller, "condition_line": 4, "relationship_role": "authorization dependency"}
    graph = {"nodes": [], "transitions": []}
    note = {"prerequisites": [row], "stages": [], "transactions": [], "outcomes": [],
            "graph_sha256": digest(encode(graph))}
    workflow = {"id": "operation", "page": "operation.html", "preconditions": [row],
                "prerequisites": [relation], "invocation_context": None, "shared_preconditions": [],
                "graph": graph, "narrative": note}
    assets = {"operation.html": b'<h2 id="operation_functional">Processing</h2>'
                              b'<p id="auth">Caller \xc2\xb7 An active actor is required.</p>'
                              b'<a href="SHORT/ACCESS.RPGLE.html#L8">Source</a>'}
    source_inventory = {caller: {n: "line" for n in range(1, 21)}, target: {n: "line" for n in range(1, 4)}}
    result = validate_publication({"preconditions": {"operation": [row]}, "shared": {}, "invocation": {}},
        [workflow], [workflow], assets,
        lambda path, line: f"{path}.html#L{line}" if line in source_inventory.get(path, {}) else None,
        source_lines=source_inventory)
    assert result["status"] == "FAIL"
    assert any("outside source member SHORT/ACCESS.RPGLE" in message for message in result["errors"])
