from copy import deepcopy
import re

import pytest

from app.functional_workflows import SourceFlow, UnsupportedFlow, graph_issues, source_statements, specialized_action


def graph(source, action=None, kind="RPGLE"):
    return SourceFlow("example", "P", action, [], {}).build(source_statements(source.splitlines(), kind))


def keys(result):
    return {node["id"]: node["statement"] for node in result["nodes"]}


def test_when_alternatives_never_execute_in_sequence():
    source = "**free\nselect;\nwhen act='A'; doA();\nwhen act='B'; doB();\nother; return;\nendsl;\nfinish();\nreturn;"
    result = graph(source)
    labels = keys(result)
    assert all((labels[edge["source"]], labels[edge["target"]]) != ("doA()", "when act='B'") for edge in result["transitions"])
    assert graph_issues(result) == []
    selected = graph(source, ("ACT", "'B'"))
    assert "doB()" in keys(selected).values() and "doA()" not in keys(selected).values()
    assert specialized_action(source_statements(source.splitlines(), "RPGLE"), [{"condition": "act='B'"}]) == ("ACT", "'B'")
    changed = source.replace("select;", "act='A'; select;")
    assert specialized_action(source_statements(changed.splitlines(), "RPGLE"), [{"condition": "act='B'"}]) is None


def test_loop_exit_and_early_failure_keep_distinct_edges():
    source = "**free\ndou finished;\nread();\nif empty; leave; endif;\nif failed; exec sql rollback; return; endif;\nwrite();\nenddo;\nreturn;"
    result = graph(source)
    assert graph_issues(result) == []
    labels = keys(result)
    transitions = {(labels[e["source"]], labels[e["target"]], e["type"]) for e in result["transitions"]}
    assert ("leave", "return", "loop exit") in transitions
    assert ("exec sql rollback", "return", "transaction completion") in transitions
    loop = next(node for node in result["nodes"] if node["type"] == "loop")
    assert loop["test_position"] == "after body"


def test_unsourced_edges_missing_outcomes_and_return_fallthrough_are_rejected():
    reference = graph("**free\nif invalid; return; endif;\nexec sql commit;\nreturn;")
    result = deepcopy(reference)
    decision = next(row for row in result["nodes"] if row["type"] == "decision")
    result["transitions"] = [edge for edge in result["transitions"] if not (
        edge["source"] == decision["id"] and edge["type"] == "conditional true")]
    assert any("decision" in problem for problem in graph_issues(result, reference))
    result = deepcopy(reference)
    first_return = next(row for row in result["nodes"] if row["type"] == "return" and row["source"]["line"] == 2)
    commit = next(row for row in result["nodes"] if row["type"] == "commit")
    result["transitions"].append({"source": first_return["id"], "target": commit["id"], "type": "sequential"})
    assert any("return" in problem for problem in graph_issues(result, reference))
    result = deepcopy(reference)
    result["nodes"][0]["source"] = {"path": "OTHER", "line": 251}
    assert graph_issues(result, reference)
    with pytest.raises(UnsupportedFlow):
        graph("**free\nif invalid; return;")


def test_cobol_when_groups_share_a_single_result_block():
    result = graph("       PROCEDURE DIVISION.\n       EVALUATE TRUE\n         WHEN A = SPACE WHEN B = SPACE\n"
                   "          MOVE 'INVALID' TO RC\n         WHEN C = SPACE MOVE 'MISSING' TO RC\n"
                   "       END-EVALUATE\n       GOBACK.", kind="COBOL")
    assert graph_issues(result) == []
    decisions = [node for node in result["nodes"] if node["type"] == "decision"]
    assert sorted(row["condition"] for row in decisions) == ["(A = SPACE) OR (B = SPACE)", "C = SPACE"]


def test_simple_fixed_rpg_conditions_use_calculation_columns():
    source = "\n".join(f"     C{'':5}{left:14}{opcode:10}{right}" for left, opcode, right in
                       [("STATUS", "IFEQ", "'O'"), ("", "RETURN", ""), ("", "ENDIF", ""), ("", "RETURN", "")])
    result = graph(source, kind="RPG")
    assert [node["condition"] for node in result["nodes"] if node["type"] == "decision"] == ["STATUS = 'O'"]


def test_standalone_sql_queries_remain_independent():
    result = SourceFlow("queries", "P", None, [], {}).build(source_statements(
        ["SELECT id FROM records;", "SELECT id FROM errors;"], "Db2 SQL"), independent_queries=True)
    assert [edge["type"] for edge in result["transitions"] if edge["source"] == result["entry"]] == [
        "independent query", "independent query"]


def test_cl_workflow_uses_shared_continuation_ranges_and_submission_timing():
    source = "PGM\nCALL PGM( +\n RELEASE)\nSBMJOB CMD(CALL PGM( -\n RELEASE)) JOBQ(QBATCH)\nENDPGM"
    statements = source_statements(source.splitlines(), "CL")
    assert [(row.opcode, row.start, row.end) for row in statements] == [
        ("CALL", 2, 3), ("SBMJOB", 4, 5)]
    calls = [{"line": 2, "target": "QRPGLESRC/RELEASE.RPGLE", "match": re.compile("RELEASE")},
             {"line": 4, "target": "QRPGLESRC/RELEASE.RPGLE", "match": re.compile("RELEASE")}]
    result = SourceFlow("cl", "QCLSRC/RUN.CLLE", None, calls, {}).build(statements)
    nodes = sorted((row for row in result["nodes"] if row["type"] == "invocation"),
                   key=lambda row: row["source"]["line"])
    assert [(row["label"], row["source"]["line"], row["source"]["end"]) for row in nodes] == [
        ("Invoke RELEASE", 2, 3), ("Submit job", 4, 5)]


def test_rejects_an_unrelated_call_an_invented_boundary_and_unsourced_timing():
    reference = graph("**free\nexec sql commit;\nreturn;")
    result = deepcopy(reference)
    contact = next(node for node in result["nodes"] if node["type"] == "commit")
    contact["statement"] = "strcmtctl"
    assert any("transaction boundary" in issue for issue in graph_issues(result, reference))
    contact["type"] = "invocation"
    contact["invocations"] = [{"caller": "UNRELATED", "line": 2}]
    assert any("invocation" in issue for issue in graph_issues(result, reference))
    result = deepcopy(reference)
    result["schedule"] = "Every night at 02:00"
    assert graph_issues(result, reference)
