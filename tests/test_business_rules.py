from copy import deepcopy
from pathlib import PurePosixPath

from app.business_rule_evidence import FlowEvidence, branch_errors, default_arm, qualify_decisions
from app.business_rules import build_catalog, classify, reconcile, validate_catalog
from app.functional_workflows import SourceFlow, source_statements
from app.rule_correlations import keyed_iteration


def build_example():
    path = "WAREHOUSE/QRPGLESRC/RELEASE.SQLRPGLE"
    source = {path: {1: "if quarantineFlag = 'Y';", 2: "    status = 'HOLD';", 3: "endif;"}}
    claim = {"id": "finding-1", "heading": "Business validation rules",
             "text": "Quarantined stock stays on hold.",
             "detail": {"kind": "business policy", "purpose": "Hold quarantined stock before allocation",
                        "branches": [{"condition": "quarantineFlag = 'Y'", "action": "Set status to HOLD",
                                      "outcome": "Stock remains on hold"}]}}
    doc = {"sections": [{"claims": [claim]}], "traceability": [{"claim_id": claim["id"], "evidence": [
        {"path": path, "verification": "verified snapshot", "start": 1, "end": 3,
         "locations": [{"start": 1, "end": 3, "role": "direct"}]}]}],
        "rules": {"rule-original": {"claim_ids": [claim["id"]]}},
        "features": [{"id": "stock-policy", "name": "Stock disposition", "kind": "business", "rules": [claim["id"]]}],
        "edges": [], "data_access": [], "developer_maintenance": {"troubleshooting": []}}
    modules = [{"id": "warehouse", "name": "Warehouse", "page": "warehouse.html"}]
    operations = [{"id": "allocate", "module_id": "warehouse", "title": "Allocate stock", "implementing_source_members": [path],
                   "location": "warehouse.html#allocate", "findings": [claim["id"]]}]
    catalog = build_catalog(doc, modules, operations, source, {path: {"kind": "SQLRPGLE", "member": "RELEASE"}},
                            lambda p: PurePosixPath(p).stem + ".html", lambda p, n: f"source.html#L{n}", {})
    return catalog, doc, source


def test_source_projection_for_non_benchmark_quarantine_policy():
    catalog, _, _ = build_example()
    rule, = catalog["rules"]
    assert rule["id"] == "rule-original"
    assert rule["title"] == "Hold quarantined stock before allocation"
    assert rule["operations"][0]["id"] == "allocate"
    assert rule["capabilities"][0]["name"] == "Stock disposition"
    assert rule["decisions"][0]["outcome"] == "Stock remains on hold"
    assert rule["evidence"][0]["last"] == "source.html#L3"
    assert rule["field_status"]["formulas"] == "not evidenced"


def test_system_error_is_technical_even_when_authored_as_business_policy():
    claim = {"heading": "SQL retrieval error", "text": "Rollback on an SQL error.", "detail": {
        "kind": "business policy", "branches": [{"condition": "SQLCODE < 0", "action": "Rollback"}]}}
    label, _ = classify([claim], [{"role": "direct"}], [])
    assert label == "technical processing and error handling"
    assert classify([claim], [{"role": "context"}], [])[0] == "unresolved"


def test_duplicate_detection_flags_overlapping_equivalent_decisions_but_keeps_ids():
    catalog, _, _ = build_example()
    direct, = catalog["rules"]
    plausible = {**deepcopy(direct), "id": "rule-copy"}
    separate = {**deepcopy(direct), "id": "rule-separate", "evidence": [
        {**direct["evidence"][0], "start": 6, "end": 9}]}
    reviewed = reconcile([direct, plausible, separate])
    assert [candidate["ids"] for candidate in reviewed["duplicate_candidates"]] == [["rule-copy", "rule-original"]]
    assert len(reviewed["rules"]) == 3


