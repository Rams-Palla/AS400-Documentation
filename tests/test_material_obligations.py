"""Negative controls for separately reviewed A1/A2 material facts."""

import asyncio
import json
from contextlib import contextmanager
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

import pytest

from app import agents
from app.agent_validation import completeness_gate, validate_agent_output
from app.assembly import assemble, traceability_sidecar
from app.completeness import coverage_ledger
from app.discovery import discover
from app.material_obligations import _direct_support_reason, material_obligation_report
from app.repository_manifest import build_manifest
from app.source_coverage import source_processing_report
from app.source_evidence import SourceEvidence


ROOT = Path(__file__).parent / "fixtures" / "ibmi_reference"
RELEASE = "QRPGLESRC/RELEASE.RPGLE"
ORDERLOG = "QSQLSRC/ORDERLOG.SQL"


def test_ibmi_structured_update_requires_same_effect_at_direct_site():
    path = "WAREHOUSE/QRPGLESRC/RESTOCK.SQLRPGLE"
    effect = "STOCK update attempted for item and site"
    observation = {"path": path, "sha256": "source-hash", "start": 12, "end": 12,
                   "kind": "database", "evidence_id": "S-restock", "condition": "qty > 0",
                   "action": None, "outcome": effect}
    claim = {"section": "database", "certainty": "observed", "evidence": ["S-restock"],
             "detail": {"preconditions": ["qty > 0"], "affected_data": [effect],
                        "evidence_locations": [{"evidence_id": "S-restock", "role": "direct",
                                                "start": 12, "end": 12, "condition": "qty > 0",
                                                "effect": "STOCK update committed"}]}}
    refs = {"S-restock": {"path": path, "sha256": "source-hash", "start": 10, "end": 15}}
    assert _direct_support_reason(claim, observation, refs, strict=True) == "direct_location_effect_mismatch"
    claim["detail"]["evidence_locations"][0]["effect"] = effect
    assert _direct_support_reason(claim, observation, refs, strict=True) is None


def test_retry_supersedes_only_explicit_verified_material_identity():
    from types import SimpleNamespace

    base = {"path": "INVENTORY/QRPGLESRC/CHECK.RPGLE", "start": 7, "end": 7,
            "kind": "branch", "evidence_id": "S-check", "condition": "qty < 0",
            "action": "assign rc='BAD'; return", "outcome": "rc='BAD'; returns"}
    old = {**base, "proposition": "first phrasing", "status": "unresolved",
           "reason": "direct_location_effect_mismatch", "claim_exclusion_reason":
           "direct_location_effect_mismatch", "origin_batch": "1", "observation_index": 1}
    unrelated = {**old, "outcome": "rc='OTHER'; returns", "observation_index": 2}
    replacement = {**base, "proposition": "revised phrasing", "status": "supported",
                   "origin_batch": "1r", "observation_index": 1, "claim_index": 1,
                   "replaces_observation_index": 1}
    value = {"material_observations": [replacement]}
    ref = {"id": "S-check", "path": base["path"], "sha256": "source-hash", "start": 1, "end": 9}
    sources = SimpleNamespace(resolve={"S-check": ref}.get)
    agents.preserve_unresolved(value, [old, unrelated], [replacement], sources)
    assert value["historical_material_observations"][0]["superseded_by"] == "1r:1"
    assert value["historical_material_observations"][0]["reason"] == "direct_location_effect_mismatch"
    assert value["material_observations"] == [replacement, unrelated]


def test_retry_same_site_without_explicit_link_remains_current():
    prior = {"path": "INVENTORY/QRPGLESRC/CHECK.RPGLE", "start": 7, "end": 7,
             "kind": "branch", "evidence_id": "S-check", "condition": "qty < 0",
             "action": "assign rc='BAD'; return", "outcome": "rc='BAD'; returns",
             "status": "unresolved", "origin_batch": "1", "observation_index": 1,
             "claim_exclusion_reason": "direct_location_effect_mismatch"}
    current = {**prior, "status": "supported", "origin_batch": "1r"}
    value = {"material_observations": [current]}
    agents.preserve_unresolved(value, [prior], [current])
    assert len(value["material_observations"]) == 2
    assert value["material_observations"][1].get("superseded_by") is None


