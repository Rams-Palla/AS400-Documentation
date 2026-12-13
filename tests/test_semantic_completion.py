from io import BytesIO
import json
from zipfile import ZipFile

from app.agents import contexts_for, incomplete_walkthroughs, module_taxonomy_context, uncovered_member_contexts
from app.assembly import assemble, package
from app.catalog import feature_associations
from app.discovery import discover
from app.manual import reconcile_edges, redact_lines, redact_text, sql_update_bindings
from app.maintenance import member_declarations
from app.completeness import contract_status, coverage_ledger
from app.source_evidence import SourceEvidence
from scripts.evaluate_maintenance import matches_case_claim


def test_member_authoring_has_original_code_and_its_resolved_declaration():
    archive = BytesIO()
    caller = 'LIB/QRPGLESRC/MAIN.RPGLE'
    target = 'LIB/QRPGLESRC/NEXT.RPGLE'
    with ZipFile(archive, 'w') as source:
        source.writestr(caller, "**free\ndcl-pr run extpgm('NEXT'); end-pr;\nif active; run(); endif;\n")
        source.writestr(target, '**free\nreturn;\n')
    discovery = discover(archive.getvalue())
    evidence = SourceEvidence(archive.getvalue(), discovery)
    contexts = list(contexts_for('A3', discovery, [], '', ['programs', 'rules', 'overview'], 'direct', evidence))
    program = next(context for context in contexts if caller in context.scope)
    assert {'programs', 'rules'} <= set(program.sections)
    assert {row['path'] for row in program.evidence if row.get('source')} == {caller, target}
    assert any('if active' in row['source'] for row in program.evidence if row['path'] == caller)
    assert sum(context.sections == ['overview'] for context in contexts) == 1
    overview = next(context for context in contexts if context.sections == ['overview'])
    assert {row['path'] for row in overview.evidence} >= {caller, target}


def test_evaluator_rejects_keyword_hidden_in_metadata_wrong_owner_and_contradictory_outcome():
    case = {'narrative_terms': ['stock', 'reject'], 'required_sections': ['rules'],
            'forbidden_terms': ['updates inventory']}
    claim = {'section': 'rules', 'text': 'This branch logs the outcome.', 'feature': 'Stock reject'}
    assert not matches_case_claim(claim, case)
    assert not matches_case_claim({**claim, 'section': 'programs', 'text': 'Reject when stock is unavailable.'}, case)
    assert not matches_case_claim({**claim, 'text': 'Reject for stock and updates inventory.'}, case)
    assert matches_case_claim({**claim, 'text': 'Reject when stock is unavailable.'}, case)


def test_protected_constant_is_redacted_in_model_evidence_and_narrative(monkeypatch):
    monkeypatch.setenv('IBMI_PROTECTED_LITERALS', '["X", "token fixture 17"]')
    sql = ["exec sql insert into TARGET values (:row,", "'X', 'Y', 'token fixture 17');"]
    projected = list(redact_lines(sql, structural=True))
    assert len(projected) == 2 and ':row' in projected[0] and "'Y'" in projected[1]
    assert "'X'" not in projected[1] and 'token fixture 17' not in projected[1]
    assert redact_text('Sets X and XCODE together.') == 'Sets [protected literal redacted] and XCODE together.'


def test_writable_rpg_interface_preserves_assignment_evidence_without_assuming_output_only():
    _, contracts, _ = member_declarations({'kind': 'RPGLE', 'member': 'UPDATE'}, [
        '**free', 'dcl-pi *n;', '  context char(9) const;', '  result char(4);', 'end-pi;',
        "if context = 'A'; result = 'DONE'; endif;", 'return;',
    ], [])
    supplied, result = contracts[0]['parameters']
    assert supplied['direction'] == 'Input'
    assert result['direction'] is None
    assert result['observed_writes'] == [6]