def test_titled_rule_consolidation_requires_shared_scope_and_related_explanatory_detail():
    from app.business_rules import same_decision_scope

    common = {"comparison_title": "Validate submitted record", "operations": [{"id": "op-generic"}],
              "implementations": [{"path": "GENERIC/PROGRAM.SQLRPGLE"}], "decisions": [],
              "evidence": [{"role": "direct", "path": "GENERIC/PROGRAM.SQLRPGLE", "start": 4, "end": 12}]}
    first = {**common, "summary": ["Validate submitted record against owner and state before update"]}
    duplicate = {**common, "summary": ["Validate submitted record using owner and state checks before applying update"]}
    assert same_decision_scope(first, duplicate)
    duplicate["summary"] = first["summary"]
    assert same_decision_scope(first, duplicate) is None


def test_atomic_consolidation_retains_previous_id_and_combines_findings():
    catalog, _, _ = build_example()
    primary, = catalog["rules"]
    primary["decisions"][0]["action"] = "Set status to 'HOLD' and return"
    primary["return_codes"] = [{"path": primary["implementations"][0]["path"], "line": 2, "code": "HOLD"}]
    duplicate = {**deepcopy(primary), "id": "rule-previous", "findings": [{"id": "finding-2"}]}
    result = reconcile([primary, duplicate])
    assert result["aliases"] == {"rule-previous": "rule-original"}
    assert [f["id"] for f in result["rules"][0]["findings"]] == ["finding-1", "finding-2"]


def test_exact_local_result_never_substitutes_an_unverified_outcome():
    path = "RELEASE.SQLRPGLE"
    lines = ["**free", "if qty<0; result='HOLD'; return; endif;"]
    source = {path: dict(enumerate(lines, 1))}
    graph = SourceFlow("warehouse", path, None, [], {2: [("result", "HOLD")]}).build(source_statements(lines, "RPGLE"))
    claim = {"id": "finding", "text": "Quantity is negative."}
    range_ = {"path": path, "member": "release.html", "first": "source.html#L2", "start": 2, "end": 2,
              "findings": [claim["id"]], "role": "direct"}
    decisions = [{"id": key, "condition": "qty<0", "action": action, "outcome": None,
                  "findings": [claim["id"]], "evidence": ["source.html#L2"]}
                 for key, action in [("verified", "result='HOLD'; return"), ("unsupported", "result='RELEASE'; return")]]
    confirmed, unsupported = qualify_decisions("rule", decisions, [claim], [range_],
        [{"path": path, "graph": graph}], source, lambda p, n: f"source.html#L{n}")
    assert confirmed["outcome_status"] == "source verified"
    assert confirmed["outcome_evidence"] == ["source.html#L2"]
    assert confirmed["outcome"] == "Assigns result HOLD. Returns from this program."
    assert unsupported["outcome"] == "not evidenced"
    assert unsupported["outcome_reason"]


def test_repeated_sql_condition_cannot_borrow_another_branch_effect():
    path = "SHIPPROG.SQLRPGLE"
    lines = ["**free", "dou *inlr;", "exec sql insert into STOCKJOB values (:crate);",
             "if sqlcode<>0; message='write rejected'; exec sql rollback; iter; endif;",
             "exec sql commit;", "if sqlcode<>0; message='commit rejected'; exec sql rollback; iter; endif;",
             "enddo;", "return;"]
    graph = SourceFlow("shipping", path, None, [], {}).build(source_statements(lines, "RPGLE"))
    workflow = {"id": "shipping", "path": path, "graph": graph}
    refs = [{"path": path, "member": "shipping.html", "first": "source.html#L2", "start": 2, "end": 8,
             "findings": ["warehouse"], "role": "direct"}]
    url = lambda p, n: f"source.html#L{n}"
    decisions = [{"id": operation, "condition": f"sqlcode<>0 after {operation}",
                  "action": f"message='{message}'; exec sql rollback; iter",
                  "outcome": None, "findings": ["warehouse"], "evidence": []}
                 for operation, message in (("INSERT", "write rejected"), ("COMMIT", "commit rejected"))]
    first, second = qualify_decisions("shipping", decisions, [{"id": "warehouse", "text": ""}], refs,
                                     [workflow], {path: dict(enumerate(lines, 1))}, url)
    proof = {"shipping": FlowEvidence(workflow)}
    assert "write rejected" in first["outcome"] and "commit rejected" not in first["outcome"]
    assert "commit rejected" in second["outcome"] and "write rejected" not in second["outcome"]
    assert not branch_errors(second, proof, url)
    wrong_origin = {**second, "sql_origin": first["sql_origin"]}
    assert branch_errors(wrong_origin, proof, url)
    second["branch_paths"][0]["effects"] = first["branch_paths"][0]["effects"]
    assert branch_errors(second, proof, url)