@pytest.mark.parametrize("change", ["wrong_index", "wrong_batch", "wrong_guard",
                                    "contradictory_outcome",
                                    "wrong_evidence_id"])
def test_retry_replacement_rejects_invalid_link_batch_or_material_anchor(change):
    from types import SimpleNamespace

    base = {"path": "INVENTORY/QRPGLESRC/CHECK.RPGLE", "start": 7, "end": 7,
            "kind": "branch", "evidence_id": "S-check", "condition": "qty < 0",
            "action": "assign rc='BAD'; return", "outcome": "rc='BAD'; returns"}
    old = {**base, "status": "unresolved", "origin_batch": "1", "observation_index": 2,
           "reason": "invalid_claim_citation"}
    replacement = {**base, "status": "supported", "claim_index": 1,
                   "origin_batch": "1r", "observation_index": 1,
                   "replaces_observation_index": 2}
    if change == "wrong_index":
        replacement["replaces_observation_index"] = 1
    elif change == "wrong_batch":
        replacement["origin_batch"] = "2r"
    elif change == "wrong_guard":
        replacement["condition"] = "qty >= 0"
    elif change == "contradictory_outcome":
        replacement["outcome"] = "rc='OK'; returns"
    else:
        replacement["evidence_id"] = "S-other"
    ref = {"id": "S-check", "path": base["path"], "sha256": "source-hash", "start": 1, "end": 9}
    value = {"material_observations": [replacement]}
    agents.preserve_unresolved(value, [old], [replacement],
                               SimpleNamespace(resolve={"S-check": ref}.get))
    assert value["historical_material_observations"] == []
    assert value["material_observations"] == [replacement, old]


def test_ibmi_retry_contradictory_effect_keeps_rejected_attempt_current():
    from types import SimpleNamespace

    path = "WAREHOUSE/QRPGLESRC/RESTOCK.SQLRPGLE"
    old = {"path": path, "start": 12, "end": 12, "kind": "database",
           "evidence_id": "S-restock", "condition": "sqlcode = 0", "action": None,
           "outcome": "STOCK row committed", "status": "unresolved",
           "origin_batch": "3", "observation_index": 2,
           "reason": "direct_location_effect_mismatch"}
    corrected = {**old, "outcome": "STOCK update attempted", "status": "supported",
                 "claim_index": 1, "origin_batch": "3r", "observation_index": 1,
                 "replaces_observation_index": 2}
    source = SimpleNamespace(resolve={"S-restock": {"id": "S-restock", "path": path,
        "sha256": "source-hash", "start": 10, "end": 15}}.get)
    value = {"material_observations": [corrected]}
    agents.preserve_unresolved(value, [old], [corrected], source)
    assert value["historical_material_observations"] == []
    assert value["material_observations"] == [corrected, old]
    assert old["reason"] == "direct_location_effect_mismatch"


def test_superseded_observation_remains_in_history_without_current_count():
    old = {"path": "INVENTORY/QRPGLESRC/CHECK.RPGLE", "sha256": "source-hash",
           "start": 7, "end": 7, "kind": "branch", "proposition": "old finding",
           "outcome": "rc='BAD'; returns", "status": "unresolved",
           "superseded_by": "1r:1", "claim_exclusion_reason": "direct_location_effect_mismatch"}
    current = {**old, "proposition": "new finding", "superseded_by": None}
    report = material_obligation_report("A1", {"claims": [],
        "material_observations": [old, current]}, {"facts": [], "repository_manifest": {"inventory": []}})
    assert report["totals"]["observed"] == 1
    assert report["totals"]["historical"] == 1
    assert report["observed"][0]["historical"] is True


@contextmanager
def reference_sources():
    archive = BytesIO()
    with ZipFile(archive, "w") as target:
        for path in (RELEASE, ORDERLOG):
            target.write(ROOT / path, path)
    raw = archive.getvalue()
    discovery = discover(raw)
    discovery["repository_manifest"] = build_manifest(discovery, raw)
    source = SourceEvidence(raw, discovery)
    try:
        reference = json.loads((ROOT / "reference.json").read_text(encoding="utf-8"))
        discovery["material_obligations"] = [
            {**row, "kind": "branch" if row["id"] in {"B001", "B002", "B003"} else "database",
             "sha256": source.paths[row["path"]]["sha256"]} for row in reference["assertions"]]
        yield discovery, source
    finally:
        source.files.close()


