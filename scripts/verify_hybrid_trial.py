"""Verify one completed hybrid trial offline from immutable saved wire artifacts."""

import argparse
from copy import deepcopy
import json
from pathlib import Path
import re
import sys
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.agent_validation import validate_agent_output
from app.agents import SourceAnalysisOutput, collect_dependencies, scoped_dependencies
from app.dependency_reconciliation import identity, statement_targets
from app.discovery import discover
from app.material_obligations import material_obligation_report
from app.repository_manifest import build_manifest
from app.source_coverage import source_processing_report
from app.source_evidence import SourceEvidence
from app.store import digest, encode
from scripts.hybrid_trial import isolated_review, scope_location_report, scoped_discovery


class VerificationError(ValueError):
    pass


def saved_file(folder, name, expected_sha=None):
    if not re.fullmatch(r"(?:plan|provenance|analysis|result|request-\d{3}|response-\d{3})\.json", name):
        raise VerificationError("Unexpected historical artifact reference")
    path = folder / name
    if not path.is_file() or path.is_symlink():
        raise VerificationError(f"Historical artifact unavailable: {name}")
    if path.stat().st_size > 4 * 1024 * 1024:
        raise VerificationError(f"Historical artifact exceeds diagnostic byte limit: {name}")
    raw = path.read_bytes()
    if expected_sha and digest(raw) != expected_sha:
        raise VerificationError(f"Historical artifact checksum mismatch: {name}")
    return json.loads(raw), digest(raw)


def planned_wire_contexts(plan, rows):
    """Map each immutable request to one planned context and at most one correction."""
    if (len(rows) < len(plan["contexts"]) or len(rows) > plan["budgets"]["max_model_requests"]):
        raise VerificationError("Saved request count violates the planned trial budget")
    first_context, retried = {}, set()
    next_context = 0
    for index, row in enumerate(rows, 1):
        if row.get("index") != index:
            raise VerificationError("Request order differs from saved plan")
        retry_of = row.get("retry_of")
        if retry_of is None:
            if next_context >= len(plan["contexts"]):
                raise VerificationError("Unplanned source context in saved wire")
            context_index = next_context
            first_context[index] = context_index
            next_context += 1
        else:
            if (retry_of not in first_context or retry_of in retried or
                    row.get("retry_reason") not in {"structured_validation", "incomplete:max_output_tokens"}):
                raise VerificationError("Saved correction retry has no unique prior request")
            context_index = first_context[retry_of]
            retried.add(retry_of)
        yield row, context_index
    if next_context != len(plan["contexts"]):
        raise VerificationError("Saved wire omits a planned source context")