def test_default_selector_requires_the_complete_source_bound_value_set():
    path = "BINROUTE.SQLRPGLE"
    lines = ["**free", "exec sql select ZONE into :slot from PALLETS;", "select;",
             "when slot='A1'; destination=forwardSlot;", "when slot='B2'; destination=returnSlot;",
             "other; result='MANUAL'; return;", "endsl;", "return;"]
    graph = SourceFlow("warehouse-route", path, None, [], {6: [("result", "MANUAL")]}).build(
        source_statements(lines, "RPGLE"))
    flow = FlowEvidence({"id": "warehouse-route", "path": path, "graph": graph})
    marker = next(n for n in flow.nodes.values() if (n["statement"] or "").casefold() == "other")
    assert [n["statement"] for n in default_arm(flow, marker, "ZONE not in ('A1','B2')")] == [
        "other", "result='MANUAL'", "return"]
    assert not default_arm(flow, marker, "ZONE not in ('A1')")
    assert not default_arm(flow, marker, "UNRELATED not in ('A1','B2')")


def test_keyed_iteration_requires_linked_declaration_and_repeated_read():
    p, lf = "warehouse/COUNT.RPGLE", "warehouse/SLOTVIEW.LF"
    lines = ["**free", "dcl-f SLOTVIEW keyed usage(*input);", "setll ('Q') SLOTVIEW;",
             "reade ('Q') SLOTVIEW;", "dow not %eof(SLOTVIEW);", "write TALLY;",
             "reade ('Q') SLOTVIEW;", "enddo;", "return;"]
    sources = {p: dict(enumerate(lines, 1)), lf: {1: "     A          K BINCLASS"}}
    graph = SourceFlow("inventory", p, None, [], {}).build(source_statements(lines, "RPGLE"))
    proof = keyed_iteration(FlowEvidence({"id": "inventory", "graph": graph}), p, lf, sources)
    assert proof["keys"] == ["BINCLASS"]
    assert proof["output"] == ["write TALLY"]
    assert not keyed_iteration(FlowEvidence({"id": "inventory", "graph": graph}), p, "warehouse/WRONG.LF", sources)


def test_sql_else_if_keeps_the_lookup_whose_status_it_tests():
    from app.business_rule_sql import context

    path = "LOADING.SQLRPGLE"
    lines = ["**free", "exec sql select GATE into :g from DOCKS;",
             "if sqlcode<>0; status='STOP'; return; endif;",
             "exec sql select CRATE into :c from STOCKBINS;",
             "if sqlcode=100; status='EMPTY'; return;",
             "elseif sqlcode<>0; status='STOP'; return; endif;", "return;"]
    graph = SourceFlow("loading", path, None, [], {3: [("status", "STOP")], 5: [("status", "EMPTY")],
                                                 6: [("status", "STOP")]}).build(source_statements(lines, "RPGLE"))
    flow = FlowEvidence({"id": "loading", "graph": graph})
    guards = {n["source"]["line"]: n for n in flow.nodes.values() if n.get("condition")}
    assert {line: context(flow, guard)["targets"] for line, guard in guards.items()} == {
        3: ["DOCKS"], 5: ["STOCKBINS"], 6: ["STOCKBINS"]}


