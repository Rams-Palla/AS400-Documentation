from io import BytesIO
from zipfile import ZipFile

from app.agent_validation import completeness_gate, validate_agent_output
from app import agents, stage
from app.source_evidence import SourceEvidence
from app.discovery import SOURCE_BOUNDARY_FILE, discover
from app.intake import snapshot
from app.repository_manifest import assigned, build_manifest, dependency_graph, with_processing
from app.dependency_reconciliation import statement_sites
from app.store import digest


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


def declared_zip(files):
    target = BytesIO()
    with ZipFile(target, "w") as archive:
        for path, content in files.items():
            archive.writestr(path, content)
    return target.getvalue()


def test_cross_role_routing_covers_unrecognized_sql_and_program_operations():
    raw = declared_zip({
        "S/RULE.SQL": "CREATE PROCEDURE R() LANGUAGE SQL BEGIN CASE WHEN 1 = 1 THEN SET X = 2; END CASE; END;\n",
        "R/DATA.RPGLE": "**free\nexec sql merge into ledger using :payload on key = :id;\n",
        "C/MESSAGE.CLLE": "PGM\nDCL VAR(&PAYLOAD) TYPE(*CHAR) LEN(100)\nSNDPGMMSG MSG(&PAYLOAD)\nENDPGM\n",
    })
    found = discover(raw)
    manifest = build_manifest(found, raw)
    found["repository_manifest"] = manifest
    rows = {row["path"]: row for row in manifest["inventory"] if row["entry_type"] == "file"}
    assert rows["S/RULE.SQL"]["responsibilities"] == {"A2": ["database"]}
    assert rows["S/RULE.SQL"]["processing_roles"] == ["A1", "A2"]
    for path in ("R/DATA.RPGLE", "C/MESSAGE.CLLE"):
        assert "A2" not in rows[path]["responsibilities"]
        assert rows[path]["processing_roles"] == ["A1", "A2"]
    sources = SourceEvidence(raw, found)
    try:
        for role in ("A1", "A2"):
            scopes = [context.scope for context in agents.source_contexts(found, sources, "", [], role)]
            assert sorted(scopes) == sorted(rows)
            assert all(assigned(sources, path, role) for path in rows)
    finally:
        sources.files.close()


def test_cross_role_routing_does_not_duplicate_existing_assignments():
    raw = declared_zip({"R/KNOWN.RPGLE": "**free\ndcl-f FILE1 disk;\ndcl-pi *n;\nend-pi;\n"})
    found = discover(raw)
    manifest = build_manifest(found, raw)
    found["repository_manifest"] = manifest
    row = next(row for row in manifest["inventory"] if row["entry_type"] == "file")
    assert row["processing_roles"] == ["A1", "A2"]
    assert row["responsibilities"]["A2"] == ["interfaces", "database"]
    sources = SourceEvidence(raw, found)
    try:
        for role in ("A1", "A2"):
            assert len(list(agents.source_contexts(found, sources, "", [], role))) == 1
    finally:
        sources.files.close()


def test_native_rpg_key_operands_mutations_and_printer_formats_resolve_by_declaration():
    raw = declared_zip({
        "R/NATIVE.RPGLE": "**free\ndcl-f STOCK disk;\ndcl-f REPORTP printer;\n"
        "chain(e) (id : area) STOCK;\nsetll id STOCK;\nreade(e) id STOCK;\n"
        "write STOCKR;\nwrite STOCKR;\nupdate STOCKR;\ndelete STOCKR;\nwrite PRINTROW;\n",
        "D/STOCK.PF": "     A          R STOCKR\n",
        "D/REPORTP.PRTF": "     A          R PRINTROW\n",
    })
    edges = [row for row in discover(raw)["edges"] if row["path"] == "R/NATIVE.RPGLE"]
    assert [(row["start"], row["category"], row["target"], row["resolved"]) for row in edges[2:]] == [
        (4, "record I/O", "STOCK", "D/STOCK.PF"),
        (5, "record I/O", "STOCK", "D/STOCK.PF"),
        (6, "record I/O", "STOCK", "D/STOCK.PF"),
        (7, "record write", "STOCKR", "D/STOCK.PF"),
        (8, "record write", "STOCKR", "D/STOCK.PF"),
        (9, "record update", "STOCKR", "D/STOCK.PF"),
        (10, "record delete", "STOCKR", "D/STOCK.PF"),
        (11, "printer write", "PRINTROW", "D/REPORTP.PRTF"),
    ]
    assert not any(row["target"] in {"ID", "AREA"} for row in edges)


