from copy import deepcopy

from app.functional_workflows import SourceFlow, source_statements
from app.workflow_narratives import (bind_narrative, narrative_facts, numbered_steps, prepare_narrative, unbind_narrative,
                                     validate_narrative)


def workflow(source, kind="RPGLE", caller=False):
    graph = SourceFlow("example", "DEMO.SQLRPGLE", None, [], {}).build(
        source_statements(source.splitlines(), kind), independent_queries=kind == "Db2 SQL")
    return {"id": "example", "graph": graph, "dispatch": [], "prerequisites": [],
            "transaction": {"caller": [{"path": "CALLER"}] if caller else [],
                            "local": [node["id"] for node in graph["nodes"] if node["type"] in {"commit", "rollback"}]}}


def narrative(flow):
    steps = list(numbered_steps(flow))
    return {"workflow": flow["id"], "trigger": "An invocation of this operation.", "prerequisites": [],
            "stages": [{"title": "Make account available", "entry": "The account request is present.",
                        "text": "Insert a pending ACCOUNT row and record its result.",
                        "outcome": "A pending account is written.", "steps": steps}],
            "outcomes": [{"kind": "success", "text": "ACCOUNT now contains a pending entry.", "steps": steps}],
            "transactions": []}


def test_binds_functional_stages_to_preserved_source_steps():
    flow = workflow("**free\nexec sql insert into ACCOUNT values (:id);\nreturn;")
    note = narrative(flow)
    assert validate_narrative(flow, note) == []
    snapshot = deepcopy(flow["graph"])
    bound = bind_narrative(flow, note)
    assert bound["stages"][0]["steps"] == [row["id"] for row in numbered_steps(flow).values()]
    assert unbind_narrative(flow, bound) == note
    assert flow["graph"] == snapshot


def test_rejects_missing_effects_and_fabricated_sources_and_schedules():
    flow = workflow("**free\nexec sql insert into ACCOUNT values (:id);\nreturn;")
    note = narrative(flow)
    note["trigger"] = "Runs nightly at 02:00."
    note["stages"][0]["steps"] = [99]
    note["outcomes"][0]["steps"] = [2]
    problems = validate_narrative(flow, note)
    assert any("outside" in item for item in problems)
    assert any("consequential" in item for item in problems)
    assert any("schedule" in item for item in problems)


def test_requires_real_caller_and_local_transaction_scope():
    flow = workflow("**free\nexec sql insert into ACCOUNT values (:id);\nreturn;", caller=True)
    note = narrative(flow)
    note["transactions"] = [{"text": "This operation commits locally.", "steps": [1]}]
    problems = validate_narrative(flow, note)
    assert any("Caller-owned" in item for item in problems)
    assert any("without a local" in item for item in problems)
    note["transactions"] = [{"text": "The caller owns final commit and rollback.", "steps": [1]}]
    assert validate_narrative(flow, note) == []


def test_independent_query_outputs_and_unverified_invocation():
    flow = workflow("select ID from ACCOUNT where STATUS='X';\nselect STATUS,sum(AMOUNT) from ACCOUNT group by STATUS;", "Db2 SQL")
    note = narrative(flow)
    note["trigger"] = "ad-hoc execution"
    assert any("separate result" in item for item in validate_narrative(flow, note))
    note = prepare_narrative(flow, note)
    note["outcomes"] = [{"kind": "query result", "text": "Returns IDs for matching account rows.", "steps": [1]},
                        {"kind": "query result", "text": "Totals amounts by account status.", "steps": [2]}]
    assert "unverified" in note["trigger"] and validate_narrative(flow, note) == []
    assert narrative_facts(flow)["queries"] == {1: "row selection", 2: "aggregate"}


def test_verified_upstream_line_is_bound_separately_from_local_steps():
    flow = workflow("**free\nexec sql insert into ACCOUNT values (:id);\nreturn;")
    flow["prerequisites"] = [{"caller_path": "ORCHESTRATOR", "caller_line": 54,
                              "target_path": "ACCESS_GATE", "relationship_role": "authorization dependency",
                              "condition": "result='OK'", "condition_path": "ORCHESTRATOR", "condition_line": 54,
                              "evidence": [{"path": "ORCHESTRATOR", "line": 54}]}]
    note = narrative(flow)
    note["prerequisites"] = [{"owner": "caller", "text": "The caller checks the actor's authority first.", "steps": [54]}]
    prepared = prepare_narrative(flow, note)
    assert validate_narrative(flow, prepared) == []
    prerequisite, = bind_narrative(flow, prepared)["prerequisites"]
    assert prerequisite["steps"] == []
    assert prerequisite["caller_sources"] == [{"path": "ORCHESTRATOR", "line": 54}]


def test_job_submission_cannot_be_described_as_a_synchronous_call():
    flow = workflow("PGM\nSBMJOB CMD(CALL PGM(BATCH)) JOBQ(QBATCH)\nENDPGM", "CL")
    note = narrative(flow)
    note["stages"][0]["text"] = "This member asynchronously submits BATCH to the configured job queue."
    note["outcomes"][0]["text"] = "The request is queued."
    assert validate_narrative(flow, note) == []
    note["outcomes"][0]["text"] = "The member synchronously invokes the batch job."
    assert any("synchronous" in item for item in validate_narrative(flow, note))


def test_early_result_cannot_be_grouped_with_a_rejection_receipt():
    source = "**free\nif missing; rc='MISSING'; exec sql rollback; return; endif;\nexec sql commit;\nreturn;"
    graph = SourceFlow("example", "DEMO.SQLRPGLE", None, [], {2: [("rc", "MISSING")]}).build(
        source_statements(source.splitlines(), "RPGLE"))
    flow = {"id": "example", "graph": graph, "dispatch": [], "prerequisites": [],
            "transaction": {"caller": [], "local": ["commit", "rollback"]}}
    note = narrative(flow)
    note["transactions"] = [{"text": "Rollback precedes the immediate return. The normal path commits.",
                             "steps": narrative_facts(flow)["transactions"]}]
    note["outcomes"][0]["text"] = "MISSING causes a rollback, followed by a rejection receipt."
    assert any("terminal result" in problem for problem in validate_narrative(flow, note))
    note["outcomes"][0]["text"] = "MISSING causes a rollback and immediate return."
    assert validate_narrative(flow, note) == []
    note["outcomes"].append({"kind": "rejection", "text": "The rejection receipt records other results. MISSING is not used here.",
                            "steps": [1]})
    assert validate_narrative(flow, note) == []
