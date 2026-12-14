from copy import deepcopy
from pathlib import PurePosixPath

from app.business_rule_evidence import qualify_decisions
from app.business_rules import build_catalog, classify, reconcile, validate_catalog
from app.functional_workflows import SourceFlow, source_statements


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