def test_jfile_all_operands_sql_access_paths_and_routine_calls_preserve_qualification():
    raw = declared_zip({
        "D/JOINED.LF": "     A          R JOINR JFILE(LIBA/CUSTOMER LIBB/CUSTOMER)\n",
        "LIBA/CUSTOMER.PF": "     A          R CUSTA\n",
        "LIBB/CUSTOMER.PF": "     A          R CUSTB\n",
        "R/AMBIG.RPGLE": "**free\ndcl-f CUSTOMER disk;\nread CUSTOMER;\n",
        "S/DECL.SQL": "CREATE TABLE APP.BASE (ID INTEGER);\nCREATE VIEW V AS SELECT ID FROM APP.BASE;\n"
        "CREATE INDEX IX ON APP.BASE (ID);\nCREATE PROCEDURE APP.DOIT() LANGUAGE SQL BEGIN ATOMIC END;\n"
        "CALL APP.DOIT();\n",
    })
    edges = discover(raw)["edges"]
    def sites(path, category):
        return [(row["start"], row["target"], row["resolution"], row["resolved"])
                for row in edges if row["path"] == path and row["category"] == category]
    assert sites("D/JOINED.LF", "logical file base") == [
        (1, "LIBA/CUSTOMER", "export candidate", "LIBA/CUSTOMER.PF"),
        (1, "LIBB/CUSTOMER", "export candidate", "LIBB/CUSTOMER.PF")]
    assert sites("R/AMBIG.RPGLE", "record I/O") == [(3, "CUSTOMER", "ambiguous", "")]
    assert sites("S/DECL.SQL", "SQL call") == [(5, "APP.DOIT", "export candidate", "S/DECL.SQL")]
    assert sites("S/DECL.SQL", "SQL view base") == [(2, "APP.BASE", "export candidate", "S/DECL.SQL")]
    assert sites("S/DECL.SQL", "SQL index base") == [(3, "APP.BASE", "export candidate", "S/DECL.SQL")]


def boundary_gate(found, manifest):
    analysis = {role: {"metrics": {"validation": {"status": "PASSED"}}} for role in ("A1", "A2")}
    return completeness_gate(found, analysis, manifest)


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
    assert manifest["source_boundary"]["upstream"]["status"] == "UNMEASURED"


def test_missing_declared_member_blocks_even_when_snapshot_inventory_is_complete():
    raw = declared_zip({"main.rpgle": "return;", "source_members.csv": "path\nmain.rpgle\nmissing.rpgle\n"})
    found = discover(raw)
    gate = boundary_gate(found, build_manifest(found, raw))

    assert gate["inventory"]["complete"] is True
    assert gate["upstream"]["status"] == "UNMEASURED"
    assert gate["upstream"]["missing_paths"] == ["missing.rpgle"]
    assert gate["status"] == "BLOCKED"


def test_conflicting_casefolded_metadata_is_reported_and_not_used_for_discovery():
    raw = declared_zip({"member": "return;", "source_members.csv":
                        "path,source_type\nmember,rpgle\nMEMBER,clle\n"})
    found = discover(raw)
    manifest = build_manifest(found, raw)
    gate = boundary_gate(found, manifest)

    assert next(row for row in found["inventory"] if row["path"] == "member")["kind"] == "Other"
    assert gate["upstream"]["duplicate_metadata"] == [{
        "path": "member", "conflicting": True, "rows": [
            {"file": "source_members.csv", "line": 2, "path": "member"},
            {"file": "source_members.csv", "line": 3, "path": "MEMBER"},
        ],
    }]
    assert gate["status"] == "BLOCKED"