def test_a_reviewed_direct_span_does_not_prove_a_different_branch_is_documented():
    archive = BytesIO()
    path = 'LIB/QRPGLESRC/SETUP.RPGLE'
    with ZipFile(archive, 'w') as source:
        source.writestr(path, '**free\nif ready; work(); endif;\nif blocked; stop(); endif;\n')
    discovery = discover(archive.getvalue())
    evidence = SourceEvidence(archive.getvalue(), discovery)
    key = evidence.spans(path)[0]['id']
    entry = {'id': 'X', 'section': 'programs', 'evidence': [key], 'semantic_review': 'supported',
             'detail': {'purpose': 'Work when ready.', 'steps': ['Dispatch work.'],
                        'branches': [{'condition': 'ready', 'action': 'Dispatch work', 'outcome': 'Work dispatched'}],
                        'evidence_locations': [{'evidence_id': key, 'start': 2, 'end': 2, 'role': 'direct'}]}}
    row = coverage_ledger(discovery, evidence, [entry])[0]
    assert row['walkthrough_claims'] == ['X']
    assert not row['structurally_complete'] and {gap['line'] for gap in row['unresolved_locations']} == {3}


def test_targeted_refinement_and_taxonomy_are_scoped_to_export_evidence(monkeypatch):
    archive = BytesIO()
    path = 'LIB/QRPGLESRC/WORKER.RPGLE'
    with ZipFile(archive, 'w') as source:
        source.writestr(path, '**free\nif outstanding; forward(); endif;\nreturn;\n')
        source.writestr('LIB/QDDSSRC/FORMAT.PF', '     A          R REC\n     A            CODE           10A\n')
    discovery = discover(archive.getvalue())
    sources = SourceEvidence(archive.getvalue(), discovery)
    monkeypatch.setenv('A3_WALKTHROUGH_REFINEMENT_LIMIT', '1')
    context, = incomplete_walkthroughs(discovery, sources, [], '', 12000)
    assert {'programs', 'rules'} == set(context.sections)
    assert all(item['path'] == path for item in context.evidence)
    assert context.static_hints[0]['line'] == 2
    taxonomy = module_taxonomy_context(sources, [], '', 12000)
    assert taxonomy.sections == ['overview'] and 'module_taxonomy' in taxonomy.scope
    assert all(item['path'] == path for item in taxonomy.evidence)
    prior = [{'section': 'programs', 'evidence': [sources.spans(path)[0]['id']]}]
    coverage, = uncovered_member_contexts(sources, prior, '', ['programs', 'structures'], 12000)
    assert coverage.sections == ['structures']
    assert {item['path'] for item in coverage.evidence} == {'LIB/QDDSSRC/FORMAT.PF'}
    monkeypatch.setenv('A3_WALKTHROUGH_REFINEMENT_LIMIT', '0')
    assert not list(incomplete_walkthroughs(discovery, sources, [], '', 12000))


def test_same_reviewed_branch_links_a_business_rule_and_a_technical_processing_block():
    path = 'LIB/Q/WORKER.RPGLE'
    detail = {'branches': [{'condition': 'available < quantity', 'action': 'return', 'outcome': 'NOSTOCK'}]}
    program = {'id': 'P', 'section': 'programs', 'heading': 'Stock worker', 'semantic_review': 'supported', 'detail': detail}
    rule = {'id': 'R', 'section': 'rules', 'heading': 'Stock availability', 'semantic_review': 'supported', 'detail': detail}
    ref = {'path': path, 'sha256': 'same', 'verification': 'verified snapshot',
           'locations': [{'role': 'direct', 'start': 9, 'end': 9}]}
    traces = [{'claim_id': row['id'], 'section': row['section'], 'evidence': [ref]} for row in (program, rule)]
    features = [{'id': 'business', 'units': [], 'rules': ['R']}, {'id': 'technical', 'units': ['P'], 'rules': []}]
    inventory = {path: {'kind': 'RPGLE'}}
    assert feature_associations(features, traces, inventory, [program, rule])[0]['source'][0]['start'] == 9
    different = {**rule, 'detail': {'branches': [{**detail['branches'][0], 'condition': 'available > quantity'}]}}
    assert not feature_associations(features, traces, inventory, [program, different])


def test_nested_cobol_copy_preserves_signature_and_source_link():
    archive = BytesIO()
    entry = 'LIB/QCBLSRC/TEST.CBL'
    included = 'LIB/QCBLSRC/LEAF.CPY'
    with ZipFile(archive, 'w') as source:
        source.writestr(entry, 'PROGRAM-ID. TEST.\nLINKAGE SECTION.\nCOPY OUTER.\nPROCEDURE DIVISION USING FIELD-A.\nGOBACK.\n')
        source.writestr('LIB/QCBLSRC/OUTER.CPY', 'COPY LEAF.\n')
        source.writestr(included, '01 FIELD-A PIC X(10).\n')
    raw = archive.getvalue()
    discovery = discover(raw)
    snapshot = SourceEvidence(raw, discovery)
    doc = assemble({'name': 'Nested include fixture'}, discovery, {'claims': [], 'gaps': []},
                   {'issues': [], 'gaps': []}, snapshot=snapshot)
    package(doc, snapshot)
    member = next(row for row in doc['maintenance']['members'] if row['path'] == entry)
    parameter, = member['contracts'][0]['parameters']
    assert parameter['declaration_path'] == included
    assert parameter['type'] == 'PIC X(10)'