def finding(source, ident, claim_id=None, *, generic=False, effect=None):
    expected = next(row for row in json.loads((ROOT / "reference.json").read_text(encoding="utf-8"))["assertions"]
                    if row["id"] == ident)
    path = expected["path"]
    span = source.read(path, expected["start"])
    outcome = effect or expected["outcome"]
    detail = {"kind": "business policy" if ident in {"B001", "B002", "B003"} else "data lineage"}
    if not generic:
        detail["evidence_locations"] = [{"evidence_id": span["id"], "start": expected["start"],
                                          "end": expected["end"], "role": "direct"}]
        if ident in {"B001", "B002", "B003"}:
            detail["branches"] = [{"condition": expected["proposition"], "action": outcome,
                                   "outcome": outcome}]
        else:
            detail["affected_data"] = [outcome]
    claim = {"id": claim_id or ident, "section": "rules" if ident in {"B001", "B002", "B003"} else "database",
             "text": expected["proposition"], "certainty": "observed", "evidence": [span["id"]], "detail": detail}
    observation = {"path": path, "sha256": source.paths[path]["sha256"],
                   "start": expected["start"], "end": expected["end"], "kind": "branch" if claim["section"] == "rules" else "database",
                   "proposition": expected["proposition"], "outcome": expected["outcome"],
                   "status": "supported", "claim_id": claim["id"], "batch": "1"}
    return claim, observation


def report_for(discovery, role, findings):
    return material_obligation_report(role, {"claims": [claim for claim, _ in findings],
                                             "material_observations": [row for _, row in findings]}, discovery)


def test_ibmi_v1_branch_paraphrase_is_source_backed_review_question_only():
    with reference_sources() as (discovery, source):
        discovery["material_obligations"] = [row for row in discovery["material_obligations"]
                                             if row["id"] == "B001"]
        claim, observation = finding(source, "B001", effect="HOLD returned from stock check")
        observation["proposition"] = "Stock check stops when the hold flag is set"
        observation["outcome"] = "HOLD returned from stock check"
        report = report_for(discovery, "A1", [(claim, observation)])
    assert report["totals"]["supported"] == 0
    assert report["observed"][0]["direct_support"] is True
    candidate = next(row for row in report["unapproved_semantic_review_candidates"]
                     if row["obligation_id"] == "B001")
    assert candidate["obligation_id"] == "B001"
    assert candidate["v2_contract_eligible"] is False
    assert candidate["observation"]["outcome"] == observation["outcome"]


def test_reference_material_obligations_keep_same_span_outcomes_separate():
    with reference_sources() as (discovery, source):
        findings = [finding(source, ident) for ident in ("B001", "B002", "B003")]
        full = report_for(discovery, "A1", findings)
        missing = report_for(discovery, "A1", [findings[0], findings[2]])
        shared_span = finding(source, "B002")
        shared_span[1]["claim_id"] = findings[0][0]["id"]
        same_claim = report_for(discovery, "A1", [findings[0], shared_span, findings[2]])
        sql = report_for(discovery, "A2", [finding(source, ident) for ident in ("B004", "B005")])
        sql_missing = report_for(discovery, "A2", [finding(source, "B004")])
    assert full["totals"]["supported"] == 3
    assert sql["totals"]["supported"] == 2
    assert [row["id"] for row in missing["outstanding"]] == ["B002"]
    assert [row["id"] for row in same_claim["outstanding"]] == ["B002"]
    assert [row["id"] for row in sql_missing["outstanding"]] == ["B005"]


def test_generic_wrong_effect_wrong_role_stale_hash_and_exclusion_cannot_close_expected():
    with reference_sources() as (discovery, source):
        generic = finding(source, "B001", generic=True)
        wrong = finding(source, "B004", effect="row removed")
        wrong_role = finding(source, "B002")
        wrong_role[1]["role"] = "A2"
        stale = finding(source, "B003")
        stale[1]["sha256"] = "stale"
        excluded = finding(source, "B005")
        excluded[1]["status"] = "not_applicable"
        a1 = report_for(discovery, "A1", [generic, wrong_role, stale])
        a2 = report_for(discovery, "A2", [wrong, excluded])
    assert {row["id"] for row in a1["outstanding"]} == {"B001", "B002", "B003"}
    assert {row["id"] for row in a2["outstanding"]} == {"B004", "B005"}
    assert a2["totals"]["not_applicable"] == 1