def test_identical_metadata_duplicates_are_visible_without_creating_a_file_conflict():
    raw = declared_zip({"member": "return;", "source_members.csv":
                        "path,source_type\nmember,rpgle\nmember,rpgle\n"})
    found = discover(raw)
    upstream = build_manifest(found, raw)["source_boundary"]["upstream"]

    assert next(row for row in found["inventory"] if row["path"] == "member")["kind"] == "RPGLE"
    assert upstream["duplicate_metadata"][0]["conflicting"] is False
    assert upstream["declared_members"] == 1
    assert upstream["required_entries_complete"] is True


def test_root_and_nested_control_metadata_and_unsupported_file_have_one_disposition_each():
    raw = declared_zip({"source_members.csv": "path\n", "operations/source_members.csv": "path\n",
                        "fixtures/source_members.csv": "path\n", "inbound.dat": b"\x00\xff",
                        "control.rpgle": b"\x01return;"})
    found = discover(raw)
    manifest = build_manifest(found, raw)
    files = [row for row in manifest["inventory"] if row["entry_type"] == "file"]

    assert len(files) == len({row["path"] for row in files}) == 5
    assert {row["path"]: row["disposition"] for row in files} == {
        "source_members.csv": "EXCLUDED", "operations/source_members.csv": "EXCLUDED",
        "fixtures/source_members.csv": "EXCLUDED", "inbound.dat": "UNRESOLVED", "control.rpgle": "UNRESOLVED",
    }
    assert all(not row["analysis_eligible"] and row["exclusion_reason"] for row in files)


def test_manifest_accounts_for_snapshot_file_missing_from_discovery_and_rejects_extra_discovery_record():
    raw = declared_zip({"main.rpgle": "return;", "omitted.rpgle": "return; // another member"})
    found = discover(raw)
    omitted = found["inventory"].pop()
    found["inventory"].append({**omitted, "path": "unexpected.rpgle"})

    manifest = build_manifest(found, raw)
    gate = boundary_gate(found, manifest)
    files = {row["path"]: row for row in manifest["inventory"] if row["entry_type"] == "file"}

    assert set(files) == {"main.rpgle", "omitted.rpgle"}
    assert files["omitted.rpgle"]["sha256"] == digest(b"return; // another member")
    assert files["omitted.rpgle"]["disposition"] == "UNRESOLVED"
    assert gate["inventory"]["discovery_reconciliation"]["missing_paths"] == ["omitted.rpgle"]
    assert gate["inventory"]["discovery_reconciliation"]["unexpected_paths"] == ["unexpected.rpgle"]
    assert gate["inventory"]["manifest_reconciliation"]["status"] == "COMPLETE"
    assert gate["status"] == "BLOCKED"


def test_gate_compares_discovery_and_manifest_hashes_independently_with_snapshot():
    raw = declared_zip({"main.rpgle": "return;"})
    found = discover(raw)
    found["inventory"][0]["sha256"] = "incorrect"
    manifest = build_manifest(found, raw)
    assert manifest["inventory"][0]["sha256"] == digest(b"return;")
    manifest["inventory"][0]["sha256"] = "incorrect"

    gate = boundary_gate(found, manifest)

    mismatch = {"path": "main.rpgle", "expected": digest(b"return;"), "observed": ["incorrect"]}
    assert gate["inventory"]["discovery_reconciliation"]["hash_mismatches"] == [mismatch]
    assert gate["inventory"]["manifest_reconciliation"]["hash_mismatches"] == [mismatch]
    assert gate["status"] == "BLOCKED"


def test_gate_detects_conflicting_duplicate_manifest_records():
    raw = declared_zip({"main.rpgle": "return;"})
    found = discover(raw)
    manifest = build_manifest(found, raw)
    manifest["inventory"].append({**manifest["inventory"][0], "sha256": "incorrect"})

    gate = boundary_gate(found, manifest)

    assert gate["inventory"]["manifest_reconciliation"]["duplicate_paths"] == ["main.rpgle"]
    assert gate["inventory"]["manifest_reconciliation"]["conflicting_paths"] == ["main.rpgle"]
    assert gate["status"] == "BLOCKED"