def wire_outputs(folder, plan, provenance, sources):
    rows = provenance.get("requests", [])
    outputs, diagnostics, checks = [], [], []
    for index, (row, context_index) in enumerate(planned_wire_contexts(plan, rows), 1):
        retry_of = row.get("retry_of")
        planned = plan["contexts"][context_index]
        request, request_sha = saved_file(folder, row["request_file"], row["request_sha256"])
        response, response_sha = saved_file(folder, row["response_file"], row["response_sha256"])
        if (request.get("model") != "gpt-5-mini" or request.get("store") is not False
                or request.get("max_output_tokens") != plan["budgets"]["max_output_tokens"]
                or row.get("request_bytes") != (folder / row["request_file"]).stat().st_size
                or row["request_bytes"] > plan["budgets"]["max_request_bytes"]
                or row.get("http_status") != 200 or response.get("status") != "completed"
                or response.get("incomplete_details")):
            raise VerificationError("Saved request or response violates trial transport limits")
        prompt = request["input"][0]["content"]
        prompt = prompt if isinstance(prompt, str) else prompt[0]
        prompt = prompt if isinstance(prompt, str) else prompt["text"]
        context, _ = json.JSONDecoder().raw_decode(prompt)
        if (context.get("scope") != planned["scope"] or context.get("sections") != planned["sections"]
                or [ref["id"] for ref in context["evidence"]] !=
                [ref["id"] for ref in planned["evidence"]]):
            raise VerificationError("Saved prompt differs from planned source context")
        for ref in planned["evidence"]:
            actual = sources.resolve(ref["id"])
            if not actual or any(actual.get(key) != ref[key] for key in
                                 ("path", "start", "end", "sha256") if key in ref):
                raise VerificationError("Planned evidence does not match the source snapshot")
        usage = response.get("usage") or {}
        if (usage.get("input_tokens") != row.get("usage", {}).get("input_tokens")
                or usage.get("output_tokens") != row.get("usage", {}).get("output_tokens")
                or (usage.get("output_tokens_details") or {}).get("reasoning_tokens") !=
                row.get("usage", {}).get("reasoning_tokens")
                or usage.get("output_tokens", 0) > plan["budgets"]["max_output_tokens"]):
            raise VerificationError("Saved provider usage differs from provenance or cap")
        messages = [item for item in response.get("output", []) if item.get("type") == "message"]
        texts = [part["text"] for message in messages for part in message.get("content", [])
                 if part.get("type") == "output_text"]
        if len(texts) != 1:
            raise VerificationError("Expected one completed structured response")
        model_output = SourceAnalysisOutput.model_validate_json(texts[0]).model_dump()
        current = {ref["id"] for ref in context["evidence"]}
        kept, rejected = scoped_dependencies(model_output["dependencies"],
            SimpleNamespace(scope=planned["scope"]), current, sources)
        outputs.append({"dependencies": kept})
        diagnostics.extend({"context": index, **item} for item in rejected)
        checks.append({"index": index, "retry_of": retry_of, "context_index": context_index + 1,
                       "request_sha256": request_sha,
                       "response_sha256": response_sha, "scope": planned["scope"],
                       "raw_claims": len(model_output["claims"]),
                       "raw_observations": len(model_output["material_observations"]),
                       "accepted_dependency_proposals": len(kept),
                       "rejected_dependency_proposals": len(rejected)})
    for key in ("input_tokens", "output_tokens", "reasoning_tokens", "total_tokens"):
        if sum((row.get("usage") or {}).get(key) or 0 for row in rows) != (
                provenance.get("actual_consumption") or {}).get(key):
            raise VerificationError("Provider usage totals differ from saved provenance")
    if sum(row["reserved_tokens"] for row in rows) != provenance.get("reserved_tokens"):
        raise VerificationError("Reserved budget differs from saved provenance")
    return outputs, diagnostics, checks


