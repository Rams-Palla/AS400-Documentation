"""Isolated, bounded A1/A2 IBM i hybrid trial; never registers a workflow run."""

import argparse
import asyncio
from copy import deepcopy
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.agent_validation import validate_agent_output
from app.agents import (A1_SECTIONS, A2_SECTIONS, SourceAnalysisOutput, blueprint,
                        collect_dependencies, remote_analysis, source_contexts)
from app.direct import PRIMARY_MODEL, direct_settings
from app.discovery import discover
from app.material_obligations import material_obligation_report
from app.repository_manifest import build_manifest, dependency_graph, responsibilities
from app.reviewed_material import validate_reviewed_material
from app.source_coverage import source_processing_report
from app.source_evidence import SourceEvidence
from app.store import digest, encode


class TrialError(ValueError):
    pass


def ranges_arg(values):
    result = {}
    for value in values:
        try:
            path, span = value.rsplit(":", 1)
            start, end = (int(part) for part in span.split("-", 1))
        except (ValueError, TypeError) as exc:
            raise TrialError("Use --range MEMBER:START-END with one-based inclusive lines") from exc
        if not path or not 1 <= start <= end:
            raise TrialError("Invalid evidence range")
        result.setdefault(path, []).append((start, end))
    return result


def applicable_sections(discovery, sources, role, path, ranges):
    """Map every scheduled duty and observed source signal to a valid analyst section."""
    allowed = blueprint(role)[0]["sections"]
    duty_sections = ({"programs": "programs", "calls": "programs", "rules": "rules",
                      "interpretation": "overview"} if role == "A1" else
                     {"database": "database", "interfaces": "interfaces", "structure": "structures",
                      "classification": "architecture"})
    duties = sources.responsibilities[path][role]
    unknown = set(duties) - set(duty_sections)
    if unknown:
        raise TrialError(f"Unmapped analyst responsibilities: {sorted(unknown)}")
    selected = {duty_sections[duty] for duty in duties}
    signals = A1_SECTIONS if role == "A1" else A2_SECTIONS
    for fact in discovery.get("facts", []):
        if fact["path"] == path and any(start <= fact["start"] <= end for start, end in ranges):
            section = signals.get(fact["category"])
            if section in allowed:
                selected.add(section)
    if not selected or selected - set(allowed):
        raise TrialError(f"Analyst responsibility has no valid blueprint section: {path}")
    return [section for section in allowed if section in selected]


def select_contexts(discovery, sources, role, members, ranges, max_contexts):
    if role not in {"A1", "A2"} or not members or len(set(members)) != len(members):
        raise TrialError("Select one analyst role and distinct member paths")
    if set(ranges) != set(members):
        raise TrialError("Supply at least one evidence range for every selected member")
    for path in members:
        row = sources.paths.get(path)
        if row is None or sources.source_status(path) != "available":
            raise TrialError(f"Selected source member is unavailable: {path}")
        if role not in sources.responsibilities.get(path, {}):
            raise TrialError(f"Role has no responsibility for member: {path}")
        if any(end > row["line_count"] for _, end in ranges[path]):
            raise TrialError(f"Evidence range exceeds member lines: {path}")
    sections = blueprint(role)[0]["sections"]
    contexts = [context for context in source_contexts(
        discovery, sources, "", sections, role)
        if context.scope in members and any(
            ref["path"] == context.scope and ref["start"] <= end and start <= ref["end"]
            for start, end in ranges[context.scope] for ref in context.evidence)]
    if not contexts or len(contexts) > max_contexts:
        raise TrialError("No matching source contexts or context limit exceeded")
    for path in members:
        if not any(context.scope == path for context in contexts):
            raise TrialError(f"Selected member has no matching context: {path}")
    for context in contexts:
        context.sections = applicable_sections(
            discovery, sources, role, context.scope, ranges[context.scope])
        context.feedback = ("Analyze only the selected primary-member lines: " +
                            ", ".join(f"{start}-{end}" for start, end in ranges[context.scope]) +
                            ". Retain supplied declarations and dependency context; report other behavior as a gap.")
    return contexts


def scoped_discovery(discovery, contexts, members):
    scoped = deepcopy(discovery)
    scoped["repository_manifest"]["inventory"] = [row for row in
        discovery["repository_manifest"]["inventory"]
        if row.get("entry_type") == "file" and row["path"] in members]
    return scoped


