"""Focused contracts for the bounded hybrid harness; no inference in these tests."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest

from app.agents import AgentContext, SourceAnalysisOutput, collect_dependencies, scoped_dependencies
from app.agent_runner import OutputValidationFailed, run_role
from scripts.hybrid_trial import (TrialError, WireBudget, applicable_sections, fixture_classification,
                                  isolated_review, out_of_range, scoped_discovery,
                                  scope_location_report, select_contexts)
from scripts.verify_hybrid_trial import VerificationError, planned_wire_contexts, saved_file, verify
from app.store import digest
from pathlib import Path


def context(path, ident="S1", start=1, end=4):
    return AgentContext(evidence=[{"id": ident, "path": path, "start": start, "end": end}],
                        claims=[], feedback="", sections=["programs"], scope=path)


def test_hybrid_trial_member_selection_keeps_related_context():
    selected = context("QCLSRC/RUN.CLLE", "S1", 1, 4)
    selected.evidence.append({"id": "S2", "path": "QRPGLESRC/CALLER.RPGLE", "start": 1, "end": 2})
    selected.related_members = ["QRPGLESRC/CALLER.RPGLE"]
    other = context("QCLSRC/OTHER.CLLE")
    sources = SimpleNamespace(paths={"QCLSRC/RUN.CLLE": {"line_count": 4}},
                              responsibilities={"QCLSRC/RUN.CLLE": {"A1": ["programs"]}},
                              source_status=lambda path: "available")
    with patch("scripts.hybrid_trial.source_contexts", return_value=iter([other, selected])):
        found = select_contexts({}, sources, "A1", ["QCLSRC/RUN.CLLE"],
                                {"QCLSRC/RUN.CLLE": [(2, 3)]}, 1)
    assert found == [selected]
    assert selected.related_members == ["QRPGLESRC/CALLER.RPGLE"]
    assert "2-3" in selected.feedback
    assert selected.sections == ["programs"]


def test_hybrid_trial_context_sections_preserve_program_call_branch_duties():
    sources = SimpleNamespace(responsibilities={"QRPGLESRC/CONTROL.RPGLE": {
        "A1": ["programs", "calls", "rules"]}})
    discovery = {"facts": [{"path": "QRPGLESRC/CONTROL.RPGLE", "start": 4,
                             "category": "branch rule"}]}
    assert applicable_sections(discovery, sources, "A1", "QRPGLESRC/CONTROL.RPGLE", [(4, 4)]) == [
        "programs", "rules"]


def test_hybrid_trial_context_sections_preserve_database_interface_duties():
    sources = SimpleNamespace(responsibilities={"QRPGLESRC/CONTROL.SQLRPGLE": {
        "A2": ["database", "interfaces"]}})
    assert applicable_sections({"facts": []}, sources, "A2",
                               "QRPGLESRC/CONTROL.SQLRPGLE", [(4, 4)]) == ["database", "interfaces"]


def test_hybrid_trial_member_selection_rejects_unassigned_role():
    sources = SimpleNamespace(paths={"A.CSV": {"line_count": 2}},
                              responsibilities={"A.CSV": {"A2": ["classification"]}},
                              source_status=lambda path: "available")
    with pytest.raises(TrialError, match="no responsibility"):
        select_contexts({}, sources, "A1", ["A.CSV"], {"A.CSV": [(1, 1)]}, 1)


def test_hybrid_trial_budget_counts_retries_and_persists_exact_bytes(tmp_path):
    budget = WireBudget(tmp_path, 1, 15000, 2000, 1000)
    request = SimpleNamespace(content=json.dumps({"model": "gpt-5-mini", "store": False,
        "max_output_tokens": 2000, "input": "source only"}).encode())
    response = SimpleNamespace(status_code=200, aread=lambda: asyncio.sleep(0, result=(
        b'{"status":"completed","usage":{"input_tokens":12,"output_tokens":5,'
        b'"total_tokens":17,"output_tokens_details":{"reasoning_tokens":2}}}')))
    asyncio.run(budget.on_request(request))
    asyncio.run(budget.on_response(response))
    assert budget.requests[0]["response_sha256"]
    assert budget.report()["actual_consumption"]["reasoning_tokens"] == 2
    assert (tmp_path / budget.requests[0]["request_file"]).read_bytes() == request.content
    with pytest.raises(TrialError, match="budget"):
        asyncio.run(budget.on_request(request))


def test_hybrid_trial_budget_rejects_missing_output_cap(tmp_path):
    budget = WireBudget(tmp_path, 2, 15000, 2000, 1000)
    with pytest.raises(TrialError, match="output-token cap"):
        asyncio.run(budget.on_request(SimpleNamespace(content=b'{"model":"gpt-5-mini","store":false}')))


def test_hybrid_trial_wire_cap_mapping_and_incomplete_retry_accounting(tmp_path):
    budget = WireBudget(tmp_path, 2, 30000, 8000, 1000)
    request = SimpleNamespace(content=b'{"model":"gpt-5-mini","store":false,"max_output_tokens":8000}')
    incomplete = SimpleNamespace(status_code=200, aread=lambda: asyncio.sleep(0, result=(
        b'{"status":"incomplete","incomplete_details":{"reason":"max_output_tokens"},'
        b'"usage":{"input_tokens":20,"output_tokens":8000,"total_tokens":8020,'
        b'"output_tokens_details":{"reasoning_tokens":5000}}}')))
    asyncio.run(budget.on_request(request))
    asyncio.run(budget.on_response(incomplete))
    assert budget.response_problem() == "incomplete:max_output_tokens"
    budget.mark_retry()
    asyncio.run(budget.on_request(request))
    assert budget.requests[1]["retry_of"] == 1
    assert budget.requests[1]["retry_reason"] == "incomplete:max_output_tokens"
    assert budget.report()["actual_consumption"]["total_tokens"] == 8020
    assert budget.report()["actual_consumption"]["reasoning_tokens"] == 5000


def test_hybrid_trial_rejects_parseable_incomplete_response():
    payload = {"claims": [], "gaps": [], "dependencies": [], "material_observations": []}
    response = SimpleNamespace(usage_details={"input_token_count": 20, "output_token_count": 30},
                               finish_reason="stop", value=payload, text=json.dumps(payload))
    agent = SimpleNamespace(run=AsyncMock(return_value=response))
    retry = Mock()
    with patch("app.agent_runner.make_agent", return_value=(agent, SourceAnalysisOutput)):
        with pytest.raises(OutputValidationFailed, match="incomplete after one retry"):
            asyncio.run(run_role("A1", context("QCLSRC/RUN.CLLE").model_dump(), None,
                                 "gpt-5-mini", max_output_tokens=8000,
                                 response_check=lambda: "incomplete:max_output_tokens",
                                 retry_marker=retry))
    assert agent.run.await_count == 2
    assert all(call.kwargs["options"]["max_output_tokens"] == 8000
               for call in agent.run.await_args_list)
    retry.assert_called_once_with()


def test_hybrid_trial_evidence_integrity_rejects_outside_direct_site():
    result = {"claims": [{"id": "A1-00001", "detail": {"evidence_locations": [
        {"evidence_id": "S1", "start": 4, "end": 4, "role": "direct"}]}}],
        "dependencies": [], "material_observations": []}
    sources = SimpleNamespace(resolve=lambda key: {"path": "QCLSRC/RUN.CLLE"})
    assert out_of_range(result, {"QCLSRC/RUN.CLLE": [(2, 3)]}, sources)


def test_hybrid_trial_reviewed_answers_are_not_added_to_inference_discovery():
    discovery = {"repository_manifest": {"inventory": [{"entry_type": "file", "path": "A.CSV",
        "source_type": "Data fixture", "responsibilities": {"A2": ["classification"]},
        "evidence_spans": []}]}, "facts": []}
    scoped = scoped_discovery(discovery, [context("A.CSV")], ["A.CSV"])
    assert "material_obligations" not in scoped
    assert "material_review" not in scoped
    assert isolated_review(None, "0" * 64, discovery, ["A.CSV"], "A2") is None


def test_hybrid_trial_fixture_classification_is_deterministic():
    discovery = {"repository_manifest": {"inventory": [{"entry_type": "file", "path": "A.CSV",
        "source_type": "Data fixture", "responsibilities": {"A2": ["classification"]}}]}, "facts": []}
    sources = SimpleNamespace(lines=lambda path: ["ID,VALUE", "1,2"])
    assert fixture_classification(discovery, sources, ["A.CSV"])[0]["matches_current"]


def test_hybrid_trial_scoped_completeness_retains_all_member_spans():
    discovery = {"repository_manifest": {"inventory": [
        {"entry_type": "file", "path": "RUN.CLLE", "evidence_spans": [{"id": "S1"}, {"id": "S2"}]},
        {"entry_type": "file", "path": "OTHER.CLLE", "evidence_spans": [{"id": "S3"}]}]}}
    scoped = scoped_discovery(discovery, [context("RUN.CLLE")], ["RUN.CLLE"])
    assert [row["path"] for row in scoped["repository_manifest"]["inventory"]] == ["RUN.CLLE"]
    assert len(scoped["repository_manifest"]["inventory"][0]["evidence_spans"]) == 2


def unrelated_sources():
    root = Path(__file__).parent / "fixtures/hybrid_trial_unrelated"
    primary = "PAYROLL/QCLSRC/RUNPAY.CLLE"
    related = "WAREHOUSE/QRPGLESRC/SHIP.RPGLE"
    refs = {"S-primary": {"id": "S-primary", "path": primary, "start": 1, "end": 3},
            "S-related": {"id": "S-related", "path": related, "start": 1, "end": 4}}
    return primary, related, SimpleNamespace(
        paths={primary: {"member": "RUNPAY"}, related: {"member": "SHIP"}},
        resolve=lambda key: refs.get(key),
        lines=lambda path: (root / path).read_text(encoding="utf-8").splitlines())


def repeated_origin_sources():
    root = Path(__file__).parent / "fixtures/hybrid_trial_unrelated"
    origin = "WAREHOUSE/QCLSRC/RUNSHIP.CLLE"
    target = "WAREHOUSE/QRPGLESRC/SHIP.RPGLE"
    refs = {"S-first": {"id": "S-first", "path": origin, "start": 1, "end": 8},
            "S-second": {"id": "S-second", "path": origin, "start": 9, "end": 15},
            "S-target": {"id": "S-target", "path": target, "start": 1, "end": 4}}
    sources = SimpleNamespace(paths={origin: {"member": "RUNSHIP"}, target: {"member": "SHIP"}},
        resolve=lambda key: refs.get(key),
        lines=lambda path: (root / path).read_text(encoding="utf-8").splitlines())
    return origin, target, sources


def test_hybrid_trial_later_cited_span_accepts_exact_statement_coordinates():
    origin, target, sources = repeated_origin_sources()
    candidate = {"evidence": ["S-first", "S-second", "S-target"],
                 "target": "WAREHOUSE/SHIP", "target_path": None,
                 "category": "program call", "certainty": "observed", "start": 14, "end": 14}
    kept, rejected = scoped_dependencies([candidate], SimpleNamespace(scope=origin),
                                         set(candidate["evidence"]), sources)
    assert rejected == []
    edge, = collect_dependencies([{"dependencies": kept}], sources)
    assert (edge["start"], edge["end"], edge["id"]) == (14, 14, "S-second")
    assert edge["origin_verification"] == "cited source statement and target identity"


def test_hybrid_trial_repeated_sites_across_same_origin_member_spans():
    origin, _, sources = repeated_origin_sources()
    candidate = {"evidence": ["S-first", "S-second", "S-target"],
                 "target": "WAREHOUSE/SHIP", "target_path": None,
                 "category": "program call", "certainty": "observed", "start": None, "end": None}
    kept, rejected = scoped_dependencies([candidate], SimpleNamespace(scope=origin),
                                         set(candidate["evidence"]), sources)
    assert rejected == []
    edges = collect_dependencies([{"dependencies": kept}], sources)
    assert [(edge["start"], edge["id"]) for edge in edges] == [(2, "S-first"), (14, "S-second")]
    assert all(edge["origin_verification"] != "unsupported" for edge in edges)


def test_qualified_call_site_dedup_keeps_libraries_and_repeated_sites():
    from types import SimpleNamespace

    path = "INVENTORY/QCLSRC/RUN.CLLE"
    lines = ["CALL PGM(EAST/POST)", "CALL PGM(WEST/POST)", "CALL PGM(EAST/POST)"]
    ref = {"id": "S-run", "path": path, "start": 1, "end": 3}
    sources = SimpleNamespace(paths={path: {"member": "RUN"}}, resolve={"S-run": ref}.get,
                              lines=lambda _: lines)
    def proposal(target, line, *, bad_binding=False):
        return {"evidence": ["S-run"], "target": target,
                "target_path": "INVENTORY/QCLSRC/POST.CLLE" if bad_binding else None,
                "category": "program call", "certainty": "observed", "start": line, "end": line,
                "file": path if bad_binding else None}

    verified, rejected = collect_dependencies([{"dependencies": [
        proposal("EAST/POST", 1, bad_binding=True), proposal("EAST/POST", 1),
        proposal("WEST/POST", 2), proposal("EAST/POST", 3)]}], sources,
        with_diagnostics=True)
    assert [(row["start"], row["lexical_target"]) for row in verified] == [
        (1, "EAST/POST"), (2, "WEST/POST"), (3, "EAST/POST")]
    assert len(rejected) == 1 and rejected[0]["diagnostic_only"] is True
    assert all(row["runtime_binding"] == "unverified" and row["intended_build_output"] is None
               for row in verified)


def test_build_declared_output_does_not_establish_export_or_runtime_binding():
    from types import SimpleNamespace

    caller = "INVENTORY/QCLSRC/RUN.CLLE"
    builder = "INVENTORY/QCLSRC/BUILD.CLLE"
    exported = "INVENTORY/QRPGLESRC/POST.RPGLE"
    content = {caller: ["CALL PGM(EAST/POST)"],
               builder: ["CRTBNDRPG PGM(EAST/POST) SRCFILE(EAST/QRPGLESRC) SRCMBR(POST)"],
               exported: ["**free", "return;"]}
    ref = {"id": "S-run", "path": caller, "start": 1, "end": 1}
    sources = SimpleNamespace(paths={path: {"member": path.rsplit("/", 1)[-1].split(".")[0]}
                                     for path in content}, resolve={"S-run": ref}.get,
                              lines=lambda path: content[path])
    candidate = {"evidence": ["S-run"], "target": "EAST/POST", "target_path": None,
                 "category": "program call", "certainty": "observed", "start": 1, "end": 1}
    edge, = collect_dependencies([{"dependencies": [candidate]}], sources)
    assert edge["intended_build_output"]["output"] == "EAST/POST"
    assert edge["intended_build_output"]["status"] == "declared_intent_only"
    assert edge["export_source_identity"] is None and edge["runtime_binding"] == "unverified"


def test_offline_four_wire_contexts_keep_each_bounded_correction_with_its_source():
    plan = {"contexts": [{"scope": "INVENTORY/QCLSRC/RUN.CLLE"},
                         {"scope": "INVENTORY/QRPGLESRC/CHECK.RPGLE"}],
            "budgets": {"max_model_requests": 6}}
    rows = [{"index": 1}, {"index": 2, "retry_of": 1,
                            "retry_reason": "structured_validation"},
            {"index": 3}, {"index": 4, "retry_of": 3,
                             "retry_reason": "structured_validation"}]
    assert [(row["index"], context) for row, context in planned_wire_contexts(plan, rows)] == [
        (1, 0), (2, 0), (3, 1), (4, 1)]
    with pytest.raises(VerificationError, match="unique prior"):
        list(planned_wire_contexts(plan, [*rows, {"index": 5, "retry_of": 3,
                                                  "retry_reason": "structured_validation"}]))


def test_hybrid_trial_multiple_cited_spans_produce_one_unresolved_fallback():
    origin, _, sources = repeated_origin_sources()
    candidate = {"evidence": ["S-first", "S-second"], "target": "MISSING",
                 "target_path": None, "category": "program call", "certainty": "observed",
                 "start": None, "end": None}
    edges, rejected = collect_dependencies([{"dependencies": [candidate]}], sources,
                                           with_diagnostics=True)
    assert edges == [] and len(rejected) == 1
    assert rejected[0]["diagnostic_anchor"] is True
    assert rejected[0]["resolution"] == "unsupported binding"


def test_hybrid_trial_supporting_dependency_does_not_cover_target_range():
    primary, _, sources = unrelated_sources()
    edge = {"id": "S-primary", "path": primary, "start": 2, "end": 2,
            "category": "program call", "target": "PAYROLL/POSTPAY",
            "origin_verification": "cited source statement and target identity"}
    result = {"claims": [], "dependencies": [edge], "material_observations": [],
              "metrics": {"execution_events": [{"status": "completed", "input": {
                  "evidence_refs": [{"id": "S-primary", "path": primary,
                                     "start": 1, "end": 3}]}}]}}
    scoped = scope_location_report(result, {primary: [(3, 3)]}, sources)
    assert scoped["errors"] == []
    assert scoped["supporting_dependencies"][0]["target_obligation_coverage"] is False


def test_hybrid_trial_dependency_origin_and_statement_site_are_preserved():
    primary, related, sources = unrelated_sources()
    candidate = {"evidence": ["S-primary", "S-related"], "target": "PAYROLL/POSTPAY",
                 "target_path": None, "category": "program call", "certainty": "observed",
                 "start": 2, "end": 2}
    kept, rejected = scoped_dependencies([candidate], SimpleNamespace(scope=primary),
                                         {"S-primary", "S-related"}, sources)
    assert rejected == []
    assert kept[0]["evidence"] == ["S-primary", "S-related"]
    edge = collect_dependencies([{"dependencies": kept}], sources)[0]
    assert (edge["path"], edge["start"], edge["origin_evidence_id"]) == (primary, 2, "S-primary")
    assert edge["origin_verification"] == "cited source statement and target identity"


def test_hybrid_trial_rejects_reversed_supporting_member_dependency():
    primary, related, sources = unrelated_sources()
    candidate = {"evidence": ["S-related", "S-primary"], "target": "SHIP",
                 "target_path": related, "category": "program call", "certainty": "observed",
                 "start": 2, "end": 2}
    kept, rejected = scoped_dependencies([candidate], SimpleNamespace(scope=primary),
                                         {"S-primary", "S-related"}, sources)
    assert kept == []
    assert rejected[0]["reason"] == "first_citation_is_not_primary_origin"


def test_declaration_first_sql_proposal_does_not_remove_discovery_site():
    from io import BytesIO
    from zipfile import ZipFile

    from app.discovery import discover
    from app.source_evidence import SourceEvidence

    origin = "WAREHOUSE/QRPGLESRC/CHECK.SQLRPGLE"
    declaration = "WAREHOUSE/QDDSSRC/STOCK.PF"
    archive = BytesIO()
    with ZipFile(archive, "w") as source:
        source.writestr(origin, "**free\nexec sql select QTY into :qty from STOCK;\nreturn;\n")
        source.writestr(declaration, "     A          R STOCKREC\n     A            QTY            7P 0\n")
    raw = archive.getvalue()
    discovery = discover(raw)
    sources = SourceEvidence(raw, discovery)
    origin_id = sources.spans(origin)[0]["id"]
    declaration_id = sources.spans(declaration)[0]["id"]
    candidate = {"target": "STOCK", "target_path": declaration, "category": "SQL read",
                 "certainty": "observed", "start": 2, "end": 2,
                 "evidence": [declaration_id, origin_id]}
    accepted, rejected = scoped_dependencies([candidate], SimpleNamespace(scope=origin),
                                              {origin_id, declaration_id}, sources)
    assert accepted == []
    assert rejected[0]["reason"] == "first_citation_is_not_primary_origin"
    assert candidate["evidence"] == [declaration_id, origin_id]
    assert collect_dependencies([{"dependencies": accepted}], sources, discovery) == []
    site, = [edge for edge in discovery["edges"] if edge["path"] == origin and edge["category"] == "SQL read"]
    assert (site["start"], site["end"], site["target"]) == (2, 2, "STOCK")


def test_hybrid_trial_rejects_source_statement_target_reversal():
    primary, related, sources = unrelated_sources()
    candidate = {"evidence": ["S-primary", "S-related"], "target": "SHIP",
                 "target_path": related, "category": "program call", "certainty": "observed",
                 "start": 2, "end": 2}
    edges, rejected = collect_dependencies([{"dependencies": [candidate]}], sources,
                                           with_diagnostics=True)
    assert edges == []
    edge = rejected[0]
    assert edge["path"] == primary
    assert edge["origin_verification"] == "unsupported"
    assert edge["resolved"] == ""


def test_hybrid_trial_rejects_annotated_evidence_ids_without_repair():
    primary, _, sources = unrelated_sources()
    candidate = {"evidence": ["S-primary: line 2"], "target": "PAYROLL/POSTPAY"}
    kept, rejected = scoped_dependencies([candidate], SimpleNamespace(scope=primary),
                                         {"S-primary"}, sources)
    assert kept == []
    assert rejected[0]["reason"] == "invalid_evidence_id_or_target"


def test_hybrid_trial_historical_artifacts_remain_immutable(tmp_path):
    trial = tmp_path / "historical"
    trial.mkdir()
    artifact = trial / "response-001.json"
    artifact.write_bytes(b'{"status":"completed"}')
    before = digest(artifact)
    _, observed = saved_file(trial, artifact.name, before)
    assert observed == before == digest(artifact)
    with pytest.raises(VerificationError, match="new, separate output"):
        verify(trial, artifact, None, trial / "output")
    assert digest(artifact) == before