def test_external_procedure_binding_is_a_source_candidate_with_export_evidence():
    archive = BytesIO()
    caller = 'LIB/QRPGLESRC/REPORT.RPGLE'
    binder = 'LIB/QSRVSRC/LEDGER.BND'
    with ZipFile(archive, 'w') as source:
        source.writestr(caller, "**free\ndcl-pr check extproc('CHECK_AMT'); end-pr;\ncheck();\n")
        source.writestr(binder, "STRPGMEXP PGMLVL(*CURRENT)\nEXPORT SYMBOL('CHECK_AMT')\nENDPGMEXP\n")
    raw = archive.getvalue()
    discovery = discover(raw)
    edges = reconcile_edges(discovery, [], SourceEvidence(raw, discovery))
    binding, = [edge for edge in edges if edge['category'] == 'external procedure prototype']
    assert (binding['path'], binding['resolved'], binding['start']) == (caller, binder, 2)
    assert binding['declaration'] == {'path': binder, 'line': 2}
    assert binding['resolution'] == 'runtime binding unverified'
    assert not any(edge['category'] == 'program invocation' for edge in edges)


def test_doxygen_business_module_site_uses_application_findings_and_original_source():
    archive = BytesIO()
    path = 'APPS/QRPGLESRC/RELEASE.RPGLE'
    build = 'APPS/QCLSRC/BUILD.CLLE'
    with ZipFile(archive, 'w') as source:
        source.writestr(path, '**free\nif allocated; releaseStock(); endif;\nreturn;\n')
        source.writestr(build, 'PGM\nCRTBNDRPG PGM(APPS/RELEASE) SRCFILE(APPS/QRPGLESRC)\nENDPGM\n')
    discovery = discover(archive.getvalue())
    snapshot = SourceEvidence(archive.getvalue(), discovery)
    evidence = snapshot.spans(path)[0]['id']
    authored = {'id': 'A3-00001', 'section': 'overview', 'text': 'Release allocated stock when available.',
                'feature': 'RELEASE', 'heading': 'Release allocated stock (RELEASE)',
                'certainty': 'observed', 'evidence': [evidence],
                'detail': {'kind': 'business policy', 'capability_type': 'business', 'site_topic': 'module_taxonomy',
                           'equivalent_feature_labels': ['RELEASE'],
                           'evidence_locations': [{'evidence_id': evidence, 'start': 2, 'end': 2, 'role': 'direct'}]}}
    implementation = {**authored, 'id': 'A3-00002', 'section': 'programs', 'feature': 'RELEASE',
                      'text': 'The release program checks allocation before calling the worker.',
                      'detail': {**authored['detail'], 'site_topic': 'functionalities', 'equivalent_feature_labels': []}}
    isolated_guard = {**implementation, 'id': 'A3-00003', 'section': 'rules', 'feature': 'Allocation guard',
                      'text': 'Allocation is checked before the worker call.'}
    build_evidence = snapshot.spans(build)[0]['id']
    technical = {**authored, 'id': 'A3-00004', 'feature': 'Compile executable members',
                 'text': 'Compile the release executable from its source member.', 'evidence': [build_evidence],
                 'detail': {'kind': 'technical processing', 'capability_type': 'business', 'site_topic': 'module_taxonomy',
                            'evidence_locations': [{'evidence_id': build_evidence, 'start': 2, 'end': 2, 'role': 'direct'}]}}
    doc = assemble({'name': 'Resource Release Reference'}, discovery,
                   {'claims': [authored, implementation, isolated_guard, technical], 'gaps': []},
                   {'issues': [], 'gaps': []}, snapshot, snapshot)
    with ZipFile(BytesIO(package(doc, snapshot))) as output:
        site = json.loads(output.read('site-model.json'))
        assert site['pages'][0]['title'] == '1. Application Overview'
        assert b'<div class="title">1. Application Overview' in output.read('index.html')
        assert b'"1. Application Overview", "index.html"' in output.read('navtreedata.js')
        primary, = [page for page in site['pages'] if page['path'] == 'primary_module.html']
        assert primary['title'].startswith('2. Primary Application Module')
        primary_html = output.read('primary_module.html').decode()
        assert '<div class="title">2. Primary Application Module' in primary_html
        report = json.loads(output.read('reference-conformance.json'))
        module, = site['modules']
        assert module['name'] == 'Release allocated stock'
        assert 'A3-00002' in module['claims']
        assert module['page'] in report['root_order']
        assert 'business_modules.html' not in report['root_order']
        contract = json.loads(output.read('output-contract-completeness.json'))
        assert any(row['topic'] == 'calculations' and row['status'] != 'complete' for row in contract['contracts'])
        assert contract['independent_semantic_validation'] == 'not validated'
        assert any('Directory' in page['title'] for page in site['pages'])
        assert b'xlink:href=' in output.read('application_hierarchy.svg')
        assert report['search_index'] and report['verified_pages'] == len(site['pages'])
        assert b'Functional Documentation' in output.read(module['page'])
        assert b'Technical Documentation' in output.read(module['page'])
        assert b'id="L2"' in output.read(next(file['source'] for file in site['files'] if file['path'] == path))
        assert b'initNavTree' in output.read('index.html')
        assert not any(name.startswith('sections/') for name in output.namelist())