def test_unrelated_ibmi_application_reports_each_direct_support_failure():
    with reference_sources() as (discovery, source):
        claim, observation = finding(source, "B001")
        assert observation["path"].startswith("QRPGLESRC/")
        cases = [
            (None, observation, "no_accepted_claim"),
            (claim, {**observation, "sha256": "stale"}, "invalid_observation_identity"),
            ({**claim, "certainty": "inferred"}, observation, "claim_not_observed"),
            ({**claim, "detail": {"kind": "business policy"}}, observation, "no_direct_evidence_location"),
            ({**claim, "detail": {**claim["detail"], "evidence_locations": [
                {**claim["detail"]["evidence_locations"][0], "end": observation["end"] + 1}]}},
             observation, "direct_location_does_not_match_observation"),
            ({**claim, "section": "programs"}, observation,
             "claim_section_not_applicable_to_observation_kind"),
            ({**claim, "detail": {**claim["detail"], "branches": [
                {"condition": "different", "action": "different", "outcome": "different"}]}},
             observation, "structured_effect_does_not_match_observation"),
        ]
        for candidate, row, reason in cases:
            report = material_obligation_report("A1", {"claims": [candidate] if candidate else [],
                "material_observations": [row]}, discovery)
            assert report["observed"][0]["validated_status"] == "unresolved"
            assert report["observed"][0]["support_exclusion_reason"] == reason
        unresolved = material_obligation_report("A1", {"claims": [claim],
            "material_observations": [{**observation, "status": "unresolved"}]}, discovery)
        assert unresolved["observed"][0]["validated_status"] == "unresolved"


def test_filtering_records_original_indexes_and_exclusion_reasons():
    claims = [{"section": "rules", "evidence": ["primary"]},
              {"section": "overview", "evidence": ["primary"]},
              {"section": "rules", "evidence": ["other"]},
              {"section": "rules", "evidence": ["primary"]},
              {"section": "rules", "evidence": ["primary"]},
              {"section": "rules", "evidence": ["missing"]}]
    value = {"claims": claims, "material_observations": [
        {"claim_index": index} for index in (1, 2, 3, 4, 5, 6, 7, None)]}
    agents.link_material_observations(value, [claims[0]], ["rules"], {"primary", "other"},
                                      {"primary"}, [claims[3], claims[4]])
    assert [(row["original_claim_index"], row["claim_index"], row["claim_exclusion_reason"])
            for row in value["material_observations"]] == [
                (1, 1, None), (2, None, "claim_outside_assigned_sections"),
                (3, None, "claim_lacks_primary_evidence"),
                (4, None, "invalid_claim_citation"), (5, None, "invalid_claim_citation"),
                (6, None, "claim_evidence_not_available"),
                (7, None, "claim_index_out_of_range"), (None, None, "no_claim_index")]
    assert [row["observation_index"] for row in value["material_observations"]] == list(range(1, 9))


def test_cross_batch_cached_observations_and_unhinted_ai_findings_reconcile(monkeypatch):
    with reference_sources() as (discovery, source):
        first, first_observation = finding(source, "B001")
        second, second_observation = finding(source, "B002")
        # The independent expectation is the only required population; no parser fact is used here.
        discovery["facts"] = [row for row in discovery["facts"] if row.get("category") == "inventory"]
        outputs = []
        for batch, claim, observation in (("1", first, first_observation), ("2", second, second_observation)):
            claim.pop("id")
            observation.pop("claim_id")
            observation.pop("sha256")
            observation.pop("batch")
            observation["claim_index"] = 1
            outputs.append({"claims": [claim], "gaps": [], "dependencies": [],
                            "material_observations": [observation], "_batch": batch})

        async def cached_analysis(*_args, **_kwargs):
            return outputs, {"requests": 0, "input_tokens": 0, "output_tokens": 0,
                             "estimated_cost": None, "model": "gpt-5-mini", "cache_hits": 2,
                             "execution_events": []}, "source-analysis/v1"

        monkeypatch.setattr(agents, "AGENT_RUNTIME", "direct")
        monkeypatch.setattr(agents, "remote_analysis", cached_analysis)
        result = agents.run_agent("A1", discovery, [], "", sources=source)
        observed = result["material_observations"]
        material = material_obligation_report("A1", result, discovery)
    assert [(row["batch"], row["claim_id"]) for row in observed] == [("1", "A1-00001"), ("2", "A1-00002")]
    assert [(row["original_claim_index"], row["accepted_claim_index"], row["status"])
            for row in observed] == [(None, 1, "supported"), (None, 1, "supported")]
    assert [(row["origin_batch"], row["observation_index"]) for row in observed] == [("1", 1), ("2", 1)]
    assert material["totals"]["supported"] == 2
    assert [row["id"] for row in material["outstanding"]] == ["B003"]