def isolated_review(raw, source_hash, discovery, members, role):
    if raw is None:
        return None
    document = validate_reviewed_material(raw, source_hash, discovery["repository_manifest"])
    selected = [row for row in document["obligations"] if row["path"] in members and role in row["roles"]]
    return {"schema": document["schema"], "source_sha256": source_hash,
            "obligations": selected,
            "equivalences": [row for row in document.get("equivalences", [])
                             if row["role"] == role and any(item["id"] == row["obligation_id"] for item in selected)],
            "review_sha256": digest(raw)}


def fixture_classification(discovery, sources, paths):
    rows = {row["path"]: row for row in discovery["repository_manifest"]["inventory"]
            if row.get("entry_type") == "file"}
    categories = {}
    for fact in discovery["facts"]:
        categories.setdefault(fact["path"], set()).add(fact["category"])
    checks = []
    for path in paths:
        row = rows.get(path)
        if row is None or row["source_type"] not in {"Data fixture", "Interface sample"}:
            raise TrialError(f"Fixture check needs a classified data fixture or interface sample: {path}")
        current = responsibilities(row["source_type"], categories.get(path, ()), sources.lines(path))
        checks.append({"path": path, "source_type": row["source_type"],
                       "manifest_responsibilities": row["responsibilities"],
                       "current_responsibilities": current,
                       "matches_current": current == row["responsibilities"]})
    return checks


class WireBudget:
    """Fail closed on every Azure HTTP request, including framework retries and tool turns."""

    def __init__(self, folder, max_requests, max_total_tokens, max_output_tokens, max_request_bytes):
        if min(max_requests, max_total_tokens, max_output_tokens, max_request_bytes) < 1:
            raise TrialError("All live inference limits must be positive")
        self.folder = folder
        self.max_requests = max_requests
        self.max_total_tokens = max_total_tokens
        self.max_output_tokens = max_output_tokens
        self.max_request_bytes = max_request_bytes
        self.requests = []
        self.reserved_tokens = 0
        self.pending_retry = None

    def response_problem(self):
        if not self.requests or self.requests[-1].get("response_file") is None:
            return None
        row = self.requests[-1]
        status = row.get("provider_status")
        reason = row.get("incomplete_reason")
        if status == "completed" and not reason:
            return None
        return f"{status or 'missing_status'}:{reason or 'not_reported'}"

    def mark_retry(self):
        if self.requests:
            self.pending_retry = {"retry_of": self.requests[-1]["index"],
                                  "retry_reason": self.response_problem() or "structured_validation"}

    async def on_request(self, request):
        body = request.content
        try:
            payload = json.loads(body)
        except (ValueError, UnicodeError) as exc:
            raise TrialError("Azure request body is not inspectable JSON") from exc
        if (payload.get("model") != PRIMARY_MODEL or payload.get("store") is not False
                or payload.get("max_output_tokens") != self.max_output_tokens):
            raise TrialError("Trial request lacks fixed deployment, non-storage, or output-token cap")
        if len(body) > self.max_request_bytes:
            raise TrialError("Trial request byte limit exceeded")
        # One token per UTF-8 byte plus framing margin is a conservative text bound.
        reserve = len(body) + 4096 + self.max_output_tokens
        if len(self.requests) >= self.max_requests or self.reserved_tokens + reserve > self.max_total_tokens:
            raise TrialError("Trial request or reserved token budget exceeded")
        index = len(self.requests) + 1
        name = f"request-{index:03}"
        (self.folder / f"{name}.json").write_bytes(body)
        self.requests.append({"index": index, "request_file": f"{name}.json",
                              "request_sha256": digest(body), "request_bytes": len(body),
                              "reserved_tokens": reserve, "response_file": None,
                              **(self.pending_retry or {})})
        self.pending_retry = None
        self.reserved_tokens += reserve

    async def on_response(self, response):
        if not self.requests:
            raise TrialError("Response arrived without a recorded request")
        body = await response.aread()
        row = self.requests[-1]
        name = f"response-{row['index']:03}.json"
        (self.folder / name).write_bytes(body)
        row.update(response_file=name, response_sha256=digest(body), http_status=response.status_code)
        try:
            provider = json.loads(body)
        except (ValueError, UnicodeError):
            provider = {}
        usage = provider.get("usage") or {}
        row["provider_status"] = provider.get("status")
        row["incomplete_reason"] = (provider.get("incomplete_details") or {}).get("reason")
        row["finish_reason"] = provider.get("finish_reason")
        row["usage"] = {"input_tokens": usage.get("input_tokens"),
                        "output_tokens": usage.get("output_tokens"),
                        "reasoning_tokens": (usage.get("output_tokens_details") or {}).get("reasoning_tokens"),
                        "total_tokens": usage.get("total_tokens") if isinstance(usage.get("total_tokens"), int)
                        else (usage["input_tokens"] + usage["output_tokens"]
                              if isinstance(usage.get("input_tokens"), int)
                              and isinstance(usage.get("output_tokens"), int) else None)}
        if response.status_code < 400 and (not isinstance(row["usage"]["input_tokens"], int)
                                           or not isinstance(row["usage"]["output_tokens"], int)
                                           or not isinstance(row["usage"]["reasoning_tokens"], int)
                                           or row["usage"]["reasoning_tokens"] > row["usage"]["output_tokens"]
                                           or row["usage"]["input_tokens"] + row["usage"]["output_tokens"]
                                           > row["reserved_tokens"]):
            raise TrialError("Provider usage is missing or exceeds reserved token budget")

    def report(self):
        return {"request_count": len(self.requests), "max_model_requests": self.max_requests,
                "max_total_tokens": self.max_total_tokens, "reserved_tokens": self.reserved_tokens,
                "actual_consumption": {key: sum((row.get("usage") or {}).get(key) or 0
                                                for row in self.requests) for key in
                                       ("input_tokens", "output_tokens", "reasoning_tokens", "total_tokens")},
                "pending_retry": self.pending_retry,
                "max_output_tokens": self.max_output_tokens, "max_request_bytes": self.max_request_bytes,
                "requests": self.requests}