def test_complete_upstream_inventory_reports_unexpected_files_and_declared_hash_mismatches():
    raw = declared_zip({"main.rpgle": "return;", "extra.rpgle": "return;",
                        "source_manifest.csv": f"path,inventory_scope,sha256\nmain.rpgle,complete,{'0' * 64}\n"})
    found = discover(raw)
    gate = boundary_gate(found, build_manifest(found, raw))

    assert gate["inventory"]["complete"] is True
    assert gate["upstream"]["status"] == "MISMATCH"
    assert gate["upstream"]["unexpected_paths"] == ["extra.rpgle"]
    assert gate["upstream"]["hash_mismatches"] == [{
        "path": "main.rpgle", "expected": "0" * 64, "observed": digest(b"return;"),
    }]
    assert gate["status"] == "BLOCKED"


def test_snapshot_reports_ssh_exclusions_without_counting_excluded_members_as_missing(tmp_path, monkeypatch):
    identity, hosts = tmp_path / "identity", tmp_path / "known_hosts"
    identity.write_text("key", encoding="utf-8")
    hosts.write_text("host", encoding="utf-8")
    monkeypatch.setenv("SOURCE_SSH_EXCLUDE_ROOT", '["old-*"]')
    monkeypatch.setattr(stage.shutil, "which", lambda _name: "ssh")

    def transfer(args, _workspace, payload):
        assert "--exclude='./old-*'" in args[-1]
        (payload / "main.rpgle").write_text("return;", encoding="utf-8")
        (payload / "source_manifest.csv").write_text(
            "path,inventory_scope\nmain.rpgle,complete\nold-src/missing.rpgle,complete\n", encoding="utf-8"
        )

    monkeypatch.setattr(stage, "_transfer", transfer)
    staged = stage.stage("source.example", "reader", 22, "/export", tmp_path / "staged", identity, hosts)
    _, raw, _ = snapshot(staged)
    monkeypatch.setenv("SOURCE_SSH_EXCLUDE_ROOT", '["different"]')
    found = discover(raw)
    manifest = build_manifest(found, raw)
    gate = boundary_gate(found, manifest)

    assert gate["upstream"]["status"] == "COMPLETE_WITH_EXCLUSIONS"
    assert gate["upstream"]["configured_exclusions"] == ["old-*"]
    assert gate["upstream"]["excluded_declared_paths"] == ["old-src/missing.rpgle"]
    assert gate["upstream"]["missing_paths"] == []
    assert gate["upstream"]["required_entries_complete"] is True
    assert next(row for row in manifest["inventory"] if row["path"] == SOURCE_BOUNDARY_FILE)["disposition"] == "EXCLUDED"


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


def test_reconciled_analyst_sites_keep_repeated_calls_within_one_span():
    raw = declared_zip({"QCLSRC/DRIVER.CLLE": "PGM\nCALL PGM(WORKER)\nCALL PGM(WORKER)\nENDPGM\n",
                        "QRPGLESRC/WORKER.RPGLE": "**free\nreturn;\n"})
    found = discover(raw)
    sources = SourceEvidence(raw, found)
    evidence = sources.spans("QCLSRC/DRIVER.CLLE")[0]["id"]
    candidate = {"target": "WORKER", "target_path": "QRPGLESRC/WORKER.RPGLE",
                 "category": "program call", "certainty": "observed", "evidence": [evidence]}
    findings = agents.collect_dependencies([{"dependencies": [candidate]}], sources, found)
    assert [row["start"] for row in findings] == [2, 3]
    assert all(row["resolution"] == "export candidate" for row in findings)
    analysis = {"A1": {"dependencies": findings, "metrics": {"validation": {"status": "PASSED"}}}}
    graph = dependency_graph(found, analysis)
    calls = [row for row in graph["edges"] if row["category"] == "program call"]
    assert {site["line"] for row in calls for site in row["sites"]} == {2, 3}
    assert len(graph["reconciled_dependencies"]["A1"]) == 2