def test_merged_sql_diagnostic_retains_each_reaching_origin_and_action_path():
    from app.business_rule_evidence import FlowEvidence
    from app.business_rule_sql import origins

    def node(ident, line, kind, statement="", condition=None):
        return {"id": ident, "type": kind, "statement": statement, "condition": condition,
                "result": None, "source": {"path": "GENERIC.SQLRPGLE", "line": line, "end": line}}

    rows = [node("dispatch", 1, "decision", "if action='OPEN'", "action='OPEN'"),
            node("open_sql", 2, "activity", "exec sql update RECORDS set STATE='O'"),
            node("other_action", 3, "decision", "when action='CLOSE'", "action='CLOSE'"),
            node("close_sql", 4, "activity", "exec sql update RECORDS set STATE='C'"),
            node("unrelated", 5, "activity", "exec sql insert into AUDITLOG values (:id)"),
            node("guard", 6, "decision", "if sqlcode<>0", "sqlcode<>0"),
            node("error", 7, "failure", "result='SQLERROR'"), node("done", 8, "return", "return")]
    edges = [{"source": "dispatch", "target": "open_sql", "type": "conditional true"},
             {"source": "dispatch", "target": "other_action", "type": "conditional false"},
             {"source": "other_action", "target": "close_sql", "type": "conditional true"},
             {"source": "other_action", "target": "unrelated", "type": "conditional false"},
             {"source": "unrelated", "target": "done", "type": "sequential"},
             {"source": "open_sql", "target": "guard", "type": "sequential"},
             {"source": "close_sql", "target": "guard", "type": "sequential"},
             {"source": "guard", "target": "error", "type": "conditional true"},
             {"source": "guard", "target": "done", "type": "conditional false"}]
    flow = FlowEvidence({"id": "generic-flow", "graph": {"nodes": rows, "transitions": edges}})
    guard = flow.nodes["guard"]
    analysis = origins(flow, guard)
    found = analysis["origins"]
    assert {row["origin"]["line"] for row in found} == {2, 4}
    branches = {row["origin"]["line"]: row["origin"]["path_conditions"] for row in found}
    assert any("action='OPEN'" in condition for condition in branches[2])
    assert any("action='CLOSE'" in condition for condition in branches[4])
    assert all("AUDITLOG" not in str(row) for row in found)
    assert analysis["coverage"]["complete"]


def test_sql_diagnostic_reports_a_branch_that_bypasses_all_sql():
    from app.business_rule_evidence import FlowEvidence
    from app.business_rule_sql import association_status, origins

    def node(ident, line, kind, statement="", condition=None):
        return {"id": ident, "type": kind, "statement": statement, "condition": condition,
                "result": None, "source": {"path": "GENERIC/WRITE.RPGLE", "line": line, "end": line}}

    rows = [node("dispatch", 1, "decision", "if action='WRITE'", "action='WRITE'"),
            node("insert", 2, "activity", "exec sql insert into RECORDS values (:item)"),
            node("skip", 3, "activity", "status='SKIPPED'"),
            node("diagnostic", 4, "decision", "if SQLCODE<>0", "SQLCODE<>0")]
    edges = [{"source": "dispatch", "target": "insert", "type": "conditional true"},
             {"source": "dispatch", "target": "skip", "type": "conditional false"},
             {"source": "insert", "target": "diagnostic", "type": "sequential"},
             {"source": "skip", "target": "diagnostic", "type": "sequential"}]
    flow = FlowEvidence({"id": "write", "graph": {"nodes": rows, "transitions": edges}})
    result = origins(flow, flow.nodes["diagnostic"])
    assert [row["origin"]["line"] for row in result["origins"]] == [2]
    assert len(result["coverage"]["paths_without_origin"]) == 1
    assert not result["coverage"]["complete"]
    assert association_status(False, 0, result["coverage"]["complete"]) == "QUALIFIED"