def verify(trial, source, reviewed_material, output):
    trial, source, output = trial.resolve(), source.resolve(), output.resolve()
    if (not trial.is_dir() or not source.is_file() or output.exists()
            or trial == output or trial in output.parents or output in trial.parents):
        raise VerificationError("Use an existing trial and source with a new, separate output directory")
    plan, plan_sha = saved_file(trial, "plan.json")
    provenance, provenance_sha = saved_file(trial, "provenance.json")
    saved_analysis, analysis_sha = saved_file(trial, "analysis.json")
    saved_result, result_sha = saved_file(trial, "result.json")
    if (plan.get("schema") != "bounded-hybrid-trial/v1" or plan.get("mode") != "live"
            or plan.get("role") not in {"A1", "A2"}
            or digest(source) != plan.get("source_sha256")):
        raise VerificationError("Saved trial identity or source snapshot differs")
    discovery = discover(source)
    discovery["repository_manifest"] = build_manifest(discovery, source)
    sources = SourceEvidence(source, discovery)
    try:
        outputs, rejected, wire = wire_outputs(trial, plan, provenance, sources)
        scoped = scoped_discovery(discovery, (), plan["members"])
        review_raw = reviewed_material.read_bytes() if reviewed_material else None
        if bool(plan.get("review_sha256")) != bool(review_raw):
            raise VerificationError("Reviewed material input is missing or unexpected")
        review = isolated_review(review_raw, plan["source_sha256"], discovery,
                                 plan["members"], plan["role"])
        if review and review["review_sha256"] != plan["review_sha256"]:
            raise VerificationError("Reviewed material differs from saved trial")
        if review:
            scoped["material_obligations"] = review["obligations"]
            scoped["material_review"] = {"schema": review["schema"]}
            scoped["material_equivalences"] = review["equivalences"]
        analysis = deepcopy(saved_analysis)
        analysis["dependencies"], binding_diagnostics = collect_dependencies(
            outputs, sources, discovery, with_diagnostics=True)
        sources.repository_manifest = scoped["repository_manifest"]
        analysis["metrics"]["source_processing"] = source_processing_report(
            plan["role"], sources, analysis, analysis["metrics"].get("execution_events", []))
        locations = scope_location_report(analysis, plan["ranges"], sources)
        validation = validate_agent_output(plan["role"], analysis, scoped, sources)
        material = material_obligation_report(plan["role"], analysis, scoped)
        def inside_submitted_primary(edge):
            return any(context["scope"] == edge["path"] and ref["path"] == edge["path"]
                       and ref["start"] <= edge["start"] <= edge.get("end", edge["start"]) <= ref["end"]
                       for context in plan["contexts"] for ref in context["evidence"])
        verified_sql = []
        for edge in discovery.get("edges", []):
            if edge.get("category") not in {"SQL read", "SQL insert", "SQL update", "SQL delete"}:
                continue
            if not inside_submitted_primary(edge):
                continue
            line = sources.lines(edge["path"])[edge["start"] - 1]
            if identity(edge["target"]) in {identity(target) for target in
                    statement_targets(edge["category"], line)}:
                verified_sql.append({"path": edge["path"], "start": edge["start"],
                                     "end": edge.get("end", edge["start"]),
                                     "category": edge["category"], "lexical_target": edge["target"],
                                     "origin": "independent discovery", "analyst_citation_accepted": False})
        verified_calls = [{"path": edge["path"], "start": edge["start"], "end": edge["end"],
                           "lexical_target": edge["lexical_target"],
                           "export_source_identity": edge["export_source_identity"],
                           "intended_build_output": edge["intended_build_output"],
                           "runtime_binding": edge["runtime_binding"]}
                          for edge in analysis["dependencies"] if edge["category"] == "program call"
                          and edge["origin_verification"] != "unsupported"]
        observed_reasons = [row["support_exclusion_reason"] for row in material["observed"]]
        historical_reasons = [row.get("support_exclusion_reason")
                              for row in saved_result.get("structured_observations", [])]
        result = {"schema": "bounded-hybrid-offline-verification/v1",
                  "mode": "historical-diagnostic-only", "inference_requests": 0,
                  "source_sha256": plan["source_sha256"], "role": plan["role"],
                  "input_sha256": {"plan": plan_sha, "provenance": provenance_sha,
                                   "analysis": analysis_sha, "result": result_sha}, "wire": wire,
                  "rejected_dependency_proposals": rejected,
                  "rejected_binding_proposals": binding_diagnostics,
                  "dependencies": analysis["dependencies"],
                  "source_verified_call_sites": verified_calls,
                  "independent_discovery_sql_sites": verified_sql,
                  "observation_dispositions": {
                      "current": sum(not row.get("historical") for row in material["observed"]),
                      "historical": len(material.get("historical_observations", [])) +
                          sum(bool(row.get("historical")) for row in material["observed"]),
                      "unresolved_current": sum(not row.get("historical") and
                          row.get("validated_status") == "unresolved" for row in material["observed"])},
                  "supporting_dependencies": locations["supporting_dependencies"],
                  "target_range_errors": locations["errors"],
                  "observation_rejection_reasons": observed_reasons,
                  "historical_observation_reasons": historical_reasons,
                  "observation_reasons_preserved": observed_reasons == historical_reasons,
                  "quality_gate": "BLOCKED" if (observed_reasons != historical_reasons or
                      locations["errors"] or validation["status"] not in
                      {"PASSED", "PASSED_WITH_LIMITATIONS"} or material["status"] != "supported") else
                      "SCOPED_CHECKS_PASSED",
                  "reviewed_obligations": {"status": material["status"],
                                           "outstanding": material["outstanding"]},
                  "remaining_semantic_gap_ids": [row["id"] for row in material["outstanding"]],
                  "scoped_validation": {"status": validation["status"],
                                        "errors": validation["errors"],
                                        "responsibilities": validation["obligations"]},
                  "full_repository_readiness": "NOT_ASSESSED"}
        output.mkdir(parents=True)
        (output / "verification.json").write_bytes(encode(result))
        return result
    finally:
        sources.files.close()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--trial", type=Path, required=True)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--reviewed-material", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        result = verify(args.trial, args.source, args.reviewed_material, args.output)
    except (VerificationError, ValueError, OSError, KeyError, TypeError) as exc:
        parser.exit(2, f"offline hybrid verification: {exc}\n")
    print(json.dumps({"verification": str(args.output / "verification.json"),
                      "inference_requests": result["inference_requests"]}, indent=2))


if __name__ == "__main__":
    main()