def test_valid_analyst_only_dependency_requires_cited_statement_and_identity():
    raw = declared_zip({"QCLSRC/DRIVER.CLLE": "PGM\nCALL PGM(WORKER)\nENDPGM\n",
                        "QRPGLESRC/WORKER.RPGLE": "**free\nreturn;\n"})
    found = discover(raw)
    found["edges"] = []  # Simulate an omitted deterministic candidate.
    sources = SourceEvidence(raw, found)
    evidence = sources.spans("QCLSRC/DRIVER.CLLE")[0]["id"]
    finding = {"target": "WORKER", "target_path": "QRPGLESRC/WORKER.RPGLE",
               "category": "program call", "certainty": "observed", "evidence": [evidence]}
    reconciled, = agents.collect_dependencies([{"dependencies": [finding]}], sources, found)
    assert reconciled["start"] == 2
    assert reconciled["origin_verification"] == "cited source statement and target identity"
    graph = dependency_graph(found, {"A1": {"dependencies": [reconciled],
                                            "metrics": {"validation": {"status": "PASSED"}}}})
    edge, = graph["edges"]
    assert edge["target_is_export_member"] and edge["target"] == "QRPGLESRC/WORKER.RPGLE"


def test_origin_citation_ignores_supplemental_target_member_and_keeps_exact_sites():
    raw = declared_zip({"QCLSRC/DRIVER.CLLE": "PGM\nCALL PGM(WORKER)\n" +
                        "DCL VAR(&X) TYPE(*CHAR)\n" * 11 + "CALL PGM(WORKER)\nENDPGM\n",
                        "QRPGLESRC/WORKER.RPGLE": "**free\nreturn;\n"})
    found = discover(raw)
    sources = SourceEvidence(raw, found)
    origin_spans = [row["id"] for row in sources.spans("QCLSRC/DRIVER.CLLE")]
    target_span = sources.spans("QRPGLESRC/WORKER.RPGLE")[0]["id"]
    candidate = {"target": "WORKER", "target_path": "QRPGLESRC/WORKER.RPGLE",
                 "category": "program call", "certainty": "observed",
                 "evidence": [*origin_spans, target_span]}
    rows = agents.collect_dependencies([{"dependencies": [candidate]}], sources, found)
    assert [(row["path"], row["start"], row["evidence"][0]) for row in rows] == [
        ("QCLSRC/DRIVER.CLLE", 2, origin_spans[0]),
        ("QCLSRC/DRIVER.CLLE", 14, origin_spans[1])]
    assert all(target_span in row["evidence"] and row["end"] == row["start"] for row in rows)


def test_out_of_span_declared_site_keeps_only_unresolved_citation_diagnostic():
    raw = declared_zip({"QCLSRC/DRIVER.CLLE": "PGM\n" + "DCL VAR(&X) TYPE(*CHAR)\n" * 12 +
                        "CALL PGM(WORKER)\nENDPGM\n",
                        "QRPGLESRC/WORKER.RPGLE": "**free\nreturn;\n"})
    found = discover(raw)
    sources = SourceEvidence(raw, found)
    first = sources.spans("QCLSRC/DRIVER.CLLE")[0]
    candidate = {"target": "WORKER", "target_path": "QRPGLESRC/WORKER.RPGLE",
                 "category": "program call", "certainty": "observed", "start": 14,
                 "evidence": [first["id"]]}
    assert statement_sites(sources, first, candidate, []) == []
    verified, rejected = agents.collect_dependencies([{"dependencies": [candidate]}], sources, found,
                                                     with_diagnostics=True)
    assert verified == []
    row, = rejected
    assert row["evidence"][0] == first["id"]
    assert row["start"] == row["end"] == first["start"]
    assert row["diagnostic_anchor"] is True
    assert row["resolution"] == "unsupported binding" and row["resolved"] == ""


def test_alternative_cited_span_uses_verified_statement_without_false_fallback():
    raw = declared_zip({"QCLSRC/DRIVER.CLLE": "PGM\n" + "DCL VAR(&X) TYPE(*CHAR)\n" * 12 +
                        "CALL PGM(WORKER)\nENDPGM\n",
                        "QRPGLESRC/WORKER.RPGLE": "**free\nreturn;\n"})
    found = discover(raw)
    sources = SourceEvidence(raw, found)
    first, second = sources.spans("QCLSRC/DRIVER.CLLE")[:2]
    candidate = {"target": "WORKER", "target_path": "QRPGLESRC/WORKER.RPGLE",
                 "category": "program call", "certainty": "observed", "start": 14,
                 "evidence": [first["id"], second["id"]]}
    row, = agents.collect_dependencies([{"dependencies": [candidate]}], sources, found)
    assert (row["start"], row["end"], row["evidence"][0]) == (14, 14, second["id"])
    assert row["resolution"] == "export candidate" and not row.get("diagnostic_anchor")