def aggregate(role, outputs, totals, discovery, sources):
    claims, observations = [], []
    for output in outputs:
        SourceAnalysisOutput.model_validate({key: value for key, value in output.items() if key != "_batch"})
        first_claim = len(claims)
        for claim in output["claims"]:
            claims.append({**claim, "id": f"{role}-{len(claims)+1:05}"})
        for observation in output.get("material_observations", []):
            index = observation.get("claim_index")
            claim_id = claims[first_claim + index - 1]["id"] if index and 1 <= index <= len(output["claims"]) else None
            observations.append({**observation, "role": role,
                                 "sha256": sources.paths[observation["path"]]["sha256"]
                                 if observation["path"] in sources.paths else None,
                                 "claim_id": claim_id})
    dependencies, binding_diagnostics = collect_dependencies(outputs, sources, discovery,
                                                              with_diagnostics=True)
    history = [{**row, "role": role,
                "sha256": sources.paths.get(row["path"], {}).get("sha256")}
               for output in outputs for row in output.get("historical_material_observations", [])]
    result = {"claims": claims, "dependencies": dependencies,
               "dependency_diagnostics": binding_diagnostics,
               "material_observations": observations,
               "historical_material_observations": history,
              "gaps": [gap for output in outputs for gap in output["gaps"]],
              "metrics": {**totals, "agent": role}}
    result["metrics"]["source_processing"] = source_processing_report(
        role, sources, result, totals.get("execution_events", []))
    return result


