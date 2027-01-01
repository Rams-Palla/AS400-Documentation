import pytest

from app.completeness import contract_assessment, functional_blocks, grade_program
from app.review import approval_ready
from app.store import Conflict
from scripts.evaluate_maintenance import matches_case_claim


def test_functional_block_groups_supporting_sql_and_ignores_housekeeping():
    facts = [{"category": "SQL read", "start": n, "end": n, "statement": "SELECT DATA", "target": "PARTS"}
             for n in (4, 5, 7)]
    facts.append({"category": "logic", "start": 9, "end": 9, "statement": "RETURN;"})
    result = functional_blocks(facts)
    assert len(result) == 2
    assert ("data effects", "significant", "PARTS", [(4, 4), (5, 5), (7, 7)]) in result
    assert grade_program(True, True, [{"materiality": "significant", "covered": True},
                                     {"materiality": "non-material", "covered": False}]) == ("Complete", 1, 1)


def test_a_missing_critical_block_prevents_completeness_even_at_95_percent():
    covered = [{"materiality": "significant", "covered": True}] * 30
    assert grade_program(True, True, covered + [{"materiality": "critical", "covered": False}])[0] == "Partially Complete"
    assert grade_program(False, True, covered)[0] == "Incomplete"


def test_no_authored_narrative_is_distinct_from_no_source():
    state = contract_assessment("missing evidence", "evidenced", present=False, structural=False,
                                signals=["declared transaction"], direct=False)
    assert state["content_completeness"] == "missing authored content"
    assert state["evidence_availability"] == "source signals available"
    assert contract_assessment("missing evidence", "undetermined", present=False, structural=False,
                               signals=[], direct=False, excluded=True)["applicability"] == "not applicable"


def test_wrong_operator_fails_independent_formula_check():
    case = {"expected_formula": "available - requested", "required_sections": ["rules"]}
    rule = {"section": "rules", "text": "Compute remaining capacity.",
            "detail": {"formula": "available + requested"}}
    assert not matches_case_claim(rule, case)
    rule["detail"]["formula"] = "AVAILABLE-requested"
    assert matches_case_claim(rule, case)


def test_empty_critical_journey_keeps_strict_draft_unapproved():
    with pytest.raises(Conflict, match="strict release-quality"):
        approval_ready({"validation_profile": "pragmatic-strict"}, {"quality": {"release_quality": {
            "blocking_deficiencies": ["No complete rule-to-source maintenance path"],
            "independent_semantic_validation": "not validated"}}})

def test_historical_qualification_retains_precise_evidence_over_a_broad_current_summary():
    from app.semantic_recovery import carry_previous

    class Sources:
        archive_sha256 = "same"
        def resolve(self, reference):
            return {"path": "P.RPGLE", "start": 1, "end": 12, "sha256": "member"} if reference == "e" else None

    def finding(start, end, text):
        return {"id": text, "section": "rules", "text": text, "certainty": "observed", "evidence": ["e"],
                "semantic_review": "not validated", "detail": {"kind": "business policy", "evidence_locations": [
                    {"evidence_id": "e", "start": start, "end": end, "role": "direct"}]}}
    prior = finding(6, 7, "Reject unavailable quantity")
    document = {"source_sha256": "same", "inventory": [{"path": "P.RPGLE", "sha256": "member"}],
                "sections": [{"claims": [prior]}], "traceability": [{"claim_id": prior["id"], "evidence": [
                    {"id": "e", "path": "P.RPGLE", "verification": "verified snapshot"}]}]}
    saved, audit = carry_previous([finding(1, 12, "Apply eligibility checks")], document, Sources())
    assert [finding["text"] for finding in saved] == [prior["text"]]
    assert audit["accepted"] == 1
    saved, audit = carry_previous([finding(6, 7, "Check the current quantity")], document, Sources())
    assert not saved and audit["already_covered"] == 1