def test_unsupported_cited_site_cannot_confirm_export_binding():
    raw = declared_zip({"QCLSRC/DRIVER.CLLE": "PGM\nCALL PGM(OTHER)\nENDPGM\n",
                        "QRPGLESRC/WORKER.RPGLE": "**free\nreturn;\n"})
    found = discover(raw)
    sources = SourceEvidence(raw, found)
    evidence = sources.spans("QCLSRC/DRIVER.CLLE")[0]["id"]
    candidate = {"target": "WORKER", "target_path": "QRPGLESRC/WORKER.RPGLE",
                 "category": "program call", "certainty": "observed", "start": 2,
                 "evidence": [evidence]}
    verified, rejected = agents.collect_dependencies([{"dependencies": [candidate]}], sources, found,
                                                     with_diagnostics=True)
    assert verified == []
    row, = rejected
    assert (row["start"], row["end"], row["evidence"][0]) == (2, 2, evidence)
    assert row["origin_verification"] == "unsupported"
    assert row["resolution"] == "unsupported binding" and row["resolved"] == ""


def test_repeated_sites_across_cited_spans_keep_each_matching_citation():
    raw = declared_zip({"QCLSRC/DRIVER.CLLE": "PGM\nCALL PGM(WORKER)\n" +
                        "DCL VAR(&X) TYPE(*CHAR)\n" * 11 + "CALL PGM(WORKER)\nENDPGM\n",
                        "QRPGLESRC/WORKER.RPGLE": "**free\nreturn;\n"})
    found = discover(raw)
    sources = SourceEvidence(raw, found)
    first, second = sources.spans("QCLSRC/DRIVER.CLLE")[:2]
    candidate = {"target": "WORKER", "target_path": "QRPGLESRC/WORKER.RPGLE",
                 "category": "program call", "certainty": "observed",
                 "evidence": [first["id"], second["id"]]}
    rows = agents.collect_dependencies([{"dependencies": [candidate]}], sources, found)
    assert [(row["start"], row["evidence"][0]) for row in rows] == [
        (2, first["id"]), (14, second["id"])]
    assert all(row["resolution"] == "export candidate" for row in rows)


def test_target_assignments_retain_runtime_path_without_confirmed_adjacency():
    raw = declared_zip({"DEMO/TOOLMAIN.MBR": "**free\nchosenPgm = 'TARGET';\n",
                        "DEMO/TARGET.RPGLE": "**free\nreturn;\n"})
    found = discover(raw)
    sources = SourceEvidence(raw, found)
    origin = sources.spans("DEMO/TOOLMAIN.MBR")[0]["id"]
    support = sources.spans("DEMO/TARGET.RPGLE")[0]["id"]
    candidate = {"target": "TARGET", "target_path": "DEMO/TARGET.RPGLE",
                 "category": "program call", "certainty": "observed", "evidence": [origin, support]}
    row, = agents.collect_dependencies([{"dependencies": [candidate]}], sources, found)
    assert (row["path"], row["start"], row["resolution"], row["resolved"]) == (
        "DEMO/TOOLMAIN.MBR", 2, "runtime binding unverified", "DEMO/TARGET.RPGLE")
    graph = dependency_graph(found, {"A1": {"dependencies": [row],
                                            "metrics": {"validation": {"status": "PASSED"}}}})
    edge, = graph["edges"]
    assert edge["candidate_target_path"] == "DEMO/TARGET.RPGLE"
    assert edge["resolution"] == "runtime binding unverified"
    assert not edge["target_is_export_member"] and not graph["cycles"]


