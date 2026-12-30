from copy import deepcopy
import json
from pathlib import Path
from zipfile import ZipFile

from app.calculation_control import boolean_shape, narrative_conflicts, source_control, validate_control
from app.calculations import calculation_sites
from scripts.calculation_scenarios import outcome


def benchmark_control(member, kind, selected=None):
    source = Path(__file__).resolve().parent / "fixtures" / "AS400_CLMAPP_Synthetic_Source.zip"
    with ZipFile(source) as archive:
        path, = [name for name in archive.namelist() if name.rsplit("/", 1)[-1] == member]
        lines = archive.read(path).decode("utf-8-sig").splitlines()
    sites = calculation_sites(path, kind, lines)
    return source_control(lines, kind, [site for site in sites if selected is None or site["line"] in selected])


def test_issuance_order_and_return_codes_cannot_be_rearranged():
    control = benchmark_control("CLMPAYI.SQLRPGLE", "SQLRPGLE")
    assert [(row["line"], row["result"], row["disposition"]) for row in control["guards"]] == [
        (23, "NORESERVE", "return"), (24, "ASSESSCAP", "return"), (25, "IFLIMIT", "return")]
    assert validate_control(control, control, [(23, 25)]) == []
    wrong = deepcopy(control)
    wrong["guards"].insert(0, wrong["guards"].pop(2))
    assert validate_control(control, wrong, [(23, 25)])
    wrong = deepcopy(control)
    wrong["guards"][0]["condition"] = "paid+amt>=reserve"
    assert validate_control(control, wrong, [(23, 25)])


def test_authorization_escalates_and_validates_approver_before_rejecting():
    control = benchmark_control("CLMAUTH.SQLRPGLE", "SQLRPGLE")
    assert [(row["line"], row["result"], row["disposition"]) for row in control["guards"]] == [
        (21, None, "branch"), (22, "APPROVAL", "return"), (24, "APPROVAL", "return"),
        (25, "APPROVAL", "assign")]
    assert all(row["parents"][-1] == 21 for row in control["guards"][1:])
    assert control["guards"][0]["statements"][0]["line"] == 23
    assert validate_control(control, control, [(21, 22), (24, 25)])
    assert validate_control(control, control, [(21, 25)]) == []
    wrong = deepcopy(control)
    wrong["guards"][0].update(result="APPROVAL", disposition="return")
    wrong["guards"][2]["result"] = "SQLERROR"
    assert validate_control(control, wrong, [(21, 25)])


def test_reconciliation_requires_the_full_predicate():
    control = benchmark_control("RECON.SQL", "Db2 SQL", {3})
    predicate, = control["predicates"]
    assert predicate["line"] == 3 and predicate["end"] == 5
    boolean = predicate["boolean"]
    assert boolean["operator"] == "OR"
    assert len(boolean["operands"]) == 3
    assert "AND P.PAYSTAT" in boolean["operands"][0]["condition"]
    assert validate_control(control, control, [(3, 5)]) == []
    wrong = deepcopy(control)
    wrong["predicates"][0]["predicate"] = boolean["operands"][0]["condition"]
    assert validate_control(control, wrong, [(3, 5)])
    wrong["predicates"][0]["predicate"] = predicate["predicate"].replace(" OR ", " AND ")
    assert validate_control(control, wrong, [(3, 5)])


def test_boolean_precedence_with_case_between_not_and_subquery():
    tree = boolean_shape("A BETWEEN 1 AND 3 OR NOT (B AND C) AND CASE WHEN D OR E THEN 1 END = 1 "
                         "AND X=(SELECT Y FROM T WHERE T.ID=O.ID OR T.FLAG=0)")
    assert tree["operator"] == "OR"
    assert tree["operands"][0]["condition"] == "A BETWEEN 1 AND 3"
    right = tree["operands"][1]
    assert right["operator"] == "AND"
    assert right["operands"][0]["operator"] == "NOT"
    assert right["operands"][0]["operands"][0]["operator"] == "AND"
    assert len(right["operands"]) == 3


def test_benchmark_scenario_outcomes_and_negative_narratives():
    fixture = json.loads((Path(__file__).parent / "fixtures/calculation-accuracy-scenarios.json").read_text())
    controls = [benchmark_control(case["member"], kind, set(case["lines"]) or None)
                for case, kind in zip(fixture, ("SQLRPGLE", "SQLRPGLE", "Db2 SQL"), strict=True)]
    assert all(outcome(control, case) == case["outcome"] for control, suite in zip(controls, fixture, strict=True)
               for case in suite["cases"])
    assert narrative_conflicts(controls[0], {"steps": ["Return IFLIMIT.", "Return NORESERVE.", "Return ASSESSCAP."]})
    assert narrative_conflicts(controls[1], {"outputs": ["rc set to 'APPROVAL' when escalation is required."]})
    assert narrative_conflicts(controls[1], {"outputs": ["OK represents successful authorization without escalation."]})
    assert not narrative_conflicts(controls[1], {"outputs": ["The routine returns OK if the independent approver passes."]})
    assert narrative_conflicts(controls[2], {"branches": [
        {"condition": "Paid amount matches issued payments", "action": "No row is returned."}]})
    assert narrative_conflicts(controls[2], {"branches": [
        {"condition": "Reserve below paid", "action": "If the prior operand was false, evaluate this test."}]})
    assert not narrative_conflicts(controls[2], {"branches": [
        {"condition": "All three predicates are false", "action": "No row is returned."}]})
