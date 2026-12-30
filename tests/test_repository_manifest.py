from io import BytesIO
from zipfile import ZipFile

from app.agent_validation import completeness_gate, validate_agent_output
from app import agents
from app.discovery import discover
from app.repository_manifest import build_manifest, dependency_graph, with_processing


def source_zip():
    target = BytesIO()
    with ZipFile(target, "w") as archive:
        archive.writestr("rpg/MAIN.RPGLE", "**free\nCALLP WORKER();\n")
        archive.writestr("rpg/WORKER.RPGLE", "**free\nDCL-S X CHAR(1);\n")
        archive.writestr("dds/ORDERS.PF", "A          R ORDERREC\nA            ORDERID 10P 0\n")
        archive.writestr("interfaces/sample.txt", "ORDER|0001\n")
        archive.writestr("misc/readme.unknown", "Additional source notes\n")
        archive.writestr("empty-folder/", b"")
        archive.writestr("operations/source_members.csv", "path,member\nrpg/MAIN.RPGLE,MAIN\n")
    return target.getvalue()


def test_manifest_accounts_for_files_directories_unknown_and_interface_evidence():
    raw = source_zip()
    found = discover(raw)
    manifest = build_manifest(found, raw)
    entries = {row["path"]: row for row in manifest["inventory"]}

    assert manifest["summary"]["inventory_complete"] is True
    assert manifest["summary"]["files_discovered"] == len(found["inventory"])
    assert entries["empty-folder"]["entry_type"] == "directory"
    assert entries["interfaces/sample.txt"]["source_type"] == "Interface sample"
    assert entries["interfaces/sample.txt"]["analysis_eligible"] is True
    assert entries["interfaces/sample.txt"]["primary_agent"] == "A2"
    assert entries["misc/readme.unknown"]["classification_status"] == "UNRESOLVED"
    assert entries["misc/readme.unknown"]["disposition"] == "ELIGIBLE"
    assert entries["operations/source_members.csv"]["disposition"] == "EXCLUDED"
    assert entries["rpg/MAIN.RPGLE"]["evidence_spans"]


def test_dependency_graph_keeps_resolved_and_unresolved_edges_visible():
    graph = dependency_graph({"archive_sha256": "abc", "inventory": [
        {"path": "MAIN", "kind": "RPGLE"}, {"path": "WORKER", "kind": "RPGLE"}],
        "edges": [
            {"id": "E1", "path": "MAIN", "start": 2, "category": "program call",
             "target": "WORKER", "resolved": "WORKER", "resolution": "export candidate"},
            {"id": "E2", "path": "MAIN", "start": 3, "category": "copybook",
             "target": "MISSING", "resolved": "", "resolution": "unresolved"},
            {"id": "E3", "path": "WORKER", "start": 4, "category": "program call",
             "target": "MAIN", "resolved": "MAIN", "resolution": "export candidate"}]})

    assert graph["summary"] == {"nodes": 2, "edges": 3, "resolved_edges": 2,
                                "unresolved_edges": 1, "cycles": 1}
    assert graph["edges"][1]["target"] == "MISSING"
    assert graph["edges"][1]["target_is_export_member"] is False
    assert graph["cycles"] == [["MAIN", "WORKER", "MAIN"]]


def test_agent_validation_checks_citations_and_completeness_gate_separately():
    raw = source_zip()
    found = discover(raw)
    valid = {"claims": [{"section": "programs", "text": "Entry point", "evidence": [found["facts"][0]["id"]]}], "gaps": [], "metrics": {}}
    report = validate_agent_output("A1", valid, found)
    gate = completeness_gate(found, {"A1": {"metrics": {"validation": report}},
                                    "A2": {"metrics": {"validation": {"status": "PASSED"}}}},
                             build_manifest(found, raw))

    assert report["status"] == "PASSED_WITH_LIMITATIONS"
    assert report["semantic_accuracy"] == "UNVERIFIED"
    assert gate["inventory"]["complete"] is True
    assert gate["status"] == "PARTIAL"  # unknown extension and unresolved dependency policy stay explicit
    bad = validate_agent_output("A1", {"claims": [{"evidence": ["not-an-evidence-id"]}], "gaps": []}, found)
    assert bad["status"] == "FAILED"


def test_pre_a3_gate_blocks_missing_or_invalid_agent_validation():
    raw = source_zip()
    found = discover(raw)
    gate = completeness_gate(found, {"A1": {"metrics": {"validation": {"status": "PASSED"}}},
                                    "A2": {"metrics": {}}}, build_manifest(found, raw))

    assert gate["status"] == "BLOCKED"
    assert any("A2 output did not pass" in item for item in gate["blockers"])


def test_dependency_cycle_scan_is_iterative_for_long_component_chains():
    nodes = [{"path": f"P{index}", "kind": "RPGLE"} for index in range(1200)]
    edges = [{"id": f"E{index}", "path": f"P{index}", "start": 1,
              "category": "program call", "target": f"P{index + 1}",
              "resolved": f"P{index + 1}", "resolution": "export candidate"}
             for index in range(1199)]

    graph = dependency_graph({"archive_sha256": "chain", "inventory": nodes, "edges": edges})

    assert graph["summary"]["nodes"] == 1200
    assert graph["summary"]["edges"] == 1199
    assert graph["cycles"] == []


def test_manifest_persists_agent_span_processing_and_citation_outcomes():
    raw = source_zip()
    found = discover(raw)
    manifest = build_manifest(found, raw)
    main = next(row for row in manifest["inventory"] if row.get("path") == "rpg/MAIN.RPGLE")
    evidence_id = main["evidence_spans"][0]["id"]
    updated = with_processing(manifest, {"A1": {"metrics": {"source_processing": {"files": [{
        "path": "rpg/MAIN.RPGLE", "status": "processed", "cited_evidence_spans": 1,
        "evidence_span_status": [{"evidence_id": evidence_id, "status": "PROCESSED"}]}]}}}})
    processed = next(row for row in updated["inventory"] if row.get("path") == "rpg/MAIN.RPGLE")

    assert processed["evidence_processing"]["A1"] == "processed"
    assert processed["semantic_analysis"]["A1"] == "CITED_UNVERIFIED"
    assert processed["evidence_spans"][0]["processing"]["A1"] == "PROCESSED"


def test_synthetic_deterministic_a1_a2_a3_analysis_and_validation(monkeypatch):
    raw = source_zip()
    found = discover(raw)
    found["repository_manifest"] = build_manifest(found, raw)
    found["dependency_graph"] = dependency_graph(found)
    monkeypatch.setattr(agents, "AGENT_RUNTIME", "deterministic")

    a1 = agents.run_agent("A1", found, [], "synthetic validation")
    a2 = agents.run_agent("A2", found, [], "synthetic validation")
    gate = completeness_gate(found, {"A1": a1, "A2": a2}, found["repository_manifest"])
    a3 = agents.run_agent("A3", found, [a1, a2], "synthetic validation")

    assert a1["metrics"]["validation"]["status"] in {"PASSED_WITH_LIMITATIONS", "INCOMPLETE"}
    assert a2["metrics"]["validation"]["status"] in {"PASSED_WITH_LIMITATIONS", "INCOMPLETE"}
    assert gate["inventory"]["complete"] is True
    assert gate["status"] == "PARTIAL"  # deterministic citation checks do not certify full semantics
    assert a3["metrics"]["validation"]["status"] in {"PASSED_WITH_LIMITATIONS", "INCOMPLETE"}