def test_unresolved_target_assignment_keeps_its_cited_statement_line():
    raw = declared_zip({"DEMO/NOHINT.MBR": "**free\nchosenPgm = 'MISSINGPGM';\n"})
    found = discover(raw)
    sources = SourceEvidence(raw, found)
    evidence = sources.spans("DEMO/NOHINT.MBR")[0]["id"]
    row, = agents.collect_dependencies([{"dependencies": [{
        "target": "MISSINGPGM", "target_path": None, "category": "program call",
        "certainty": "unresolved", "evidence": [evidence]}]}], sources, found)
    assert (row["path"], row["start"], row["resolution"], row["resolved"]) == (
        "DEMO/NOHINT.MBR", 2, "unresolved", "")
    assert row["origin_verification"] == "cited unresolved target assignment"


def test_valid_export_path_and_generic_citation_do_not_confirm_binding():
    raw = declared_zip({"DEMO/MAIN.MBR": "**free\nchosenPgm = 'INVENTED';\n",
                        "DEMO/WORKER.RPGLE": "**free\nreturn;\n"})
    found = discover(raw)
    sources = SourceEvidence(raw, found)
    evidence = sources.spans("DEMO/MAIN.MBR")[0]["id"]
    findings, diagnostics = agents.collect_dependencies([{"dependencies": [
        {"target": target, "target_path": "DEMO/WORKER.RPGLE", "category": "program call",
         "certainty": "observed", "evidence": [evidence]}
        for target in ("INVENTED", "WORKER")]}], sources, found, with_diagnostics=True)
    assert findings == [] and len(diagnostics) == 2
    assert all(row["resolved"] == "" and row["resolution"] == "unsupported binding" for row in diagnostics)
    graph = dependency_graph(found, {"A1": {"dependencies": findings,
                                            "metrics": {"validation": {"status": "PASSED"}}}})
    assert all(not row["target_is_export_member"] for row in graph["edges"])


def test_graph_rejects_invented_analyst_binding_with_explicit_reason():
    raw = declared_zip({"QCLSRC/DRIVER.CLLE": "PGM\nCALL PGM(WORKER)\nENDPGM\n",
                        "QRPGLESRC/WORKER.RPGLE": "**free\nreturn;\n",
                        "QRPGLESRC/OTHER.RPGLE": "**free\nreturn;\n"})
    found = discover(raw)
    sources = SourceEvidence(raw, found)
    evidence = sources.spans("QCLSRC/DRIVER.CLLE")[0]["id"]
    invented = {"target": "INVENTED", "target_path": "QRPGLESRC/OTHER.RPGLE",
                "category": "program call", "certainty": "observed", "evidence": [evidence]}
    findings, diagnostics = agents.collect_dependencies([{"dependencies": [invented]}], sources, found,
                                                     with_diagnostics=True)
    assert findings == [] and len(diagnostics) == 1
    graph = dependency_graph(found, {"A1": {"dependencies": diagnostics,
                                            "metrics": {"validation": {"status": "PASSED"}}}})
    rejected, = [row for row in graph["edges"] if row["symbol"] == "INVENTED"]
    assert rejected["target_is_export_member"] is False
    assert rejected["resolution"] == "unsupported binding"
    assert rejected["resolution_basis"]
    assert graph["reconciled_dependencies"]["A1"][0]["resolved"] == ""


def test_graph_conflicting_bindings_are_ambiguous_only_at_the_same_site():
    edges = [{"id": f"E{number}", "path": "MAIN", "start": line, "category": "file override",
              "file": "STOCK", "target": "STOCK", "resolved": target,
              "resolution": "export candidate"}
             for number, (line, target) in enumerate([(2, "A"), (2, "B"), (3, "A")], 1)]
    graph = dependency_graph({"archive_sha256": "x", "inventory": [
        {"path": path, "kind": "CL"} for path in ("MAIN", "A", "B")], "edges": edges})
    conflicts = {(row["line"], row["target"]): row["conflict"] for row in graph["edges"]}
    assert conflicts[(2, "A")] and conflicts[(2, "B")]
    assert conflicts[(3, "A")] is False
    assert all(row["file"] == "STOCK" for row in graph["edges"])