def test_sql_origin_flow_preserves_earlier_definition_on_bypass_and_new_definition_on_other_branch():
    from app.business_rule_evidence import FlowEvidence
    from app.business_rule_sql import origins

    def node(ident, line, kind, statement="", condition=None):
        return {"id": ident, "type": kind, "statement": statement, "condition": condition,
                "result": None, "source": {"path": "INVENTORY/ROUTE.RPGLE", "line": line, "end": line}}

    rows = [node("first", 1, "activity", "exec sql select FLAG into :flag from PROFILE"),
            node("choice", 2, "decision", "if route='FAST'", "route='FAST'"),
            node("second", 3, "activity", "exec sql update INVENTORY set STATE='F'"),
            node("diagnostic", 4, "decision", "if SQLCODE<>0", "SQLCODE<>0")]
    edges = [{"source": "first", "target": "choice", "type": "sequential"},
             {"source": "choice", "target": "second", "type": "conditional true"},
             {"source": "choice", "target": "diagnostic", "type": "conditional false"},
             {"source": "second", "target": "diagnostic", "type": "sequential"}]
    flow = FlowEvidence({"id": "route", "graph": {"nodes": rows, "transitions": edges}})
    result = origins(flow, flow.nodes["diagnostic"])
    assert {row["origin"]["line"] for row in result["origins"]} == {1, 3}
    assert result["coverage"]["complete"]
    assert any("NOT (route='FAST')" in str(row["diagnostic_path_conditions"])
               for row in result["origins"] if row["origin"]["line"] == 1)


def test_sql_origin_excludes_a_returning_branch_and_prior_handled_error_path():
    from app.business_rule_evidence import FlowEvidence
    from app.business_rule_sql import origins

    def node(ident, line, kind, statement="", condition=None):
        return {"id": ident, "type": kind, "statement": statement, "condition": condition,
                "result": None, "source": {"path": "GENERIC/IMPORT.RPGLE", "line": line, "end": line}}

    rows = [node("first", 1, "activity", "exec sql select ITEM into :item from QUEUE"),
            node("handled_check", 2, "decision", "if SQLCODE=100", "SQLCODE=100"),
            node("handled", 3, "failure", "result='EMPTY'"), node("returned", 4, "return", "return"),
            node("second", 5, "activity", "exec sql update JOBS set STATE='R'"),
            node("later_check", 6, "decision", "if SQLCODE<>0", "SQLCODE<>0")]
    edges = [{"source": "first", "target": "handled_check", "type": "sequential"},
             {"source": "handled_check", "target": "handled", "type": "conditional true"},
             {"source": "handled", "target": "returned", "type": "sequential"},
             {"source": "handled_check", "target": "second", "type": "conditional false"},
             {"source": "second", "target": "later_check", "type": "sequential"}]
    flow = FlowEvidence({"id": "import", "graph": {"nodes": rows, "transitions": edges}})
    result = origins(flow, flow.nodes["later_check"])
    assert [row["origin"]["line"] for row in result["origins"]] == [5]
    assert result["coverage"]["complete"]
    assert result["coverage"]["excluded_terminating_paths"]


def test_sql_origin_worklist_converges_on_a_loop_without_claiming_missing_paths_are_covered():
    from app.business_rule_evidence import FlowEvidence
    from app.business_rule_sql import origins

    def node(ident, line, kind, statement="", condition=None):
        return {"id": ident, "type": kind, "statement": statement, "condition": condition,
                "result": None, "source": {"path": "WAREHOUSE/SCAN.RPGLE", "line": line, "end": line}}

    rows = [node("initial", 1, "activity", "exec sql select ZONE into :zone from BINS"),
            node("loop", 2, "loop", "dow moreRows", "moreRows"),
            node("read", 3, "activity", "exec sql select ITEM into :item from STOCK"),
            node("diagnostic", 4, "decision", "if SQLCODE<>0", "SQLCODE<>0")]
    edges = [{"source": "initial", "target": "loop", "type": "sequential"},
             {"source": "loop", "target": "read", "type": "conditional true"},
             {"source": "read", "target": "loop", "type": "sequential"},
             {"source": "loop", "target": "diagnostic", "type": "conditional false"}]
    flow = FlowEvidence({"id": "scan", "graph": {"nodes": rows, "transitions": edges}})
    result = origins(flow, flow.nodes["diagnostic"])
    assert {row["origin"]["line"] for row in result["origins"]} == {1, 3}
    assert result["coverage"]["cycle_edges_examined"] > 0
    assert result["coverage"]["complete"]
    assert result["coverage"]["paths_without_origin"] == []