@pytest.mark.parametrize(("command", "category"), [
    ("COMMIT", "transactions"), ("ROLLBACK", "transactions"),
    ("STRCMTCTL LCKLVL(*CS)", "commitment control"),
    ("ENDCMTCTL", "commitment control"),
    ("STRJRNPF FILE(TEST/ORDERS) JRN(TEST/APPJRN)", "journaling"),
    ("CRTSQLRPGI OBJ(TEST/IMPORT) +\n  COMMIT(*CS) OBJTYPE(*PGM)", "build and deployment"),
])
def test_cl_command_role_uses_full_command(command, category):
    from app.discovery import cl_operational_constructs

    lines = command.splitlines()
    assert [(1, len(lines), command.split()[0], category)] == list(cl_operational_constructs(lines))


def test_cl_parameters_and_multiline_comments_do_not_become_transaction_sites():
    from app.discovery import cl_operational_constructs

    commands = ["/* opening", "COMMIT", "*/", "PGM", "CRTSQLRPGI OBJ(TASK) +",
                " /* operational comment */ COMMIT(*CS)", "SNDPGMMSG MSG('ROLLBACK')",
                "COMMIT(*NONE)", "COMMIT", "ENDPGM"]
    assert list(cl_operational_constructs(commands)) == [
        (5, 6, "CRTSQLRPGI", "build and deployment"), (9, 9, "COMMIT", "transactions")]


@pytest.mark.parametrize("statement", ["EXEC SQL COMMIT;", "EXEC SQL ROLLBACK;", "exec sql rollback end-exec."])
def test_embedded_sql_transactions_retain_critical_materiality(statement):
    from app.completeness import material_signal

    assert material_signal({"category": "logic", "statement": statement}) == ("transactions", "critical", "")
    assert material_signal({"category": "configuration", "statement": "COMMIT(*CS)"}) is None


def test_verified_evidence_repair_preserves_existing_id_and_citation_member():
    from app.semantic_recovery import repair_direct_mapping

    class Sources:
        def resolve(self, key):
            return {"path": "OTHER" if key == "wrong" else "OWNED", "start": 1, "end": 8}

    row = {"id": "stable", "text": "Handle the expected outcome.", "certainty": "observed",
           "evidence": ["old"], "detail": {"limitations": ["Confirmation requires an IBM i job."]}}
    coordinate = {"evidence_id": "same", "start": 5, "end": 6, "role": "direct"}
    proposed = {"certainty": "observed", "evidence": ["same"], "detail": {"evidence_locations": [coordinate]}}
    revised = repair_direct_mapping(row, proposed, Sources())
    assert revised["id"] == "stable" and revised["text"] == row["text"]
    assert revised["detail"]["limitations"] == row["detail"]["limitations"]
    assert revised["detail"]["evidence_locations"] == [coordinate]
    assert repair_direct_mapping(row, {**proposed, "evidence": ["wrong"],
        "detail": {"evidence_locations": [{**coordinate, "evidence_id": "wrong"}]}}, Sources()) is None

def test_caller_statement_supports_caller_behavior_but_not_callee_internals():
    from app.source_evidence import caller_locations

    path = "TEST/PROCESS.RPGLE"
    lines = ["**free", "Validate(input:status);", "if status<>'OK'; return; endif;"]
    span = {"id": "e", "path": path, "start": 1, "end": 3}
    fact = {"path": path, "start": 2, "category": "program invocation"}
    claim = {"text": "PROCESS invokes Validate(input:status) and returns if status is not OK.",
             "certainty": "observed", "detail": {"branches": [{"condition": "status <> 'OK'"}]}}
    location = {"evidence_id": "e", "start": 1, "end": 3, "role": "caller"}
    assert caller_locations(claim, span, location, "PROCESS", lines, [fact]) == [
        {"evidence_id": "e", "start": 2, "end": 3, "role": "direct"}]
    assert not caller_locations({**claim, "text": "Validate rejects invalid status."}, span,
                                location, "PROCESS", lines, [fact])
    assert not caller_locations(claim, span, location, "PROCESS", lines, [])