def scope_location_report(result, ranges, sources):
    """Keep target findings separate from source-backed support in submitted spans."""
    issues, supporting = [], []
    def inside(path, start, end):
        return path in ranges and any(lo <= start <= end <= hi for lo, hi in ranges[path])
    submitted = [ref for event in result.get("metrics", {}).get("execution_events", [])
                 if event.get("status") == "completed"
                 for ref in event.get("input", {}).get("evidence_refs", [])]
    for claim in result["claims"]:
        for loc in (claim.get("detail") or {}).get("evidence_locations", []):
            ref = sources.resolve(loc["evidence_id"])
            if loc.get("role") == "direct" and not inside(
                    ref["path"] if ref else "",
                    loc["start"], loc["end"]):
                issues.append(f"{claim['id']} direct location outside selected ranges")
    for edge in result["dependencies"]:
        if edge.get("origin_verification") == "unsupported" or inside(
                edge["path"], edge["start"], edge.get("end", edge["start"])):
            continue
        ref = sources.resolve(edge["id"])
        if (ref and any(all(item.get(key) == ref.get(key) for key in
                            ("id", "path", "start", "end")) for item in submitted
                        if item.get("id") == edge["id"]) and ref["path"] == edge["path"]
                and ref["start"] <= edge["start"] <= edge.get("end", edge["start"]) <= ref["end"]
                and edge.get("origin_verification") in {
                    "cited deterministic statement", "cited source statement and target identity",
                    "cited target assignment and export identity"}):
            supporting.append({"path": edge["path"], "start": edge["start"],
                               "end": edge.get("end", edge["start"]), "category": edge["category"],
                               "target": edge["target"], "evidence_id": edge["id"],
                               "origin_verification": edge["origin_verification"],
                               "target_obligation_coverage": False})
        else:
            issues.append("Dependency site outside selected ranges or unverified submitted evidence")
    for row in result["material_observations"]:
        if row.get("status") == "supported" and not inside(row["path"], row["start"], row["end"]):
            issues.append("Structured observation outside selected ranges")
    return {"errors": issues, "supporting_dependencies": supporting}


def out_of_range(result, ranges, sources):
    return scope_location_report(result, ranges, sources)["errors"]


def run(args):
    source = args.source.resolve()
    output = args.output.resolve()
    if not source.is_file() or source.suffix.lower() != ".zip":
        raise TrialError("Source must be an existing ZIP export")
    if output.exists() or output == source.parent or source in output.parents:
        raise TrialError("Output must be a new, isolated directory")
    if args.role not in {"A1", "A2"}:
        raise TrialError("Only A1 and A2 are available for this trial")
    if min(args.max_contexts, args.max_model_requests, args.max_total_tokens,
           args.max_output_tokens, args.max_request_bytes) < 1:
        raise TrialError("All trial limits must be positive")
    ranges = ranges_arg(args.range)
    discovery = discover(source)
    discovery["repository_manifest"] = build_manifest(discovery, source)
    sources = SourceEvidence(source, discovery)
    try:
        contexts = select_contexts(discovery, sources, args.role, args.member, ranges, args.max_contexts)
        review = isolated_review(args.reviewed_material.read_bytes() if args.reviewed_material else None,
                                 discovery["archive_sha256"], discovery, args.member, args.role)
        scoped = scoped_discovery(discovery, contexts, args.member)
        fixtures = fixture_classification(discovery, sources, args.fixture)
        plan = {"schema": "bounded-hybrid-trial/v1", "mode": "dry-run" if not args.live else "live",
                "scope": "selected contexts only; never full-repository readiness",
                "source_sha256": discovery["archive_sha256"], "role": args.role,
                "members": args.member, "ranges": {k: v for k, v in ranges.items()},
                "contexts": [{"scope": c.scope, "evidence": [
                    {key: ref[key] for key in ("id", "path", "start", "end", "sha256") if key in ref}
                    for ref in c.evidence], "sections": c.sections} for c in contexts],
                "fixture_classification": fixtures,
                "review_sha256": review["review_sha256"] if review else None,
                "reviewed_obligation_count": len(review["obligations"]) if review else 0,
                "budgets": {"max_contexts": args.max_contexts, "max_model_requests": args.max_model_requests,
                            "max_total_tokens": args.max_total_tokens, "max_output_tokens": args.max_output_tokens,
                            "max_request_bytes": args.max_request_bytes}}
        output.mkdir(parents=True)
        (output / "plan.json").write_bytes(encode(plan))
        if not args.live:
            return plan
        if args.max_model_requests < len(contexts):
            raise TrialError("Request budget cannot cover the selected contexts")
        direct_settings()
        wire = WireBudget(output, args.max_model_requests, args.max_total_tokens,
                          args.max_output_tokens, args.max_request_bytes)
        try:
            outputs, totals, _ = asyncio.run(remote_analysis(args.role, contexts, None, sources,
                trial_transport={"request_hooks": {"request": [wire.on_request], "response": [wire.on_response]},
                                 "max_retries": 0, "max_output_tokens": args.max_output_tokens,
                                 "response_check": wire.response_problem, "retry_marker": wire.mark_retry}))
            # Reviewed expected answers enter only after all model calls finish.
            sources.repository_manifest = scoped["repository_manifest"]
            result = aggregate(args.role, outputs, totals, scoped, sources)
            location_report = scope_location_report(result, ranges, sources)
            range_errors = location_report["errors"]
            if review:
                scoped["material_obligations"] = review["obligations"]
                scoped["material_review"] = {"schema": review["schema"]}
                scoped["material_equivalences"] = review["equivalences"]
            validation = validate_agent_output(args.role, result, scoped, sources)
            material = material_obligation_report(args.role, result, scoped)
            graph = dependency_graph(discovery, {args.role: {**result, "metrics": {
                **result["metrics"], "validation": validation}}})
            scoped_edges = [edge for edge in graph["edges"] if edge["source"] in args.member]
            result["metrics"]["validation"] = validation
            report = {"schema": "bounded-hybrid-trial-result/v1", "scope": plan["scope"],
                      "role": args.role, "source_sha256": plan["source_sha256"],
                      "structural_errors": [*validation.get("errors", []), *range_errors],
                      "direct_structured_findings": [row for row in material["observed"] if row["direct_support"]],
                      "structured_observations": material["observed"],
                      "role_responsibilities": validation.get("obligations", []),
                      "reviewed_obligations": {"status": material["status"],
                                               "outstanding": material["outstanding"], "totals": material["totals"]},
                      "dependencies": result["dependencies"],
                      "supporting_dependencies": location_report["supporting_dependencies"],
                      "dependency_integrity": {"edges": len(scoped_edges),
                          "resolved": sum(bool(row.get("target_is_export_member")) for row in scoped_edges),
                          "unresolved": sum(not row.get("target_is_export_member") for row in scoped_edges),
                          "conflicts": sum(bool(row.get("conflict")) for row in scoped_edges),
                          "unsupported": sum(row.get("origin_verification") == "unsupported"
                                             for row in result["dependencies"]),
                          "out_of_range": len(range_errors)},
                      "token_usage": {key: totals.get(key, 0) for key in ("requests", "input_tokens", "output_tokens")},
                      "scoped_completeness": {"processing": result["metrics"]["source_processing"],
                                               "validation_status": "FAILED" if range_errors else validation.get("status")},
                      "provenance": wire.report()}
            (output / "analysis.json").write_bytes(encode(result))
            (output / "result.json").write_bytes(encode(report))
            return report
        except Exception as exc:
            (output / "failure.json").write_bytes(encode({
                "schema": "bounded-hybrid-trial-failure/v1", "status": "FAILED",
                "scope": plan["scope"], "role": args.role, "source_sha256": plan["source_sha256"],
                "error_type": type(exc).__name__,
                "cause_type": type(exc.__cause__).__name__ if exc.__cause__ else None,
                "provider_problem": wire.response_problem(),
                "quality_gate": "BLOCKED", "provenance": wire.report()}))
            raise
        finally:
            (output / "provenance.json").write_bytes(encode(wire.report()))
    finally:
        sources.files.close()