def test_cl_dependencies_keep_statement_ranges_modes_and_repeated_sites():
    raw = declared_zip({
        "QCLSRC/DRIVER.CLLE": ("PGM\nCALL PGM( +\n RELEASE)\nSBMJOB CMD(CALL PGM( -\n"
                                " RELEASE)) JOBQ(QBATCH)\nCALL PGM(RELEASE)\nENDPGM\n"),
        "QRPGLESRC/RELEASE.RPGLE": "**free\nreturn;\n",
    })
    found = discover(raw)
    edges = [row for row in found["edges"] if row["path"] == "QCLSRC/DRIVER.CLLE"]
    assert [(row["category"], row["start"], row["end"], row["target"]) for row in edges] == [
        ("program call", 2, 3, "RELEASE"), ("batch submission", 4, 5, "RELEASE"),
        ("program call", 6, 6, "RELEASE")]
    assert all(row["resolved"] == "QRPGLESRC/RELEASE.RPGLE" for row in edges)
    graph = dependency_graph(found)
    calls = next(row for row in graph["edges"] if row["category"] == "program call")
    assert [(item["line"], item["end"]) for item in calls["evidence"]] == [(2, 3), (6, 6)]


def test_cl_override_candidates_preserve_file_and_unresolved_operands():
    raw = declared_zip({
        "QCLSRC/DRIVER.CLLE": ("OVRDBF FILE(STOCK) TOFILE(QDDSSRC/STOCK)\n"
                                "OVRDBF FILE(STOCK) TOFILE(&SOURCE)\n"
                                "OVRDBF FILE(&FILE) TOFILE(QDDSSRC/STOCK)\n"
                                "OVRDBF FILE(ALIAS) TOFILE(QDDSSRC/STOCK)\n"
                                "CALL PGM(&TARGET)\nCALL PGM(OTHER/WORKER)\n"
                                "/* CALL PGM(FAKE) */\nSNDPGMMSG MSG('CALL PGM(FAKE)')\n"
                                "OVRDBF FILE(STOCK) TEXT('TOFILE(FAKE)')\n"),
        "QDDSSRC/STOCK.PF": "A          R STOCKR\n",
        "QRPGLESRC/WORKER.RPGLE": "**free\nreturn;\n",
    })
    found = discover(raw)
    edges = [row for row in found["edges"] if row["path"] == "QCLSRC/DRIVER.CLLE"]
    assert [(row["category"], row["start"], row["target"], row.get("file"), row["resolved"])
            for row in edges] == [
        ("file override", 1, "QDDSSRC/STOCK", "STOCK", "QDDSSRC/STOCK.PF"),
        ("file override", 2, "&SOURCE", "STOCK", ""),
        ("file override", 3, "QDDSSRC/STOCK", "&FILE", ""),
        ("file override", 4, "QDDSSRC/STOCK", "ALIAS", "QDDSSRC/STOCK.PF"),
        ("dynamic call", 5, "&TARGET", None, ""),
        ("program call", 6, "OTHER/WORKER", None, "")]
    overrides = [row for row in dependency_graph(found)["edges"] if row["category"] == "file override"]
    assert {row["file"] for row in overrides} == {"STOCK", "&FILE", "ALIAS"}


def test_cl_existing_interface_and_build_member_dependencies_remain_visible():
    raw = declared_zip({"QCLSRC/DRIVER.CLLE": (
        "CPYFRMIMPF FROMSTMF('/tmp/import.csv') TOFILE(STOCK)\n"
        "CRTPGM PGM(RELEASE) MODULE(WORKMOD)\n"
        "SNDPGMMSG MSG('CPYFRMIMPF FROMSTMF(''fake'') MODULE(FAKE)')\n")})
    edges = [row for row in discover(raw)["edges"] if row["path"] == "QCLSRC/DRIVER.CLLE"]
    assert [(row["category"], row["start"], row["target"]) for row in edges] == [
        ("interface stream", 1, "/tmp/import.csv"), ("build member", 2, "WORKMOD")]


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
        "path": "rpg/MAIN.RPGLE", "sha256": main["sha256"], "status": "processed", "cited_evidence_spans": 1,
        "submitted_ranges": [{"evidence_id": evidence_id, "start": main["evidence_spans"][0]["start"],
                              "end": main["evidence_spans"][0]["end"]}],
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