def test_remote_analysis_reads_backward_compatible_cached_observations(monkeypatch):
    with reference_sources() as (discovery, source):
        claim, observation = finding(source, "B001")
        claim.pop("id")
        cached = {"claims": [claim], "gaps": [], "dependencies": [],
                  "material_observations": [{key: observation[key] for key in
                                             ("path", "start", "end", "kind", "proposition", "outcome", "status")}
                                            | {"claim_index": 1}]}

        class Cache:
            def exists(self, _key):
                return True

            def read(self, _key):
                return json.dumps(cached).encode("utf-8")

        monkeypatch.setattr(agents, "direct_settings", lambda: {"primary": "gpt-5-mini"})
        context = agents.AgentContext(evidence=source.spans(RELEASE), claims=[], feedback="", sections=["rules"],
                                      scope=RELEASE)
        outputs, metrics, _ = asyncio.run(agents.remote_analysis("A1", [context], (Cache(), "fixture"), source))
    assert metrics["cache_hits"] == 1
    assert metrics["execution_events"][0]["status"] == "response_cache_hit"
    assert outputs[0]["_batch"] == "1"
    assert outputs[0]["material_observations"][0]["claim_index"] == 1
    assert outputs[0]["material_observations"][0]["observation_index"] == 1
    assert outputs[0]["material_observations"][0]["origin_batch"] == "1"
    assert outputs[0]["material_observations"][0]["status"] == "supported"
    assert metrics["requests"] == 0


def test_remote_analysis_replays_cached_observation_provenance(monkeypatch):
    with reference_sources() as (discovery, source):
        claim, observation = finding(source, "B001")
        claim.pop("id")
        cached = {"claims": [claim], "gaps": [], "dependencies": [],
                  "material_observations": [{key: observation[key] for key in
                                             ("path", "start", "end", "kind", "proposition", "outcome", "status")}
                                            | {"claim_index": 1, "original_claim_index": 3,
                                               "observation_index": 4, "origin_batch": "1r"}]}

        class Cache:
            def exists(self, _key):
                return True

            def read(self, _key):
                return json.dumps(cached).encode("utf-8")

        monkeypatch.setattr(agents, "direct_settings", lambda: {"primary": "gpt-5-mini"})
        context = agents.AgentContext(evidence=source.spans(RELEASE), claims=[], feedback="", sections=["rules"],
                                      scope=RELEASE)
        outputs, metrics, _ = asyncio.run(agents.remote_analysis("A1", [context], (Cache(), "fixture"), source))
    assert metrics["cache_hits"] == 1
    row = outputs[0]["material_observations"][0]
    assert (row["claim_index"], row["original_claim_index"], row["observation_index"], row["origin_batch"]) == (
        1, 3, 4, "1r")


def test_zero_claim_batch_remains_unresolved_after_aggregation(monkeypatch):
    with reference_sources() as (discovery, source):
        _, observation = finding(source, "B001")
        observation.pop("claim_id")
        observation.pop("batch")
        observation.pop("sha256")
        observation["claim_index"] = None

        async def empty_analysis(*_args, **_kwargs):
            return [{"claims": [], "gaps": [], "dependencies": [],
                     "material_observations": [observation], "_batch": "1"}], {
                "requests": 0, "input_tokens": 0, "output_tokens": 0, "estimated_cost": None,
                "model": "gpt-5-mini", "cache_hits": 1, "execution_events": []}, "source-analysis/v1"

        monkeypatch.setattr(agents, "AGENT_RUNTIME", "direct")
        monkeypatch.setattr(agents, "remote_analysis", empty_analysis)
        result = agents.run_agent("A1", discovery, [], "", sources=source)
    row = result["material_observations"][0]
    assert (row["claim_id"], row["reported_status"], row["status"]) == (None, "supported", "unresolved")
    assert row["support_exclusion_reason"] == "unlinked_in_response"