def test_sql_validation_never_calls_unresolved_origins_a_full_pass():
    from app.business_rule_sql import association_status

    assert association_status(False, 0) == "PASS"
    assert association_status(True, 0) == "QUALIFIED"
    assert association_status(False, 1) == "FAIL"


def test_keyed_report_selection_is_not_counted_as_business_policy_without_policy_logic():
    from app.business_rules import BUSINESS, TECHNICAL, reclassify_keyed_selection

    rule = {"classification": "business policy and eligibility", "keyed_selection": {"file": "SOURCE_DRIVEN"},
            "decisions": [{"condition_status": "keyed iteration", "outcome_status": "source verified"}],
            "operations": [], "evidence": [], "workflows": [], "summary": [], "capabilities": []}
    assert reclassify_keyed_selection(rule)
    assert rule["classification"] == "data access and reporting selection"
    assert rule["classification"] in TECHNICAL and rule["classification"] not in BUSINESS
    rule["decisions"].append({"condition_status": "accepted finding", "outcome_status": "accepted finding"})
    assert not reclassify_keyed_selection(rule)


def test_catalog_validation_rejects_unsupported_links_and_rendered_rules():
    catalog, doc, source = build_example()
    rule, = catalog["rules"]
    decision, = rule["decisions"]
    page = catalog["entry"]
    anchors = f'<h3 id="{rule["id"]}" data-rule-field="{rule["id"]}-title">{rule["title"]}</h3>'
    anchors += f'<p data-rule-field="{rule["id"]}-classification">{rule["classification"]}</p>'
    for key in ("scope", "scope_reason", "capability_reason"):
        anchors += f'<p data-rule-field="{rule["id"]}-{key.replace("_", "-")}">{rule[key]}</p>'
    anchors += f'<p data-rule-field="{rule["id"]}-summary-0">{rule["summary"][0]}</p>'
    anchors += f'<p data-rule-field="{rule["id"]}-intent">{rule["intent"][0]}</p>'
    anchors += "".join(f'<p data-rule-field="{decision["id"]}-{key}">{decision[key]}</p>'
                       for key in ("condition", "action", "outcome", "outcome_reason", "caller_effect"))
    link = lambda href: f'<a href="{href}">Reference</a>'
    assets = {page: (anchors + "".join(link(href) for href in (
        "source.html#L1", "source.html#L3", "RELEASE.html", "warehouse.html", "warehouse.html#allocate"))).encode(),
        "source.html": b'<p id="L1"></p><p id="L3"></p>',
        "warehouse.html": ('<p id="allocate"></p>' + link(rule["url"])).encode(),
        "RELEASE.html": link(rule["url"]).encode()}

    def check(bundle, model=catalog):
        return validate_catalog(model, doc["rules"], bundle, source, {"warehouse"}, {"allocate"})

    assert check(assets)["status"] == "PASS"
    assert check({**assets, "RELEASE.html": b""})["status"] == "FAIL"
    assert check({**assets, page: assets[page].replace(b"Stock remains on hold", b"Stock is released")})["status"] == "FAIL"
    no_outcome = deepcopy(catalog)
    no_outcome["rules"][0]["decisions"][0]["outcome"] = None
    assert check(assets, no_outcome)["status"] == "FAIL"
    changed = deepcopy(catalog)
    changed["rules"][0]["evidence"][0]["start"] = -1
    assert check(assets, changed)["status"] == "FAIL"