def test_declaration_evidence_supports_parameter_shape_without_implying_execution():
    from app.source_evidence import declaration_support

    member = {"member": "PROCESS", "kind": "RPGLE"}
    lines = ["**free", "dcl-pi *n;", " id char(12) const;", " result char(16);", "end-pi;"]
    ref = {"locations": [{"start": 1, "end": 5, "role": "declaration"}]}
    claim = {"section": "programs", "certainty": "observed", "detail": {"kind": "interface"},
             "text": "PROCESS parameters are id (char(12) const) and result (char(16))."}
    assert declaration_support(claim, ref, member, lines) == [{"start": 2, "end": 4, "role": "declaration"}]
    assert not declaration_support({**claim, "text": claim["text"] + " It commits the transaction."}, ref, member, lines)
    assert not declaration_support({**claim, "text": claim["text"].replace("16", "8")}, ref, member, lines)


def test_technical_maintenance_path_uses_a_program_entry_and_applicable_requirements():
    from app.module_site import complete_journey

    journey = {"entry": "reference.html", "rule": "rule.html", "processing_block": "block.html",
               "program": "program.html", "source": "source.html#L3", "requirements": {"data": False}}
    assert complete_journey(journey)
    assert not complete_journey({**journey, "entry": None})
    assert not complete_journey({**journey, "requirements": {"data": True}})


def test_scoped_absence_replacement_requires_all_member_lines():
    from app.semantic_recovery import apply_scoped_replacements

    class Sources:
        def resolve(self, reference):
            return {"path": "INTAKE.RPGLE", "start": 1, "end": 4}

        def lines(self, path):
            return ["first", "second", "third", "fourth"]

    original = {"id": "old", "section": "rules", "certainty": "inferred", "evidence": ["span"]}
    revised = {"id": "new", "section": "security", "certainty": "inferred", "evidence": ["span"],
               "detail": {"replaces_claim": "old", "limitations": ["Runtime authorities require verification."],
                          "evidence_locations": [{"role": "context", "evidence_id": "span", "start": 1, "end": 3}]}}
    findings, _, audit = apply_scoped_replacements([original], [revised], {"old"}, Sources())
    assert findings == [original]
    assert audit[0]["status"] == "rejected replacement"
    revised["detail"]["evidence_locations"][0]["end"] = 4
    findings, _, audit = apply_scoped_replacements([original], [revised], {"old"}, Sources())
    assert findings == [revised]
    assert audit[0]["status"] == "reclassified scoped observation"


def test_composite_correction_requires_each_producing_member_and_exact_guard():
    from io import BytesIO
    from zipfile import ZipFile

    from app.discovery import discover
    from app.semantic_recovery import verified_decision_replacements
    from app.source_evidence import SourceEvidence

    original = {"text": "Limits return EXCESS and eligibility returns LOCKED."}
    cases = [("LIMIT.RPGLE", "requested > capacity", "EXCESS"), ("ACCESS.RPGLE", "locked = *on", "LOCKED")]
    buffer = BytesIO()
    with ZipFile(buffer, "w") as archive:
        for path, condition, code in cases:
            archive.writestr(path, f"**free\nrc='OK';\nif {condition}; rc='{code}'; return; endif;\nreturn;\n")
    raw = buffer.getvalue()
    source = SourceEvidence(raw, discover(raw))
    options = []
    for path, condition, code in cases:
        span, = source.spans(path)
        options.append({"certainty": "observed", "section": "rules", "evidence": [span["id"]],
                        "detail": {"branches": [{"condition": condition, "action": f"rc='{code}'; return;"}],
                                   "evidence_locations": [{"evidence_id": span["id"], "start": 1, "end": 4, "role": "direct"}]}})
    paths = {path for path, _, _ in cases}
    proposals = verified_decision_replacements(original, options, paths, source)
    assert len(proposals) == 2
    assert all(row["detail"]["evidence_locations"][-1]["start"] == 3 for row in proposals)
    assert not verified_decision_replacements(original, options[:1], paths, source)
    options[0]["detail"]["branches"][0]["condition"] = "requested >= capacity"
    assert not verified_decision_replacements(original, options, paths, source)