def test_pre_a3_gate_reports_known_material_gaps_without_hiding_processing_status():
    with reference_sources() as (discovery, source):
        analyses = {}
        for role in ("A1", "A2"):
            events = [{"agent": role, "batch": str(index), "scope": path, "status": "response_cache_hit",
                       "input": {"evidence_refs": [{key: span[key] for key in ("id", "path", "start", "end")}
                                                   for span in source.spans(path)]}}
                      for index, path in enumerate(source.index(), 1)]
            report = source_processing_report(role, source, {}, events)
            analysis = {"claims": [], "gaps": ["review pending"], "material_observations": [],
                        "metrics": {"source_processing": report}}
            validation = validate_agent_output(role, analysis, discovery, source)
            analysis["metrics"]["validation"] = validation
            analyses[role] = analysis
        gate = completeness_gate(discovery, analyses)
    assert gate["outstanding_material_obligations"]
    assert gate["material_obligations"]["A1"]["totals"]["expected"] == 3
    assert gate["material_obligations"]["A2"]["totals"]["expected"] == 2
    assert gate["status"] != "COMPLETE"


def test_legacy_source_analysis_response_and_unmeasured_disposition():
    legacy = agents.SourceAnalysisOutput.model_validate({"claims": [], "gaps": [], "dependencies": []})
    assert legacy.material_observations == []
    assert material_obligation_report("A1", {"claims": [], "material_observations": []},
                                      {"inventory": []})["status"] == "NOT_MEASURED"


def test_a3_local_author_retains_distinct_b001_b002_outcomes_on_same_span():
    with reference_sources() as (discovery, source):
        first, _ = finding(source, "B001")
        second, _ = finding(source, "B002")
        second["text"] = first["text"]
        draft = agents.local_author(discovery, [{"claims": [first, second], "gaps": []}], "")

    assert first["evidence"] == second["evidence"]
    assert [row["detail"]["branches"] for row in draft["claims"] if row["section"] == "rules"] == [
        first["detail"]["branches"], second["detail"]["branches"]]


def test_a3_no_source_fallback_retains_b002_when_b001_is_authored(monkeypatch):
    with reference_sources() as (discovery, source):
        first, second = [finding(source, ident)[0] for ident in ("B001", "B002")]
        # The no-source contract uses discovery evidence and the basic claim shape.
        discovery["facts"].append(source.read(RELEASE, 4))
        first, second = [{key: row[key] for key in ("id", "section", "text", "evidence")}
                         for row in (first, second)]

        async def authored_first(*_args, **_kwargs):
            authored = {key: first[key] for key in ("section", "text", "evidence")}
            metrics = {"requests": 0, "input_tokens": 0, "output_tokens": 0,
                       "estimated_cost": None, "model": "gpt-5-mini", "cache_hits": 0}
            return [{"claims": [authored], "gaps": []}], metrics, "analysis/v1"

        monkeypatch.setattr(agents, "AGENT_RUNTIME", "direct")
        monkeypatch.setattr(agents, "remote_analysis", authored_first)
        draft = agents.run_agent("A3", discovery, [{"claims": [first, second], "gaps": []}], "", section="rules")

    assert [row["text"] for row in draft["claims"]] == [first["text"], second["text"]]
    assert {row["upstream_claim_id"]: row["disposition"]
            for row in draft["metrics"]["validation"]["claim_lineage"]} == {"B001": "retained", "B002": "retained"}


def test_a3_preservation_reports_missing_b002_despite_matching_b001_citation():
    with reference_sources() as (discovery, source):
        first, _ = finding(source, "B001")
        second, _ = finding(source, "B002")
        second["text"] = first["text"]
        draft = {"claims": [{**first, "id": "A3-00001"}], "gaps": []}
        validation = validate_agent_output("A3", draft, discovery, source,
                                           prior=[{"claims": [first, second]}])

    lineage = {row["upstream_claim_id"]: row for row in validation["claim_lineage"]}
    assert lineage["B001"]["claim_ids"] == ["A3-00001"]
    assert lineage["B002"]["disposition"] == "unresolved"
    assert lineage["B002"]["claim_ids"] == []
    assert validation["dimensions"]["preservation"] == "INCOMPLETE"
    assert validation["dimensions"]["semantic_assurance"] == "UNVERIFIED"