def test_record_format_and_qualified_build_aliases_reconcile_without_guessing():
    export = BytesIO()
    member = "EXPORT/QRPGLESRC/WORK.RPGLE"
    with ZipFile(export, "w") as archive:
        archive.writestr(member, "**free\ndcl-f PANEL workstn;\ndcl-f LIMITS disk extfile('LIVE/LIMITS');\nexfmt PROMPT;\nchain reservation CAPACITY;\n")
        archive.writestr("EXPORT/QDDSSRC/PANEL.DSPF", "     A          R PROMPT\n     A            FIELD01       10A\n")
        archive.writestr("EXPORT/QDDSSRC/CAPACITY.PF", "     A          R CAPACITYR\n")
        archive.writestr("EXPORT/QCLSRC/BUILD.CLLE", "PGM\nCRTPF FILE(LIVE/LIMITS) SRCFILE(QDDSSRC) SRCMBR(CAPACITY)\nENDPGM\n")
    discovery = discover(export.getvalue())
    sources = SourceEvidence(export.getvalue(), discovery)
    ref = sources.spans(member)[0]
    authored = [{"id": ref["id"], "category": "file declaration", "path": member, "start": 2,
                 "target": "LIVE/LIMITS", "resolution": "unresolved", "resolved": "", "evidence": [ref["id"]],
                 "claim_id": "demo"}]
    edges = reconcile_edges(discovery, authored, sources)
    assert any(row["target"] == "PROMPT" and row["resolved"] == "EXPORT/QDDSSRC/PANEL.DSPF" for row in edges)
    assert any(row["target"] == "CAPACITY" and row["resolved"] == "EXPORT/QDDSSRC/CAPACITY.PF" for row in edges)
    assert any(row["target"] in {"LIVE/LIMITS", "LIMITS"} and row["resolved"] == "EXPORT/QDDSSRC/CAPACITY.PF"
               for row in edges)


def test_declared_update_lineage_and_contract_applicability():
    tables = {"STOCK": [{"id": "layout", "path": "QSQLSRC/STOCK.SQL", "name": "STOCK",
                         "fields": [{"name": "UNITS", "line": 2}, {"name": "MARKER", "line": 3}]}]}
    results = list(sql_update_bindings("WORK.SQLRPGLE", ["exec sql update stock",
        "set units = coalesce(:qty,0), marker = :flag where id = :key;"], tables))
    assert {row["field"]: row["input_variables"] for row in results} == {"UNITS": ["QTY"], "MARKER": ["FLAG"]}
    assert all(row["line"] == 2 for row in results)
    assert contract_status(["formula"], [], signals=["bounded source assertion"]) == ("missing evidence", "evidenced", ["formula"])
    assert contract_status(["formula"], [{"formula": "qty + 1"}]) == ("evidence qualified", "evidenced", [])