def test_printer_record_writes_resolve_without_creating_database_rows():
    from io import BytesIO
    from zipfile import ZipFile
    from app.assembly import assemble
    from app.discovery import discover
    from app.source_evidence import SourceEvidence

    archive = BytesIO()
    path = "TEST/QRPGLESRC/WEEKLY.RPGLE"
    printer = "TEST/QDDSSRC/WEEKLYP.PRTF"
    with ZipFile(archive, "w") as target:
        target.writestr(path, "**free\nDCL-F WEEKLYP PRINTER USAGE(*OUTPUT);\nWRITE LABEL;\nRETURN;\n")
        target.writestr(printer, "     A          R LABEL\n     A            ITEM         12A\n")
    raw = archive.getvalue()
    discovered = discover(raw)
    writes = [edge for edge in discovered["edges"] if edge["path"] == path and edge["start"] == 3]
    assert [(edge["category"], edge["target"], edge["resolved"]) for edge in writes] == [
        ("printer write", "LABEL", printer)]
    source = SourceEvidence(raw, discovered)
    document = assemble({"name": "Reports"}, discovered, {"claims": [], "gaps": []},
                        {"issues": [], "gaps": []}, source, source)
    output, = [row for row in document["data_access"] if row["program"] == path]
    assert (output["operation"], output["target_path"], output["line"]) == ("print", printer, 3)


def test_rpg_key_operands_remain_distinct_from_opcode_extenders():
    from app.manual import rpg_access_target

    assert rpg_access_target("setll ('A') ITEMS;") == ("SETLL", "ITEMS")
    assert rpg_access_target("reade(e) (region : status) ITEMS;") == ("READE", "ITEMS")
    assert rpg_access_target("setgt (region : status) ITEMS;") == ("SETGT", "ITEMS")
    assert rpg_access_target("readpe(e) itemId ITEMS;") == ("READPE", "ITEMS")
    assert rpg_access_target("read(e) ITEMS;") == ("READ", "ITEMS")


def test_troubleshooting_keeps_sql_guidance_on_the_sql_branch():
    from io import BytesIO
    from zipfile import ZipFile

    from app.assembly import assemble
    from app.discovery import discover
    from app.source_evidence import SourceEvidence

    path = "TEST/LOCK.RPGLE"
    buffer = BytesIO()
    with ZipFile(buffer, "w") as archive:
        archive.writestr(path, "**free\nrc='OK';\nif sqlcode<>0; rc='SQLERROR'; return; endif;\n"
                         "if locked=*on; rc='LOCKED'; return; endif;\n"
                         "if requested+held>capacity; rc='LIMIT'; return; endif;\nreturn;\n")
    raw = buffer.getvalue()
    discovery = discover(raw)
    sources = SourceEvidence(raw, discovery)
    span, = sources.spans(path)
    row = {"id": "rule", "section": "rules", "certainty": "observed",
           "text": "SQLERROR, LOCKED and LIMIT represent separate branches.", "evidence": [span["id"]],
           "detail": {"evidence_locations": [{"evidence_id": span["id"], "start": 3, "end": 5, "role": "direct"}],
                      "diagnostics": ["Inspect SQLCODE.", "Confirm the input record before retrying."]}}
    doc = assemble({"name": "Lock"}, discovery, {"claims": [row], "gaps": []},
                   {"issues": [], "gaps": []}, sources, sources)
    outcomes = {site["code"]: site for site in doc["developer_maintenance"]["troubleshooting"]}
    assert outcomes["SQLERROR"]["guidance"]["diagnostics"] == ["Inspect SQLCODE."]
    assert outcomes["LOCKED"]["guidance"]["diagnostics"] == []
    assert outcomes["LOCKED"]["contextual_guidance"]["diagnostics"] == ["Confirm the input record before retrying."]
    assert "requested+held>capacity" in outcomes["LIMIT"]["guidance"]["diagnostics"][0]


def test_workflow_surfaces_a_sanitized_provider_failure_inside_a_task_group():
    from app.direct import DirectModelError
    from app.workflow import error_code

    error = ExceptionGroup("internal", [ValueError("private input"),
        ExceptionGroup("parallel call", [DirectModelError("A1 failed (HTTP 401).")])])
    assert error_code(error) == {"type": "DirectModelError", "message": "A1 failed (HTTP 401)."}