def test_a3_preservation_leaves_ambiguous_b001_targets_unresolved():
    with reference_sources() as (discovery, source):
        upstream, _ = finding(source, "B001")
        draft = {"claims": [{**upstream, "id": ident} for ident in ("A3-00001", "A3-00002")], "gaps": []}
        validation = validate_agent_output("A3", draft, discovery, source, prior=[{"claims": [upstream]}])

    row, = validation["claim_lineage"]
    assert row["upstream_claim_id"] == "B001"
    assert row["disposition"] == "unresolved"
    assert row["claim_ids"] == []
    assert row["gap"]


@pytest.mark.parametrize("field", ["affected_data", "exceptions", "lineage"])
def test_a3_assembly_distinguishes_b004_b005_structured_detail(field):
    with reference_sources() as (discovery, source):
        claims = []
        for position, ident in enumerate(("B004", "B005"), 1):
            upstream, observation = finding(source, ident)
            # Use a shared SQL span and identical prose to isolate the structured field.
            claims.append({**upstream, "id": f"A3-{position:05}", "text": "Order log maintenance.",
                           "detail": {"kind": "data lineage", field: [observation["outcome"]]}})
        assert claims[0]["evidence"] == claims[1]["evidence"]
        review = {"issues": [], "gaps": [], "verdicts": [
            {"claim_id": row["id"], "status": "supported", "reason": "Fixture evidence."} for row in claims]}
        doc = assemble({"name": "Reference"}, discovery, {"claims": claims, "gaps": []}, review, source)

    database = next(section["claims"] for section in doc["sections"] if section["id"] == "database")
    assert {row["id"]: row["detail"][field] for row in database} == {
        row["id"]: row["detail"][field] for row in claims}
    for key in ("semantic_id", "stable_id"):
        assert len({row[key] for row in database}) == 2


def test_a3_final_lineage_links_reference_claims_merges_and_gaps():
    with reference_sources() as (discovery, source):
        branches = [finding(source, ident)[0] for ident in ("B001", "B002", "B003")]
        effects = [finding(source, ident)[0] for ident in ("B004", "B005")]
        equivalent = {**effects[0], "id": "B004-equivalent"}
        analysis = {"A1": {"claims": branches}, "A2": {"claims": [*effects, equivalent]}}
        # Leave B002 unauthored and let review reject B003. Author B004 twice to exercise assembly merging.
        claims = [{**row, "id": f"A3-{position:05}"} for position, row in enumerate(
            [branches[0], branches[2], *effects, equivalent], 1)]
        review = {"issues": [], "gaps": [], "verdicts": [
            {"claim_id": row["id"], "status": "unsupported" if row["id"] == "A3-00002" else "supported",
             "reason": "Review rejected the claim." if row["id"] == "A3-00002" else "Fixture evidence."}
            for row in claims]}
        doc = assemble({"name": "Reference"}, discovery, {"claims": claims, "gaps": []}, review, source,
                       analysis=analysis)

    rows = doc["quality"]["claim_lineage"]
    lineage = {row["upstream_claim_id"]: row for row in rows}
    assert len(rows) == len(lineage) == 6
    assert {ident: (row["disposition"], row["claim_ids"]) for ident, row in lineage.items()} == {
        "B001": ("retained", ["A3-00001"]), "B002": ("unresolved", []), "B003": ("rejected", []),
        "B004": ("retained", ["A3-00003"]), "B004-equivalent": ("merged", ["A3-00003"]),
        "B005": ("retained", ["A3-00004"]),
    }
    final_ids = {row["id"] for section in doc["sections"] for row in section["claims"]}
    assert final_ids == {row["claim_id"] for row in doc["traceability"]}
    assert {ident for row in rows for ident in row["claim_ids"]} == final_ids
    assert all(row["gap"] in doc["gaps"] for row in rows if not row["claim_ids"])
    preservation = doc["quality"]["a3_preservation"]
    assert (preservation["retained"], preservation["merged"], preservation["rejected"],
            preservation["unresolved"]) == (3, 1, 1, 1)
    assert (preservation["numerator"], preservation["denominator"], preservation["ratio"]) == (4, 6, .6667)