def parser():
    command = argparse.ArgumentParser(description=__doc__)
    command.add_argument("--source", type=Path, required=True)
    command.add_argument("--role", choices=("A1", "A2"), required=True)
    command.add_argument("--member", action="append", required=True)
    command.add_argument("--range", action="append", required=True)
    command.add_argument("--fixture", action="append", default=[],
                         help="Check current classification deterministically without adding an inference context")
    command.add_argument("--reviewed-material", type=Path)
    command.add_argument("--output", type=Path, required=True)
    command.add_argument("--max-contexts", type=int, default=3)
    command.add_argument("--max-model-requests", type=int, required=True)
    command.add_argument("--max-total-tokens", type=int, required=True)
    command.add_argument("--max-output-tokens", type=int, required=True)
    command.add_argument("--max-request-bytes", type=int, required=True)
    command.add_argument("--live", action="store_true", help="Explicitly authorize bounded Azure inference")
    return command


def main(argv=None):
    args = parser().parse_args(argv)
    try:
        result = run(args)
    except (TrialError, ValueError, OSError) as exc:
        parser().exit(2, f"hybrid trial: {exc}\n")
    print(json.dumps({"mode": result.get("mode", "live"), "output": str(args.output),
                      "scope": result["scope"]}, indent=2))


if __name__ == "__main__":
    main()