def test_contextual_citation_reach_does_not_raise_direct_documentation_coverage():
    with reference_sources() as (discovery, source):
        contextual, _ = finding(source, "B001", generic=True)
        review = {"issues": [], "gaps": [], "verdicts": [
            {"claim_id": contextual["id"], "status": "supported", "reason": "Review fixture."}]}
        doc = assemble({"name": "Reference"}, discovery, {"claims": [contextual], "gaps": []}, review, source)
    quality = doc["quality"]
    assert quality["coverage_dimensions"]["direct_documentation"]["numerator"] == 0
    assert quality["coverage_dimensions"]["contextual_citation_reach"]["numerator"] == 1
    assert quality["coverage_dimensions"]["contextual_citation_reach"]["denominator"] == 2
    assert quality["gates"]["documentation_coverage"]["status"] == "FAIL"
    assert quality["gates"]["rule_semantic_accuracy"]["status"] == "NOT VALIDATED"


def test_processed_source_without_findings_stays_separate_from_analysis_and_documentation():
    with reference_sources() as (discovery, source):
        analysis = {"A1": {"claims": [], "metrics": {"source_processing": {"summary": {
            "files_processed": 1, "files_eligible": 1, "spans_submitted": 1, "spans_expected": 1}}}}}
        doc = assemble({"name": "Reference"}, discovery, {"claims": [], "gaps": []},
                       {"issues": [], "gaps": []}, source, analysis=analysis)
    dimensions = doc["quality"]["coverage_dimensions"]
    assert dimensions["source_processing"]["A1"]["numerator"] == 1
    assert dimensions["accepted_analysis_findings"]["numerator"] == 0
    assert dimensions["direct_documentation"]["numerator"] == 0
    assert doc["quality"]["verified_citations_percent"] is None


def test_program_purpose_and_processing_require_narrow_direct_locations():
    with reference_sources() as (discovery, source):
        ref = source.read(RELEASE, 4)
        claim = {"id": "program-purpose", "section": "programs", "text": "Program overview.",
                 "certainty": "observed", "evidence": [ref["id"]],
                 "detail": {"purpose": "Release processing", "steps": ["Process release"]}}
        contextual = coverage_ledger(discovery, source, [claim])
        direct = coverage_ledger(discovery, source, [{**claim, "detail": {
            **claim["detail"], "evidence_locations": [{"evidence_id": ref["id"], "start": ref["start"],
                                                    "end": ref["start"], "role": "direct"}]}}])
    before = next(row for row in contextual if row["path"] == RELEASE)
    after = next(row for row in direct if row["path"] == RELEASE)
    assert {"purpose", "processing"}.isdisjoint(before["covered_responsibilities"])
    assert {"purpose", "processing"} <= set(after["covered_responsibilities"])


def test_source_document_sidecar_reconciles_lineage_pages_and_gaps():
    with reference_sources() as (discovery, source):
        upstream, _ = finding(source, "B001")
        authored = {**upstream, "id": "A3-00001"}
        review = {"issues": [], "gaps": [], "verdicts": [
            {"claim_id": authored["id"], "status": "supported", "reason": "Review fixture."}]}
        doc = assemble({"name": "Reference"}, discovery, {"claims": [authored], "gaps": []}, review,
                       source, analysis={"A1": {"claims": [upstream]}})
    assets = {"claim.html": b'<article id="finding-A3-00001"></article>'}
    sidecar = traceability_sidecar(doc, {"A3-00001": "claim.html#finding-A3-00001"}, assets)
    assert sidecar["upstream_findings"][0]["final_claim_ids"] == ["A3-00001"]
    assert sidecar["final_claims"][0]["published_page"] == "claim.html#finding-A3-00001"
    assert next(row for row in sidecar["source_members"] if row["path"] == RELEASE)[
        "direct_final_claim_ids"] == ["A3-00001"]
    assert any(row["path"] == ORDERLOG for row in sidecar["gaps"])
    with pytest.raises(ValueError, match="missing published anchor"):
        traceability_sidecar(doc, {"A3-00001": "claim.html#missing"}, assets)
    doc["traceability"][0]["evidence"][0]["end"] = 10**6
    with pytest.raises(ValueError, match="invalid source span"):
        traceability_sidecar(doc, {"A3-00001": "claim.html#finding-A3-00001"}, assets)
