import asyncio
import json
import os
import re
import time
from collections import Counter, defaultdict, deque
from contextlib import AsyncExitStack
from functools import lru_cache
from itertools import chain
from math import ceil
from typing import Literal

from .progress import report

from pydantic import BaseModel, ConfigDict, Field

from .catalog import feature_key
from .completeness import coverage_ledger
from .config import AGENT_RUNTIME, ROOT
from .direct import (
    ROLES, RUNTIME as DIRECT_RUNTIME, DirectAgent, DirectModelError, ModelInvocationTimeout,
    StructuredOutputError, direct_settings,
)
from .discovery import DDS, PROGRAMS, analysis_groups
from .manual import redact_record
from .store import digest, encode
from .telemetry import record

BLUEPRINT = ROOT / "blueprints"
SECTIONS = json.loads((BLUEPRINT / "ibmi/finding-kinds.json").read_text(encoding="utf-8"))
TITLES = {section["id"]: section["title"] for section in SECTIONS}


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Claim(Contract):
    section: str
    text: str
    evidence: list[str]


class AnalysisOutput(Contract):
    claims: list[Claim]
    gaps: list[str]


Certainty = Literal["observed", "inferred", "unresolved"]


class DecisionBranch(Contract):
    condition: str
    action: str
    outcome: str | None = None


class EvidenceLocation(Contract):
    evidence_id: str
    start: int = Field(ge=1)
    end: int = Field(ge=1)
    role: Literal["direct", "context", "declaration", "caller", "runtime"]


class CalculationInput(Contract):
    name: str
    variable: str
    meaning: str
    origin: str
    numeric_type: str | None = None


class CalculationValue(Contract):
    variable: str
    value: str


class CalculationExample(Contract):
    expression: str
    values: list[CalculationValue]
    result: str


class CalculationGuard(Contract):
    line: int
    condition: str
    result: str | None
    disposition: Literal["branch", "assign", "return"]


class CalculationPredicate(Contract):
    line: int
    predicate: str


class CalculationControl(Contract):
    guards: list[CalculationGuard]
    predicates: list[CalculationPredicate]


class CalculationReviewDetail(Contract):
    kind: Literal["technical processing"]
    purpose: str
    formula: str
    preconditions: list[str]
    steps: list[str]
    branches: list[DecisionBranch]
    outputs: list[str]
    calculation: CalculationControl


class CalculationDetail(Contract):
    expressions: list[str]
    inputs: list[CalculationInput]
    example: CalculationExample | None = None
    control: CalculationControl | None = None


class ManualDetail(Contract):
    kind: Literal["business policy", "technical processing", "control logic", "interface", "data lineage"]
    subfunction: str | None = None
    purpose: str | None = None
    trigger: str | None = None
    preconditions: list[str] = Field(default_factory=list)
    inputs: list[str] = Field(default_factory=list)
    steps: list[str] = Field(default_factory=list)
    branches: list[DecisionBranch] = Field(default_factory=list)
    outputs: list[str] = Field(default_factory=list)
    exceptions: list[str] = Field(default_factory=list)
    affected_data: list[str] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)
    domain: str | None = None
    capability_type: Literal["business", "technical", "operational"] | None = None
    equivalent_feature_labels: list[str] = Field(default_factory=list)
    related_unit_headings: list[str] = Field(default_factory=list)
    evidence_locations: list[EvidenceLocation] = Field(default_factory=list)
    diagnostics: list[str] = Field(default_factory=list)
    recovery: list[str] = Field(default_factory=list)
    maintenance_impact: list[str] = Field(default_factory=list)
    transitions: list[DecisionBranch] = Field(default_factory=list)
    lineage: list[str] = Field(default_factory=list)
    site_topic: str | None = None
    formula: str | None = None
    precision_rounding: str | None = None
    transaction_boundary: str | None = None
    replaces_claim: str | None = None
    calculation: CalculationDetail | None = None


class SourceClaim(Claim):
    certainty: Certainty
    feature: str | None = None
    heading: str | None = None
    detail: ManualDetail | None = None


class SourceAuthorOutput(Contract):
    claims: list[SourceClaim]
    gaps: list[str]


class Dependency(Contract):
    target: str
    category: Literal["program call", "copybook", "file declaration", "record I/O", "logical file base",
                      "SQL read", "SQL insert", "SQL update", "SQL delete", "SQL constraint",
                      "batch", "interface", "other"]
    target_path: str | None
    certainty: Certainty
    evidence: list[str]


class SourceAnalysisOutput(SourceAuthorOutput):
    dependencies: list[Dependency]


class AgentContext(Contract):
    evidence: list[dict]
    claims: list[dict]
    feedback: str
    sections: list[str]
    scope: str = ""
    gaps: list[str] = Field(default_factory=list)
    static_hints: list[dict] = Field(default_factory=list)
    related_members: list[str] = Field(default_factory=list)
    capabilities: list[str] = Field(default_factory=list)


def output_contract(role, source_first=False):
    if source_first:
        return SourceAuthorOutput if role == "A3" else SourceAnalysisOutput
    return AnalysisOutput


@lru_cache
def blueprint(agent_id):
    if agent_id not in ROLES:
        raise ValueError("Agent is outside the approved registry.")
    folder = BLUEPRINT / "agents" / agent_id
    profile = json.loads((folder / "persona.json").read_text(encoding="utf-8"))
    task = (folder / "task.md").read_text(encoding="utf-8")
    rules = (BLUEPRINT / "rules.md").read_text(encoding="utf-8")
    skills = (BLUEPRINT / "ibmi/skills.md").read_text(encoding="utf-8")
    tools = json.loads((BLUEPRINT / "tools.json").read_text(encoding="utf-8"))
    lifecycle = json.loads((BLUEPRINT / "lifecycle.json").read_text(encoding="utf-8"))
    return profile, f'{profile["name"]}\n{rules}\n{skills}\n{task}', tools, lifecycle


A1_SECTIONS = {"program": "programs", "logic": "rules", "branch rule": "rules",
               "batch": "batch", "configuration": "security"}
A2_SECTIONS = {
    "structure": "structures", "database": "database", "logical file base": "database",
    "interface": "interfaces", "record layout": "structures", "screen": "screens", "program invocation": "dependencies",
    "program call": "dependencies", "copybook": "structures", "file declaration": "dependencies",
    "record I/O": "dependencies", "SQL read": "database", "SQL insert": "database",
    "SQL update": "database", "SQL delete": "database", "SQL definition": "database",
    "SQL constraint": "database", "build member": "dependencies",
}


def claim(section, text, *facts):
    return Claim(section=section, text=text, evidence=[fact["id"] for fact in facts]).model_dump()


def local_analysis(agent_id, discovery, feedback):
    candidates = discovery["facts"]
    claims = []
    index = {i["path"]: i for i in discovery["inventory"]}
    gaps = []
    for evidence in candidates:
        category = evidence["category"]
        item = index[evidence["path"]]
        member = item["member"]
        statement = evidence["statement"]
        target = evidence["target"]
        if agent_id == "A1":
            section = A1_SECTIONS.get(category)
            if section:
                prefix = {"logic": "Decision or transaction statement", "branch rule": "Conditional behavior",
                          "batch": "CL job or file operation",
                          "configuration": "Source configuration or authority marker", "program": "Program identity"}[category]
                claims.append(claim(section, f"{member} · {prefix} · {statement}", evidence))
            if category in {"program call", "configuration"} and item["kind"] == "CL":
                claims.append(claim("batch", f"{member} · CL step at line {evidence['start']} · {statement}", evidence))
            if category == "operations" and statement.startswith("# "):
                claims.append(claim("overview", f"Export heading · {statement[2:]}", evidence))
        else:
            section = A2_SECTIONS.get(category)
            if section:
                if target:
                    description = f"{member} → {target} · {category} · {evidence.get('resolution', 'definition')}"
                    if evidence.get("resolved"):
                        description += f" · {evidence['resolved']}"
                    if category in {"SQL read", "SQL insert", "SQL update", "SQL delete"}:
                        description += f" · {statement}"
                else:
                    description = f"{member} · {statement}"
                claims.append(claim(section, description, evidence))
            if target and category in {"program invocation", "program call", "logical file base", "file declaration"}:
                if evidence.get("resolved"):
                    claims.append(claim("architecture", f"{member} → {target} · export-level {category} candidate", evidence))
            if category == "structure" and item["kind"] == "Copybook":
                claims.append(claim("interfaces", f"{member} is a shared copybook. See layout references in the data structures section.", evidence))
    if feedback:
        words = set(feedback.upper().replace("/", " ").replace(".", " ").split())
        members = {item["member"] for item in index.values() if item["member"] in words}
        focus = {"batch"} if words.intersection({"BATCH", "NIGHTLY", "SCHEDULER"}) else set()
        if words.intersection({"DEPENDENCIES", "CALLS", "LINKS"}):
            focus.add("dependencies")
        if words.intersection({"CCSID", "ENCODING", "COPYBOOK"}):
            focus.update({"structures", "interfaces"})
        lookup = {f["id"]: f["path"] for f in candidates}
        claims.sort(key=lambda c: not (c["section"] in focus or
                    any(index[lookup[key]]["member"] in members for key in c["evidence"])))
        gaps.append("The local runner prioritizes recognized members and topics from SME feedback. Semantic corrections require SME interpretation or direct model execution.")
    if agent_id == "A1":
        gaps.append("Program outcomes and schedules require runtime confirmation on IBM i.")
    else:
        gaps.append("Library lists, overrides, object binding and external interface runtime settings are outside the approved export.")
    return {"claims": claims, "gaps": gaps}


def local_author(discovery, analyses, feedback, *, include_static=True):
    claims = []
    seen = set()
    for output in analyses:
        for entry in output["claims"]:
            key = (entry["section"], entry["text"], tuple(entry["evidence"]))
            if key not in seen:
                seen.add(key)
                claims.append({k: entry[k] for k in ("section", "text", "evidence", "certainty", "feature", "heading", "detail")
                               if k in entry})
    facts = {fact["path"]: fact for fact in discovery["facts"] if fact["category"] == "inventory"}
    for item in discovery["inventory"]:
        path = item["path"]
        if path in facts:
            claims.append(claim("inventory",
                                f'{item["member"]} · {item["kind"]} · {item["source_area"] or "export root"} · {item["encoding"]}',
                                facts[path]))
    for edge in discovery["edges"] if include_static else ():
        if edge["resolution"] == "unresolved":
            claims.append({"section": "risks", "text": f'{edge["target"]} · {edge["category"]} has no member match in the export.',
                           "evidence": [edge["id"]]})
    return {"claims": claims, "gaps": list(dict.fromkeys(gap for out in analyses for gap in out["gaps"]))}


def local_review(discovery, draft, sources=None):
    evidence = {row["id"]: row for row in discovery["facts"]}
    claims = draft["claims"]
    issues = []
    for entry in claims:
        refs = [evidence.get(key) or (sources.resolve(key) if sources is not None else None)
                for key in entry["evidence"]]
        if not refs or any(ref is None for ref in refs):
            issues.append({"claim_id": entry["id"], "severity": "blocking", "reason": "Missing or unknown evidence identifier."})
        elif entry["section"] in {"rules", "batch", "screens"} and not any(
                ref["category"] in {"original source", "logic", "branch rule", "batch", "screen", "configuration",
                                    "program call"} for ref in refs):
            issues.append({"claim_id": entry["id"], "severity": "review", "reason": "Evidence type may not establish this claim."})
    counts = Counter(entry["section"] for entry in claims)
    gaps = [f"No source-backed finding for {TITLES[s]}." for s in TITLES if s not in {"traceability", "quality"} and not counts[s]]
    return {"issues": issues, "gaps": gaps}


def batches(items, limit):
    group = []
    size = 0
    for item in items:
        length = len(json.dumps(item, ensure_ascii=False))
        if group and length + size > limit:
            yield group
            group, size = [], 0
        group.append(item)
        size += length
    if group:
        yield group


def invalid_citations(claims, context, sources):
    """Return claim indexes with locations outside the cited source span."""
    supplied = {ref["id"]: ref for ref in context.evidence}
    invalid = set()
    for index, claim in enumerate(claims):
        for loc in (claim.get("detail") or {}).get("evidence_locations", []):
            key = loc["evidence_id"]
            ref = (sources.resolve(key) if sources is not None else None) or supplied.get(key)
            if (key not in claim["evidence"] or not ref or "start" not in ref
                    or not ref["start"] <= loc["start"] <= loc["end"] <= ref.get("end", ref["start"])):
                invalid.add(index)
                break
    return invalid


async def remote_analysis(agent_id, contexts, cache=None, sources=None, *, lane_rate=None, allow_partial=False):
    from .operation_model import CanonicalSynthesis, SCOPE
    from .workflow_narratives import NARRATIVE_INSTRUCTIONS, NARRATIVE_SCOPE, NarrativeOutput

    settings = direct_settings()
    assets = blueprint(agent_id)
    from .workflow import pipeline_code_signature
    from .repository_manifest import component_signature
    policy = pipeline_code_signature() if cache else None
    signatures = {}
    lifecycle = assets[3]
    default_schema = output_contract(agent_id, sources is not None)
    totals = {"requests": 0, "input_tokens": 0, "output_tokens": 0, "estimated_cost": None,
              "model": settings["primary"], "cache_hits": 0, "execution_events": [],
              "tool_invocations": 0, "tool_call_details": [], "source_tool_reads": []}
    rate = lane_rate if lane_rate is not None else int(os.getenv("FOUNDRY_TPM_PER_LANE", "18000"))
    if rate < 1:
        raise ValueError("Model token pacing must be positive.")
    remaining = 0.0
    outputs = []
    pending = deque()
    work = enumerate(contexts, 1)
    timed_out = set()
    correction_keys = {}
    async with AsyncExitStack() as resources:
        agent = None
        while (item := pending.popleft() if pending else next(work, None)) is not None:
            batch_number, context = item
            batch = {"agent": agent_id, "batch": str(batch_number)}
            canonical = agent_id == "A3" and context.scope == SCOPE
            narratives = agent_id == "A3" and context.scope == NARRATIVE_SCOPE
            schema = CanonicalSynthesis if canonical else NarrativeOutput if narratives else default_schema
            payload = context.model_dump(mode="json")
            if sources is None:
                for name in ("static_hints", "related_members"):
                    payload.pop(name)
            for name in ("claims", "static_hints", "gaps", "feedback"):
                if name in payload:
                    payload[name] = redact_record(payload[name])
            payload_bytes = encode(payload)
            evidence_refs = [{key: ref[key] for key in ("id", "path", "start", "end") if key in ref}
                             for ref in context.evidence]
            activity = {"batch": str(batch_number), "agent": agent_id,
                        "sections": list(context.sections), "scope": context.scope[:500],
                        "input": {"sha256": digest(payload_bytes), "evidence_count": len(evidence_refs),
                                  "evidence_refs": evidence_refs}}
            component_key = response_key = None
            if cache:
                store, folder = cache
                inputs = [agent_id, "direct", "provider-token-limits", settings, schema.model_json_schema(), payload]
                prompt_files = [ROOT / "app" / name for name in ("agent_runner.py", "direct.py")]
                prompt_signature = digest(encode([(path.name, digest(path.read_bytes())) for path in prompt_files]))
                inputs += ["request-prompt-code-v2", prompt_signature, policy]
                if agent_id == "A3":
                    section_prompts = BLUEPRINT / "agents" / "A3" / "section-prompts.json"
                    inputs += ["a3-section-prompts-v1", digest(section_prompts.read_bytes())]
                if sources is not None:
                    if agent_id in {"A1", "A2"} and context.scope in sources.paths:
                        if context.scope not in signatures:
                            signatures[context.scope] = component_signature(sources.repository_manifest, context.scope)
                        if signatures[context.scope]:
                            identity = digest(encode([inputs, assets, signatures[context.scope], sources.policy_signature]))
                            component_key = f"{folder}/validated/{agent_id}/{identity}.json"
                    inputs += ["source-v1", sources.archive_sha256, sources.policy_signature, assets]
                    if agent_id == "A3":
                        inputs.append("business-module-authoring-v1")
                        inputs.append((BLUEPRINT / "golden/business-site-authoring.md").read_text(encoding="utf-8"))
                if narratives:
                    inputs.append(NARRATIVE_INSTRUCTIONS)
                fingerprint = digest(encode(inputs))
                key = f"{folder}/{agent_id}/{fingerprint}.json"
                reusable = (component_key and context.scope in getattr(sources, "change_plan", {}).get("reuse_candidates", [])
                            and store.exists(component_key) and not store.exists(key))
                if reusable or store.exists(key):
                    if reusable:
                        saved = json.loads(store.read(component_key))
                        if digest(encode(saved["value"])) != saved["sha256"]:
                            raise ValueError("Component cache checksum mismatch")
                        cached = schema.model_validate(saved["value"]).model_dump()
                        key = component_key
                        totals["component_cache_hits"] = totals.get("component_cache_hits", 0) + 1
                    else:
                        cached = schema.model_validate_json(store.read(key)).model_dump()
                    if agent_id == "A3" and invalid_citations(cached.get("claims", []), context, sources):
                        totals["execution_events"].append({**activity, "status": "invalid_cached_citations"})
                        # Both stores are immutable. Keep the original for audit and
                        # bind its replacement to the exact rejected response.
                        key = f"{folder}/A3/{digest(encode([fingerprint, cached, 'citation-repair']))}.json"
                        cached = None
                        if store.exists(key):
                            replacement = schema.model_validate_json(store.read(key)).model_dump()
                            if not invalid_citations(replacement.get("claims", []), context, sources):
                                cached = replacement
                else:
                    cached = None
                if cached is not None:
                    if batch_number in correction_keys:
                        store.put(correction_keys.pop(batch_number), encode(cached))
                    output_refs = sorted({evidence_id for claim in cached.get("claims", [])
                                          for evidence_id in claim.get("evidence", [])})
                    totals["execution_events"].append({**activity, "status": "response_cache_hit",
                        "response_cache_ref": key, "output_claim_count": len(cached.get("claims", [])),
                        "output_evidence_ids": output_refs, "tool_invocations": []})
                    outputs.append(cached)
                    totals["cache_hits"] += 1
                    report("batch_cache_hit", **batch)
                    continue
                response_key = key
            if agent is None:
                agent = await resources.enter_async_context(DirectAgent(agent_id, settings))
            estimate = ceil(len(payload_bytes) / 3)
            delay = max(0, remaining - time.monotonic())
            if delay >= 1:
                report("rate_limit_wait", **batch, delay_s=round(delay, 2))
            await asyncio.sleep(delay)
            request_started = time.monotonic()
            remaining = request_started + 60 * estimate / rate
            record("agent.model_runs", 1, {"agent": agent_id}, kind="counter")
            try:
                report("request_started", **batch)
                result = await agent.invoke(payload, sources=sources)
            except DirectModelError as exc:
                report("request_failed", **batch, error_type=type(exc).__name__,
                       cause_type=type(exc.__cause__).__name__ if exc.__cause__ else None)
                totals["failed_invocations"] = totals.get("failed_invocations", 0) + 1
                if (isinstance(exc, (StructuredOutputError, ModelInvocationTimeout)) and sources is not None
                        and agent_id in {"A1", "A2"} and len(context.evidence) > 1):
                    primary = [ref for ref in context.evidence if ref["path"] == context.scope]
                    additional = [ref for ref in context.evidence if ref["path"] != context.scope]
                    if len(primary) < 2:
                        totals["execution_events"].append({**activity, "status": "failed",
                                                            "error_type": type(exc).__name__})
                        raise DirectModelError(f"Batch {batch_number}: {exc}") from exc
                    midpoint = len(primary) // 2
                    for suffix, spans in (("b", primary[midpoint:]), ("a", primary[:midpoint])):
                        hints = [hint for hint in context.static_hints if "start" not in hint
                                 or spans[0]["start"] <= hint["start"] <= spans[-1]["end"]]
                        child = context.model_copy(update={"evidence": [*spans, *additional], "static_hints": hints})
                        pending.appendleft((f"{batch_number}{suffix}", child))
                    totals["split_batches"] = totals.get("split_batches", 0) + 1
                    totals["execution_events"].append({**activity, "status": "split_for_retry",
                                                        "error_type": type(exc).__name__})
                    report("batch_split", **batch)
                    record("agent.split_batches", 1, {"agent": agent_id}, kind="counter")
                    continue
                if isinstance(exc, (StructuredOutputError, ModelInvocationTimeout)) and agent_id == "A3" and len(context.claims) > 1:
                    midpoint = len(context.claims) // 2
                    for suffix, claims in (("b", context.claims[midpoint:]), ("a", context.claims[:midpoint])):
                        ids = {key for entry in claims for key in entry["evidence"]}
                        child = context.model_copy(update={"claims": claims, "evidence": [
                            ref for ref in context.evidence if ref["id"] in ids]})
                        pending.appendleft((f"{batch_number}{suffix}", child))
                    totals["split_batches"] = totals.get("split_batches", 0) + 1
                    totals["execution_events"].append({**activity, "status": "split_for_retry",
                                                        "error_type": type(exc).__name__})
                    report("batch_split", **batch)
                    record("agent.split_batches", 1, {"agent": agent_id}, kind="counter")
                    continue
                if isinstance(exc, ModelInvocationTimeout) and agent_id == "A3" and batch_number not in timed_out:
                    timed_out.add(batch_number)
                    pending.appendleft((batch_number, context))
                    totals["execution_events"].append({**activity, "status": "timeout_retry"})
                    continue
                if allow_partial and isinstance(exc, (StructuredOutputError, ModelInvocationTimeout)):
                    totals["unresolved_batches"] = totals.get("unresolved_batches", 0) + 1
                    totals["execution_events"].append({**activity, "status": "unresolved",
                                                        "error_type": type(exc).__name__})
                    outputs.append({"claims": [], "gaps": [
                        f"{agent_id} could not finish a scoped refinement for {context.scope} ({type(exc).__name__})."],
                        **({"dependencies": []} if agent_id in {"A1", "A2"} else {})})
                    continue
                totals["execution_events"].append({**activity, "status": "failed",
                                                    "error_type": type(exc).__name__})
                raise DirectModelError(f"Batch {batch_number}: {exc}") from exc
            remaining = request_started + 60 * (result.input_tokens + result.output_tokens) / rate
            report("request_completed", **batch, input_tokens=result.input_tokens,
                   output_tokens=result.output_tokens, duration_s=round(time.monotonic() - request_started, 2))
            totals["requests"] += 1
            totals["completed_invocation_attempts"] = totals.get("completed_invocation_attempts", 0) + result.structured_attempts
            totals["model"] = result.model
            totals["input_tokens"] += result.input_tokens
            totals["output_tokens"] += result.output_tokens
            totals["tool_invocations"] += len(result.tool_calls)
            totals["tool_call_details"].extend(result.tool_calls)
            totals["source_tool_reads"].extend(call for call in result.tool_calls if call["tool"] == "read_source")
            value = schema.model_validate(result.data).model_dump()
            if canonical or narratives:
                value = redact_record(value)
                if cache:
                    store.put(key, encode(value))
                totals["execution_events"].append({**activity, "status": "completed",
                    "response_cache_ref": response_key, "output_sha256": digest(encode(value)),
                    "output_claim_count": len(value.get("claims", [])),
                    "tool_invocations": result.tool_calls})
                outputs.append(value)
                continue
            for name in ("claims", "gaps", "issues", "verdicts"):
                if name in value:
                    value[name] = redact_record(value[name])
            current = {item["id"] for item in context.evidence} | set(result.source_reads)
            accepted = [entry for entry in value["claims"] if entry["section"] in context.sections
                        and entry["evidence"] and set(entry["evidence"]) <= current]
            invalid = invalid_citations(accepted, context, sources) if agent_id == "A3" else set()
            discarded_all = bool(value["claims"] and not accepted and agent_id == "A3" and context.evidence)
            if (invalid or discarded_all) and not str(batch_number).endswith("r"):
                correction = "Return only assigned section IDs and cite exactly the supplied evidence identifiers."
                if invalid:
                    correction += (" Regenerate this batch. Each evidence_location must reference an ID in its"
                                   " claim's evidence and use absolute source lines within that exact span."
                                   " Report a gap if the source cannot support the claim.")
                if cache:
                    correction_keys[f"{batch_number}r"] = key
                pending.appendleft((f"{batch_number}r", context.model_copy(update={
                    "feedback": f"{context.feedback}\n{correction}".strip()})))
                totals["scope_retries"] = totals.get("scope_retries", 0) + 1
                totals["execution_events"].append({**activity, "status": "citation_retry" if invalid else "scope_retry",
                    "output_claim_count": len(value.get("claims", [])), "tool_invocations": result.tool_calls})
                continue
            if invalid:
                accepted = [claim for index, claim in enumerate(accepted) if index not in invalid]
                value["gaps"].append(f"A3 citation review required for batch {batch_number}: "
                                     f"{len(invalid)} claims excluded after correction for invalid source locations.")
                totals["execution_events"].append({**activity, "status": "invalid_citations_excluded",
                                                    "excluded_claim_count": len(invalid)})
            if sources is not None and agent_id in {"A1", "A2"}:
                primary = {item["id"] for item in context.evidence if item["path"] == context.scope}
                accepted = [entry for entry in accepted if primary.intersection(entry["evidence"])]
                valid_dependencies = [edge for edge in value["dependencies"]
                                      if primary.intersection(edge["evidence"])
                                      and set(edge["evidence"]) <= current and edge["target"].strip()]
                for edge in valid_dependencies:
                    edge["evidence"].sort(key=lambda key: key not in primary)
                if len(valid_dependencies) != len(value["dependencies"]):
                    value["gaps"].append("Excluded dependencies without an in-scope original source citation.")
                value["dependencies"] = valid_dependencies
            if len(accepted) + len(invalid) != len(value["claims"]):
                value["gaps"].append("Excluded model output outside this invocation's assigned sections or evidence.")
            value["claims"] = accepted
            if cache and not discarded_all and not invalid:
                store.put(key, encode(value))
                if batch_number in correction_keys:
                    store.put(correction_keys.pop(batch_number), encode(value))
                if component_key and not result.tool_calls and not value.get("dependencies") and not value["gaps"]:
                    totals.setdefault("component_candidates", []).append((component_key, key))
            output_evidence = sorted({evidence_id for row in [*value["claims"], *value.get("dependencies", [])]
                                      for evidence_id in row.get("evidence", [])})
            totals["execution_events"].append({**activity, "status": "completed",
                "response_cache_ref": response_key, "output_sha256": digest(encode(value)),
                "output_claim_count": len(value["claims"]), "output_evidence_ids": output_evidence,
                "tool_invocations": result.tool_calls})
            outputs.append(value)
    apply_cost(agent_id, totals)
    return outputs, totals, lifecycle["schema_version"]


def apply_cost(agent_id, totals):
    prefix = "FOUNDRY"
    input_rate = os.getenv(f"{prefix}_INPUT_USD_PER_M")
    output_rate = os.getenv(f"{prefix}_OUTPUT_USD_PER_M")
    if input_rate and output_rate:
        totals["estimated_cost"] = round((totals["input_tokens"] * float(input_rate) +
                                           totals["output_tokens"] * float(output_rate)) / 1e6, 6)


def dependency_claim(edge):
    target = f'{edge["target"]} · {edge["resolution"]}'
    if edge["resolved"]:
        target += f' · {edge["resolved"]}'
    return {"section": "dependencies", "text": f'{edge["category"]} · {target}',
            "evidence": edge["evidence"], "certainty": edge["certainty"]}


def consolidated_context(discovery, prior, feedback, sections, facts, source_first=False, batched=False):
    authored = local_author(discovery, prior, feedback, include_static=not source_first)
    if source_first:
        authored["claims"].extend(dependency_claim(edge) for output in prior for edge in output.get("dependencies", []))
        note_sections = {"overview": r"purpose|boundary|scope|support|application|limitation",
                         "batch": r"night|batch|restart|recover|reconcil|initializ|schedul",
                         "security": r"authoriz|permission|configuration|profile|authority",
                         "interfaces": r"inbound|outbound|encoding|ccsid|interface"}
        for section, pattern in note_sections.items():
            notes = [fact for fact in facts.values() if fact["category"] == "operations"
                     and re.search(pattern, fact["statement"], re.I)]
            authored["claims"].extend({"section": section, "text": redact_record(fact["statement"]),
                                       "evidence": [fact["id"]]} for fact in notes[:12])
        for entry in authored["claims"]:
            entry.setdefault("certainty", "observed")
    by_section = defaultdict(list)
    for entry in authored["claims"]:
        by_section[entry["section"]].append(entry)
    limit = 65000
    claims, references = [], {}
    per_section = max(1, limit // max(1, len(by_section)))
    for section in sections:
        size = 0
        for entry in by_section[section]:
            new = {key: facts[key] for key in entry["evidence"] if key in facts and key not in references}
            cost = len(encode(entry)) + sum(len(encode(row)) for row in new.values())
            if not (source_first or batched) and size + cost > per_section:
                break
            claims.append(entry)
            references.update(new)
            size += cost
    gaps = list(dict.fromkeys([*authored["gaps"], *discovery["gaps"]]))
    return AgentContext(evidence=list(references.values()), claims=claims, feedback=feedback,
                        sections=sections, scope="Consolidated application data points",
                        gaps=[gap[:300] for gap in gaps[:30]])


def source_support(discovery, sources, path, incoming=None, outgoing=None, *, limit=4500):
    """Retrieve definitions and call sites at the originating or target line."""
    if incoming is None or outgoing is None:
        incoming, outgoing = source_relationships(discovery)
    selected, hints, size = {}, [], 0
    for edge, related, line in [
        *((edge, edge["resolved"], 1) for edge in outgoing[path]),
        *((edge, edge["path"], edge["start"]) for edge in incoming[path]),
    ]:
        if related == path or related not in sources.paths:
            continue
        ref = sources.read(related, line)
        if "id" not in ref:
            continue
        cost = len(encode(ref))
        if ref["id"] not in selected and size + cost > limit:
            continue
        if ref["id"] not in selected:
            selected[ref["id"]] = ref
            size += cost
        hints.append({"path": edge["path"], "start": edge["start"], "category": edge["category"],
                      "export_candidate": edge["resolved"], "support_id": ref["id"]})
        if len(hints) >= 16:
            break
    return list(selected.values()), hints


def source_relationships(discovery):
    incoming, outgoing = defaultdict(list), defaultdict(list)
    rank = {"copybook": 0, "program invocation": 1, "program call": 1, "file declaration": 2}
    for edge in sorted(discovery["edges"], key=lambda row: rank.get(row["category"], 3)):
        if edge.get("resolved"):
            incoming[edge["resolved"]].append(edge)
            outgoing[edge["path"]].append(edge)
    return incoming, outgoing


def program_contexts(snapshot, discovery, sources, sections, *, budget, paths=None):
    program_sections = [section for section in ("programs", "rules") if section in sections]
    incoming, outgoing = source_relationships(discovery)
    by_path = defaultdict(list)
    structural = defaultdict(set)
    for fact in discovery["facts"]:
        if fact["category"] in {"branch rule", "logic"}:
            structural[fact["path"]].add(fact["start"])
    for claim in snapshot.claims:
        if claim["section"] not in {"programs", "rules", "interfaces", "security", "batch", "database"}:
            continue
        path = next((row["path"] for key in claim["evidence"] if (row := sources.resolve(key))), None)
        if path:
            by_path[path].append(claim)
    for path in sorted(sources.index() if paths is None else paths):
        if sources.paths[path]["kind"] not in PROGRAMS:
            continue
        support, hints = source_support(discovery, sources, path, incoming, outgoing)
        for group in batches(sources.spans(path), budget):
            allowed = {row["id"] for row in group}
            findings = [{key: row[key] for key in ("section", "heading", "text", "evidence") if key in row}
                        for row in by_path[path] if allowed.intersection(row["evidence"])][:12]
            branch_lines = sorted(line for line in structural[path] if group[0]["start"] <= line <= group[-1]["end"])
            yield AgentContext(evidence=[*group, *support], claims=findings, feedback=snapshot.feedback,
                               sections=program_sections, static_hints=[*hints, {"path": path, "candidate_lines": branch_lines}],
                               scope=f"Member authoring: {path}, lines {group[0]['start']}–{group[-1]['end']}.")


def application_context(section, claims, sources, feedback, *, budget, include_boundary=True, focus=(), per_member=2):
    """Use diverse executable evidence, then relevant boundary and operations evidence."""
    evidence = {}
    findings = []
    paths = Counter()
    cost = 0
    eligible = {"programs", "rules", "interfaces", "batch", "screens", "security"}
    if not include_boundary:
        eligible.add("overview")
    ordered = sorted((row for row in claims if row["section"] in eligible),
                     key=lambda row: (row["section"] not in focus, row["section"] != "programs", not row.get("feature")))
    if include_boundary:
        for path in sources.index():
            if sources.paths[path]["kind"] not in {"Operational notes", "Operational script", "Text"}:
                continue
            for ref in sources.spans(path)[:2]:
                size = len(encode(ref))
                if cost + size <= budget // 5:
                    evidence[ref["id"]] = ref
                    cost += size
    for claim in ordered:
        detail = claim.get("detail") or {}
        if detail.get("capability_type") == "technical" or detail.get("kind") == "data lineage":
            continue
        refs = [ref for key in claim["evidence"] if (ref := sources.resolve(key))]
        main = next((ref for ref in refs if sources.paths[ref["path"]]["kind"] in PROGRAMS), None)
        if not main or paths[main["path"]] >= per_member:
            continue
        chosen = {row["evidence_id"] for row in detail.get("evidence_locations", []) if row["role"] == "direct"}
        refs = [ref for ref in refs if ref["id"] in chosen][:3] or [main]
        row = {key: claim.get(key) for key in ("heading", "feature", "text")}
        row["candidate_section"] = claim["section"]
        row["evidence"] = [ref["id"] for ref in refs]
        row["text"] = row["text"][:450]
        increment = len(encode(row)) + sum(len(encode(ref)) for ref in refs if ref["id"] not in evidence)
        if cost + increment > budget * 4 // 5:
            continue
        findings.append(row)
        evidence.update((ref["id"], ref) for ref in refs)
        paths[main["path"]] += 1
        cost += increment
    for path in sources.index() if include_boundary else ():
        kind = sources.paths[path]["kind"]
        if kind not in {"Operational notes", "CL"} and (kind not in PROGRAMS or paths[path]):
            continue
        span = sources.spans(path)[0]
        increment = len(encode(span))
        if span["id"] not in evidence and cost + increment <= budget:
            evidence[span["id"]] = span
            cost += increment
    labels = list(dict.fromkeys(row["feature"] for row in findings if row.get("feature")))
    inventory = [{"path": path, "kind": sources.paths[path]["kind"]} for path in sources.index()]
    catalogue, inventory_bytes = [], 0
    if include_boundary:
        for item in inventory:
            size = len(encode(item))
            if inventory_bytes + size > budget // 8:
                break
            catalogue.append(item)
            inventory_bytes += size
    return AgentContext(evidence=list(evidence.values()), claims=findings, feedback=feedback, sections=[section],
                        capabilities=labels, static_hints=catalogue,
                        scope=f"Application synthesis: {section}. Reconcile candidate findings against source. "
                        "The evidence excerpts and member catalogue may be partial. Do not infer export-wide absence.")


def documentation_batches(snapshot, sections, budget=13000, *, support_application=False):
    by_section = defaultdict(list)
    for claim in snapshot.claims:
        by_section[claim["section"]].append(claim)
    evidence = {row["id"]: row for row in snapshot.evidence}
    capabilities = list(dict.fromkeys(claim["feature"] for section in ("programs", "rules")
                                      for claim in by_section[section] if claim.get("feature")))[:35]
    overview_sections = ("programs", "inventory", "rules", "database", "batch", "interfaces", "screens", "risks")
    architecture_sections = ("programs", "structures", "database", "dependencies", "batch", "interfaces", "screens")
    supporting = {
        "overview": [claim for section in overview_sections for claim in by_section[section][:4]],
        "architecture": [claim for section in architecture_sections for claim in by_section[section][:4]],
    }
    for section in sections:
        claims = [*by_section[section], *(supporting.get(section, []) if support_application else ())]
        rows = [{"claim": claim, "evidence": [evidence[key] for key in claim["evidence"] if key in evidence]}
                for claim in claims]
        if section in {"programs", "rules"}:
            rows.sort(key=lambda row: (row["claim"].get("feature") or "").casefold())
        for group in (list(batches(rows, budget)) or [[]]):
            references = {entry["id"]: entry for row in group for entry in row["evidence"]}
            yield AgentContext(evidence=list(references.values()), claims=[row["claim"] for row in group],
                               feedback=snapshot.feedback, sections=[section], gaps=snapshot.gaps[:5],
                               capabilities=capabilities if section in {"overview", "architecture", "programs", "rules"} else [],
                               scope=f"Application-level documentation for {TITLES[section]}. Group related findings by purpose.")


def source_contexts(discovery, sources, feedback, sections, agent_id):
    linked = {row["primary"]: row["related"] for row in discovery.get("analysis_groups", [])}
    hints = defaultdict(list)
    for fact in discovery["facts"]:
        if fact["category"] != "inventory":
            hints[fact["path"]].append(fact)
    incoming, outgoing = source_relationships(discovery)
    for path in sources.index():
        from .repository_manifest import assigned
        if not assigned(sources, path, agent_id):
            continue
        supplemental, provenance = source_support(discovery, sources, path, incoming, outgoing, limit=1800)
        from .config import BATCH_BYTES
        for group in batches(sources.spans(path), BATCH_BYTES):
            optional = [hint for hint in hints[path] if group[0]["start"] <= hint["start"] <= group[-1]["end"]][:6]
            yield AgentContext(evidence=[*group, *supplemental], claims=[], feedback=feedback, sections=sections, scope=path,
                               static_hints=[*optional, *provenance[:6]], related_members=linked.get(path, [])[:8])


def contexts_for(agent_id, discovery, prior, feedback, sections, runtime=None, sources=None):
    facts = {fact["id"]: fact for fact in discovery["facts"]}
    if agent_id in {"A1", "A2"}:
        if sources is not None:
            yield from source_contexts(discovery, sources, feedback, sections, agent_id)
            return
        categories = (set(A1_SECTIONS) | {"operations", "program call"} if agent_id == "A1"
                      else set(A2_SECTIONS))
        by_path = defaultdict(list)
        for fact in facts.values():
            by_path[fact["path"]].append(fact)
        units = discovery.get("analysis_groups") or analysis_groups(discovery["inventory"], discovery["edges"])
        for unit in units:
            primary = [fact for fact in by_path[unit["primary"]] if fact["category"] in categories]
            related = []
            for path in unit["related"][:8]:
                context = [fact for fact in by_path[path]
                           if fact["category"] in categories or fact["category"] == "inventory"]
                related.extend(context[:2])
            for group in batches(primary, 7000):
                yield AgentContext(evidence=[*group, *related], claims=[], feedback=feedback,
                                   sections=sections, scope=unit["primary"])
        return
    if agent_id == "A3":
        if sources is not None:
            for output in prior:
                for item in [*output["claims"], *output.get("dependencies", [])]:
                    for key in item["evidence"]:
                        if key not in facts and (record := sources.resolve(key)):
                            facts[key] = record
        snapshot = consolidated_context(discovery, prior, feedback, sections, facts, sources is not None,
                                        batched=runtime == "direct")
        if runtime == "direct" and sources is not None:
            budget = semantic_context_budget()
            if {"programs", "rules"}.intersection(sections):
                yield from program_contexts(snapshot, discovery, sources, sections, budget=budget)
            for section in ("overview", "architecture"):
                if section in sections:
                    yield application_context(section, snapshot.claims, sources, feedback, budget=budget)
            remaining = [s for s in sections if s not in {"programs", "rules", "overview", "architecture"}]
            if len(sections) > 1:
                remaining = [s for s in remaining if s not in {"inventory", "dependencies"}]
            yield from documentation_batches(snapshot, remaining, min(budget, 13000))
        elif runtime == "direct":
            yield from documentation_batches(snapshot, sections, 8000, support_application=True)
        else:
            yield snapshot
        return
def collect_dependencies(outputs, sources, discovery=None):
    # Citations may name both ends in either order. Only a unique cited
    # statement can override the submitted origin before A3 indexes it.
    static = defaultdict(list)
    for row in (discovery or {}).get("edges", []):
        if row.get("resolved"):
            static[row["category"], row["resolved"]].append(row)
    edges = {}
    for output in outputs:
        for candidate in output["dependencies"]:
            target = " ".join(candidate["target"].split())[:200]
            if not candidate["evidence"]:
                continue
            key = candidate["evidence"][0]
            span = sources.resolve(key)
            if not span or not target:
                continue
            resolved = candidate["target_path"]
            resolved = resolved if resolved in sources.paths and candidate["certainty"] == "observed" else ""
            matches = {}
            for citation in candidate["evidence"]:
                location = sources.resolve(citation)
                if not location:
                    continue
                for row in static[candidate["category"], resolved]:
                    if (row["path"] == location["path"] and
                            location["start"] <= row["start"] <= location["end"]):
                        matches.setdefault(row["path"], (citation, location, row))
            if len(matches) == 1:
                key, span, statement = next(iter(matches.values()))
                target = statement["target"]
            edge = {"id": key, "path": span["path"], "start": span["start"], "target": target,
                    "resolved": resolved, "resolution": "export candidate" if resolved else "unresolved",
                    "category": candidate["category"], "certainty": candidate["certainty"] if resolved else "unresolved",
                    "evidence": list(dict.fromkeys([key, *candidate["evidence"]]))}
            edges[(key, edge["category"], target, resolved)] = edge
    return list(edges.values())


def semantic_context_budget():
    budget = int(os.getenv("IBMI_SEMANTIC_CONTEXT_BYTES", "14000"))
    if not 6400 <= budget <= 48000:
        raise ValueError("IBMI_SEMANTIC_CONTEXT_BYTES must be between 6400 and 48000.")
    return budget


def add_metrics(totals, extra):
    for key, value in extra.items():
        if key == "concurrency":
            totals[key] = max(totals.get(key, 1), value)
        elif key in {"execution_events", "tool_call_details", "source_tool_reads", "component_candidates"} and isinstance(value, list):
            totals.setdefault(key, []).extend(value)
        elif isinstance(value, (int, float)) and not isinstance(value, bool):
            totals[key] = (totals.get(key) or 0) + value


async def author_batches(groups, cache, sources, *, allow_partial=False):
    workers = int(os.getenv("IBMI_AUTHOR_CONCURRENCY", "2"))
    if workers not in {1, 2}:
        raise ValueError("IBMI_AUTHOR_CONCURRENCY must be 1 or 2.")
    if workers == 1:
        return await remote_analysis("A3", groups, cache, sources, allow_partial=allow_partial)
    contexts = iter(groups)
    rate = int(os.getenv("FOUNDRY_TPM_PER_LANE", "18000")) // workers
    async with asyncio.TaskGroup() as group:
        tasks = [group.create_task(remote_analysis("A3", contexts, cache, sources, lane_rate=rate, allow_partial=allow_partial))
                 for _ in range(workers)]
    first, second = (task.result() for task in tasks)
    combined = dict(first[1])
    add_metrics(combined, second[1])
    combined["concurrency"] = workers
    return [*first[0], *second[0]], combined, first[2]


def program_synthesis(sources, claims, feedback, budget):
    by_path = defaultdict(list)
    for claim in claims:
        if claim["section"] not in {"programs", "rules"}:
            continue
        for ref in (sources.resolve(key) for key in claim["evidence"]):
            if ref and sources.paths[ref["path"]]["kind"] in PROGRAMS:
                by_path[ref["path"]].append((ref["start"], claim))
                break
    for path, findings in sorted(by_path.items()):
        chunks = list(batches(sources.spans(path), budget))
        if len(chunks) < 2:
            continue
        rows = []
        for group in chunks:
            ids = {ref["id"] for ref in group}
            selected = [row for _, row in sorted(findings, key=lambda item: item[0]) if ids.intersection(row["evidence"])]
            for claim in selected[:4]:
                refs = [ref for ref in group if ref["id"] in claim["evidence"]]
                rows.append({"claim": {"heading": claim.get("heading"), "text": claim["text"][:450],
                                       "evidence": [ref["id"] for ref in refs]}, "refs": refs})
        for group in batches(rows, max(budget, 24000)):
            references = {ref["id"]: ref for row in group for ref in row["refs"]}
            yield AgentContext(evidence=list(references.values()), claims=[row["claim"] for row in group],
                               feedback=feedback, sections=["programs"],
                               scope=f"Cross-chunk program synthesis: {path}. Reconcile ordered blocks, branches, "
                                     "common state, transactions and return paths. State which claims or ranges remain uncovered.")


def business_module_contexts(sources, claims, feedback, sections, budget):
    taxonomy = [row for row in claims if row["section"] == "overview"
                and (row.get("detail") or {}).get("site_topic") == "module_taxonomy"
                and (row.get("detail") or {}).get("capability_type") == "business"
                and row.get("feature")]
    owners = defaultdict(set)
    for row in taxonomy:
        key = feature_key(row["feature"])
        for label in [row["feature"], *((row.get("detail") or {}).get("equivalent_feature_labels") or [])]:
            owners[feature_key(label)].add(key)
    groups = defaultdict(list)
    for claim in claims:
        detail = claim.get("detail") or {}
        if claim["section"] in {"programs", "rules", "overview"} and detail.get("capability_type") == "business":
            if key := feature_key(claim.get("feature")):
                matches = owners[key]
                if not taxonomy or len(matches) == 1:
                    groups[next(iter(matches)) if matches else key].append(claim)
    names = {feature_key(row["feature"]): row["feature"] for row in taxonomy}
    for key, group in groups.items():
        label = names.get(key, group[0]["feature"])
        used = {key for row in group for key in row["evidence"]}
        related = [row for row in claims if row not in group and used.intersection(row["evidence"])
                   and row["section"] in {"programs", "rules", "interfaces", "batch", "screens", "security"}]
        context = application_context("programs", [*group, *related], sources, feedback, budget=budget, include_boundary=False)
        if context.claims:
            yield context.model_copy(update={"sections": [s for s in sections if s not in {"inventory", "overview"}],
                "capabilities": [label], "scope": f"Business module synthesis for {label}. Use this supported module label "
                "in feature for every finding. Write the final functional and technical topics in the business-site contract."})


def contract_completion_contexts(discovery, sources, module_contexts, claims):
    """Find useful module contract gaps from their retained scope and source facts."""
    contract = json.loads((BLUEPRINT / "golden/business-site.json").read_text(encoding="utf-8"))
    signals = {
        "program invocation": ("invocations", "architecture_explanation"),
        "program call": ("invocations", "architecture_explanation"),
        "file declaration": ("dependency_explanation",),
        "record I/O": ("data_flow",),
        "SQL read": ("database",),
        "SQL insert": ("database", "data_flow"),
        "SQL update": ("database", "data_flow"),
        "SQL delete": ("database",),
        "batch": ("workflow", "operations"),
        "branch rule": ("validation",),
        "interface": ("exchange",),
        "IBM i operational command": ("operations",),
    }
    facts = defaultdict(set)
    authored = defaultdict(list)
    for fact in discovery["facts"]:
        facts[fact["path"]].update(signals.get(fact["category"], ()))
        statement = fact.get("statement", "")
        if fact["category"] == "record I/O" and re.match(r"\s*WRITE\b", statement, re.I):
            # A WRITE establishes an output operation. The author must check the declaration
            # and establish whether the destination is a printer before describing reporting.
            facts[fact["path"]].add("reporting")
        if fact["category"] in {"logic", "branch rule"} and re.search(r"\w\s*[+*/-]\s*\w", statement):
            facts[fact["path"]].add("calculations")
    for row in claims:
        detail = row.get("detail") or {}
        if row.get("feature") and detail.get("site_topic"):
            authored[feature_key(row["feature"]), detail["site_topic"]].append(detail)
    limit = max(0, min(16, int(os.getenv("IBMI_MODULE_CONTRACT_REFINEMENT_LIMIT", "4"))))
    for context in module_contexts[:limit]:
        label = context.capabilities[0]
        paths = {ref["path"] for ref in context.evidence}
        applicable = set.union(set(), *(facts[path] for path in paths))
        gaps = []
        for topic in sorted(applicable):
            fields = contract["required_detail"].get(topic, ())
            if any(all(detail.get(field) for field in fields) and any(
                    loc["role"] == "direct" for loc in detail.get("evidence_locations", []))
                    for detail in authored[feature_key(label), topic]):
                continue
            gaps.append({"topic": topic, "required_detail": list(fields)})
        if gaps:
            yield context.model_copy(update={"static_hints": gaps, "scope":
                f"Complete evidenced missing module topics for {label}. Use the exact listed topic value in "
                "detail.site_topic and the module name in feature. Cite narrow original lines and return explicit "
                "gaps when a required field cannot be supported. Avoid duplicate findings."})


def incomplete_walkthroughs(discovery, sources, findings, feedback, budget, *, limit=None):
    """Build bounded repair requests from uncovered executable responsibilities and lines."""
    if limit is None:
        limit = max(0, min(32, int(os.getenv("A3_WALKTHROUGH_REFINEMENT_LIMIT", "8"))))
    provisional = [{**row, "id": str(index)} for index, row in enumerate(findings)]
    incoming, outgoing = source_relationships(discovery)
    ledger = sorted(coverage_ledger(discovery, sources, provisional),
                    key=lambda row: (-sum(gap.get("materiality") == "critical" for gap in row["unresolved_locations"]),
                                     not row["critical_candidate"], bool(row["walkthrough_claims"]), row["path"]))
    for row in [item for item in ledger if item["classification"] not in {"Complete", "Substantially Complete"}][:limit]:
        path = row["path"]
        gaps = row["unresolved_locations"]
        support, _ = source_support(discovery, sources, path, incoming, outgoing, limit=min(2400, budget // 5))
        support = [item for item in support if item["path"] != path]
        available = budget - sum(len(encode(item)) for item in support)
        spans = sorted(sources.spans(path), key=lambda span: not any(
            span["start"] <= gap["line"] <= span["end"] for gap in gaps))
        evidence, cost = [], 0
        for span in spans:
            size = len(encode(span))
            if cost + size <= available:
                evidence.append(span)
                cost += size
        if evidence:
            gaps = [gap for gap in gaps if any(ref["start"] <= gap["line"] <= ref["end"] for ref in evidence)]
            yield AgentContext(evidence=[*sorted(evidence, key=lambda span: span["start"]), *support],
                claims=[], related_members=list(dict.fromkeys(item["path"] for item in support)),
                feedback=feedback, sections=["programs", "rules"], static_hints=gaps,
                gaps=row["missing_responsibilities"],
                scope=f"Targeted walkthrough refinement: {path}. Explain missing material functional blocks with entry, "
                      "rules, ordered work, calculations, outcomes and transaction effects where supported. "
                      "Consolidate related statements into usable maintenance guidance and cite the precise supporting ranges.")


async def targeted_reanalysis(contexts, cache, sources, *, allow_partial=False):
    """Route executable behavior and data/interface gaps to their existing owners."""
    limit = max(0, min(12, int(os.getenv("IBMI_TARGETED_REANALYSIS_LIMIT", "4"))))
    data = {"data effects", "interfaces", "transactions"}
    requests = defaultdict(list)
    data_sections = {"database", "dependencies", "structures", "interfaces"}
    for context in contexts[:limit]:
        path = context.evidence[0]["path"]
        areas = {item["responsibility"] for item in context.static_hints} | set(context.gaps)
        role = "A2" if areas and (areas <= data or areas & data and not requests.get("A2") and requests.get("A1")) else "A1"
        sections = blueprint(role)[0]["sections"]
        if role == "A2":
            sections = [section for section in sections if section in data_sections]
        query = context.model_copy(update={"scope": path, "sections": sections,
            "feedback": (context.feedback + "\nReanalyse the exact uncovered responsibilities in this source member. "
                         "Report direct spans, calls, data effects and alternatives only where the export supports them.").strip()})
        requests[role].append((context, query))
    results = {}
    async with asyncio.TaskGroup() as tasks:
        for role, pairs in requests.items():
            results[role] = tasks.create_task(remote_analysis(role, (query for _, query in pairs), cache, sources,
                                                            allow_partial=allow_partial))
    # Each returned finding is joined by source identity rather than task completion order.
    findings_by_path = defaultdict(list)
    metrics_by_role = {}
    for role, task in results.items():
        outputs, metrics, _ = task.result()
        metrics_by_role[role] = metrics
        for output in outputs:
            for finding in output["claims"]:
                for path in {ref["path"] for key in finding["evidence"] if (ref := sources.resolve(key))}:
                    findings_by_path[path].append(finding)
    expanded = []
    for context in contexts:
        allowed = {ref["id"] for ref in context.evidence}
        primary = context.evidence[0]["path"]
        findings = [row for row in findings_by_path[primary] if set(row["evidence"]) <= allowed]
        expanded.append(context.model_copy(update={"claims": [*context.claims, *findings[:8]]}))
    return expanded, metrics_by_role


def uncovered_member_contexts(sources, findings, feedback, sections, budget):
    """Provide original source for eligible members with no candidate documentation."""
    documented = {ref["path"] for row in findings if row["section"] != "inventory"
                  for key in row["evidence"] if (ref := sources.resolve(key))}
    eligible = sorted((path for path in sources.index() if path not in documented),
                      key=lambda path: (sources.paths[path]["kind"] not in PROGRAMS, path))
    limit = max(0, min(32, int(os.getenv("A3_WALKTHROUGH_REFINEMENT_LIMIT", "8"))))
    grouped = defaultdict(list)
    for path in eligible[:limit]:
        kind = sources.paths[path]["kind"]
        if kind in PROGRAMS:
            section = "programs"
        elif kind in DDS | {"Db2 SQL", "Copybook", "Binder"}:
            section = "structures"
        else:
            section = "batch"
        if section in sections:
            grouped[section].extend(sources.spans(path))
    for section, refs in grouped.items():
        for span in batches(refs, budget):
            yield AgentContext(evidence=span, claims=[], feedback=feedback, sections=[section],
                scope="Uncovered member documentation. Explain each distinct member's declared structure or actual "
                      "processing using narrow source citations. Distinguish logical access paths from physical constraints, "
                      "and operational script instructions from deployed behavior. Report unsupported members as gaps.")


def module_taxonomy_context(sources, claims, feedback, budget):
    context = application_context("overview", claims, sources, feedback, budget=max(48000, budget), per_member=1)
    return context.model_copy(update={"scope": (
        "Canonical module taxonomy only. For each major business responsibility output an overview finding named with its "
        "business capability in both feature and heading, detail.site_topic=module_taxonomy, detail.capability_type=business. Use evidence_locations "
        "with role=direct and tight executable line coordinates. List exact input candidate labels belonging to this "
        "module in equivalent_feature_labels, including subordinate operation and rule names. One program may support "
        "different verified business responsibilities. Never promote an isolated guard, procedure name, field or result. "
        "A launcher, wrapper, routing-only component or error monitor is supporting infrastructure. Document it as part "
        "of the business module it starts or supports. Promote it independently only if source proves a separate business outcome."
    )})


def application_synthesis_contexts(section, claims, sources, feedback, budget):
    topics = {
        "overview": (
            (("programs", "interfaces"), "application_identity, background, features, hierarchy"),
            (("security", "screens", "batch", "interfaces"), "authorization, personas"),
            (("batch", "screens", "programs"), "primary_overview, primary_workflow, primary_behaviour, primary_summary"),
        ),
        "architecture": (
            (("interfaces", "batch", "programs"), "primary_scope, primary_overview"),
        ),
    }
    for focus, allowed in topics[section]:
        context = application_context(section, claims, sources, feedback, budget=budget, focus=focus)
        yield context.model_copy(update={"scope": (
            f"Application synthesis: {section}. Author separate findings with detail.site_topic from {allowed}. "
            "Return one distinct narrative for each topic supported by the supplied source, including material limitations. "
            "Cite the source directly. Do not produce taxonomy findings for this request."
        )})


def evidence_gap_contexts(sources, findings, feedback, budget, *, limit):
    """Retrieve affected members only and prioritize material unsupported assertions."""
    from .semantic_recovery import positions
    from .source_evidence import scoped_security_observation

    grouped = defaultdict(list)
    for row in findings:
        if row["section"] not in {"programs", "rules"} or positions(row, sources) or scoped_security_observation(row):
            continue
        paths = list(dict.fromkeys(ref["path"] for key in row["evidence"] if (ref := sources.resolve(key))
                                  and sources.paths[ref["path"]]["kind"] in PROGRAMS))
        isolated = row["id"] if (row.get("detail") or {}).get("kind") == "business policy" else ""
        for path in paths if isolated else paths[:1]:
            grouped[path, isolated].append(row)
    ranked = sorted(grouped.items(), key=lambda item: (
        -sum((row.get("detail") or {}).get("kind") == "business policy" for row in item[1]),
        -len(item[1]), item[0]))
    for (path, isolated), claims in ranked[:limit]:
        # Preserve the assertions verbatim so a successful evidence-only repair keeps their IDs.
        hints, selected, available = [], [], budget // 3
        for row in claims:
            hint = {"responsibility": "direct evidence", "claim_id": row["id"], "section": row["section"],
                    "text": row["text"], "module_candidate": row.get("feature"),
                    "operation": (row.get("detail") or {}).get("subfunction")}
            size = len(encode(hint))
            if size <= available:
                hints.append(hint)
                selected.append(row)
                available -= size
        if not hints:
            continue
        cited = {key for row in selected for key in row["evidence"]}
        refs, available = [], budget - sum(len(encode(hint)) for hint in hints)
        for span in sorted(sources.spans(path), key=lambda item: (item["id"] not in cited, item["start"])):
            size = len(encode(span))
            if size <= available:
                refs.append(span)
                available -= size
        if refs:
            focus = (
                "This is a single critical assertion. Document only the supplied implementing member's contribution "
                "to the assertion. Write a separately cited replacement for each distinct operation in this member. For each replacement, "
                "copy the supplied claim_id into detail.replaces_claim. Use only the single member's executable "
                "branch locations, record each producing condition with its exact operator and code, and include "
                "the earlier guards and successful continuation when the member establishes them. Do not repeat "
                "a composite result-code list. " if isolated else ""
            )
            yield AgentContext(evidence=sorted(refs, key=lambda ref: ref["start"]), claims=[],
                feedback=feedback, sections=["programs", "rules", "batch", "interfaces", "database", "security"],
                static_hints=hints, scope=f"Source evidence and maintenance contract refinement for {path}. " + focus +
                "For each unchanged assertion you can directly prove, repeat its exact text and section and supply direct "
                "coordinates. The caller's invocation and handling are direct evidence of caller behavior; the callee's "
                "internal decisions need separate locations. If an assertion is materially wrong or combines unrelated "
                "rules, return precise replacement findings. Set detail.replaces_claim to the supplied claim_id on "
                "every replacement. For a multi-program composite, document the scoped member's "
                "conditions, operators, result codes and evaluation order. Treat absence of explicit security checks "
                "as a scoped security observation, with context citations covering the entire inspected member and explicit "
                "limits on caller, object authority and runtime conclusions. If unsupported, report it as a gap. "
                "Write a separate finding only for source-supported business operations, calculations, workflows, reporting, "
                "interfaces, or actionable diagnostics that are materially missing. Use a consistent business-oriented "
                "subfunction, source-backed owner, related_unit_headings, and the appropriate detail.site_topic.")


def refine_material_documentation(discovery, preceding, feedback, cache, sources, revision, prior_document=None):
    from .semantic_recovery import carry_previous, score

    if AGENT_RUNTIME != "direct" or sources is None:
        raise ValueError("Material refinement requires the direct hybrid runtime and original source evidence.")
    started = time.monotonic()
    from .source_evidence import normalize_caller_evidence

    preceding, deterministic_repairs = normalize_caller_evidence(preceding, discovery, sources)
    existing = preceding["claims"]
    previous_refinement = preceding.get("metrics", {}).get("material_refinement", {})
    restored, recovery = carry_previous(existing, prior_document, sources)
    retained = [*existing, *restored]
    limit = max(0, min(8, int(os.getenv("IBMI_MATERIAL_REPAIR_LIMIT", "4"))))
    evidence_only = os.getenv("IBMI_EVIDENCE_ONLY", "0") == "1"
    contract_limit = max(0, min(limit - 1, int(os.getenv("IBMI_TARGETED_CONTRACT_LIMIT", "1"))))
    budget = semantic_context_budget()
    modules = business_module_contexts(sources, retained, feedback, blueprint("A3")[0]["sections"], budget)
    contracts = list(contract_completion_contexts(discovery, sources, list(modules), retained))[:contract_limit] if contract_limit else []
    evidence_limit = limit - len(contracts)
    contexts = list(evidence_gap_contexts(sources, retained, feedback, budget, limit=evidence_limit))
    if evidence_only:
        contexts = [context.model_copy(update={"scope": context.scope + " Return only repairs or corrections to "
                    "supplied assertions. Echo the entire original text verbatim when supplying its missing citations. "
                    "Locate all material parts, including nearby producing conditions. Do not author new assertions."})
                    for context in contexts]
    else:
        contexts.extend(incomplete_walkthroughs(discovery, sources, retained, feedback, budget, limit=evidence_limit - len(contexts)))
    before = score(discovery, sources, existing)
    inherited = score(discovery, sources, retained)
    if not contexts and not contracts:
        raise ValueError("No eligible material gaps are available for this refinement pass.")
    async def refine():
        async with asyncio.timeout(max(120, min(2400, int(os.getenv("IBMI_MATERIAL_REPAIR_SECONDS", "900"))))):
            scoped, analysts = await targeted_reanalysis(contexts, cache, sources, allow_partial=True)
            outputs, metrics, _ = await author_batches([*scoped, *contracts], cache, sources, allow_partial=True)
            return outputs, metrics, analysts
    try:
        outputs, metrics, analysts = asyncio.run(refine())
    except TimeoutError as exc:
        raise DirectModelError("The bounded material repair reached its execution limit.") from exc
    alternatives = [{**row, "id": f"R{revision}-material-{index:05d}"}
                    for index, row in enumerate((row for output in outputs for row in output["claims"]), 1)]
    # Existing findings stay in place. Only new assertions with original evidence enter the draft.
    from .semantic_recovery import apply_scoped_replacements, contradicts, positions, repair_direct_mapping

    eligible = {hint["claim_id"] for context in contexts for hint in context.static_hints if "claim_id" in hint}
    eligible -= {edge["claim_id"] for edge in preceding.get("source_edges", [])}
    retained, alternatives, replacements = apply_scoped_replacements(retained, alternatives, eligible, sources)

    def fingerprint(row):
        return row["section"], " ".join(row["text"].casefold().split())

    fingerprints = defaultdict(list)
    for index, row in enumerate(retained):
        fingerprints[fingerprint(row)].append(index)
    accepted, conflicts = [], []
    repaired = [*previous_refinement.get("direct_evidence_repaired", []), *deterministic_repairs]
    for row in alternatives:
        key = fingerprint(row)
        matches = fingerprints.get(key)
        if matches and len(matches) == 1 and not positions(retained[matches[0]], sources):
            index = matches[0]
            if replacement := repair_direct_mapping(retained[index], row, sources):
                retained[index] = replacement
                repaired.append(replacement["id"])
        elif not evidence_only and key not in fingerprints and positions(row, sources):
            if contradicts(row, [*retained, *accepted], sources):
                conflicts.append(row["id"])
                continue
            accepted.append(row)
            fingerprints[key] = []
    result = dict(preceding)
    result.update(claims=[*retained, *accepted],
                  gaps=list(dict.fromkeys([*preceding["gaps"], *(gap for output in outputs for gap in output["gaps"])])),
                  metrics={**metrics, "agent": "A3", "runtime": DIRECT_RUNTIME,
                           "targeted_reanalysis": analysts, "duration_ms": round((time.monotonic() - started) * 1000),
                           "material_refinement": {"before": before, "after_preservation": inherited,
                                "after": score(discovery, sources, [*retained, *accepted]), "accepted": len(accepted),
                                "selected_members": len(contexts), "selected_contract_contexts": len(contracts),
                                "stopping_reason": "bounded refinement pass completed",
                                "contradictions_rejected": conflicts,
                                "direct_evidence_repaired": list(dict.fromkeys(repaired)),
                                "claim_replacements": [*previous_refinement.get("claim_replacements", []), *replacements],
                                "archived_recovery": recovery}})
    return result



def refine_calculations(discovery, preceding, feedback, cache, sources):
    """Keep accepted findings intact and author only source-indexed calculations."""
    from .calculations import calculation_sites, verify_note
    from .calculation_control import narrative_conflicts, source_control, validate_control

    if AGENT_RUNTIME != "direct" or sources is None:
        raise ValueError("Calculation refinement requires the direct hybrid runtime and original source evidence.")
    started = time.monotonic()
    sites_by_path = {path: sites for path in sources.index() if (sites := calculation_sites(
        path, sources.paths[path]["kind"], sources.lines(path)))}
    existing = {note["id"]: note for note in preceding.get("calculation_documentation", [])}
    review = {}
    for member, lines in json.loads(os.getenv("IBMI_CALCULATION_REVIEW", "{}")).items():
        path = member if member in sites_by_path else next(
            (path for path in sites_by_path if path.rsplit("/", 1)[-1].casefold() == member.casefold()
             and sum(other.rsplit("/", 1)[-1].casefold() == member.casefold() for other in sites_by_path) == 1), None)
        if not path or not isinstance(lines, list) or any(type(line) is not int or line < 1 for line in lines):
            raise ValueError("Calculation review requires a unique source member and optional exact site lines.")
        selected = [site for site in sites_by_path[path] if not lines or site["line"] in lines]
        if not selected or lines and set(lines) != {site["line"] for site in selected}:
            raise ValueError("Calculation review lines must match indexed source expressions.")
        review[path] = selected
    covered = {site for note in existing.values() if not note["missing_detail"] for site in note["sites"]}
    claims = preceding["claims"]
    taxonomy = sorted({row["feature"] for row in claims if row.get("feature")
                       and (row.get("detail") or {}).get("site_topic") == "module_taxonomy"})
    by_member = defaultdict(list)
    for claim in claims:
        if claim["section"] in {"programs", "rules", "interfaces", "database"}:
            for path in {ref["path"] for ident in claim["evidence"] if (ref := sources.resolve(ident))} & sites_by_path.keys():
                by_member[path].append(claim)
    limit = max(1, min(24, int(os.getenv("IBMI_CALCULATION_MEMBER_LIMIT", "12"))))
    budget = semantic_context_budget()
    contexts = []
    controls = {}
    for path, sites in sorted(sites_by_path.items(), key=lambda item: (-len(item[1]), item[0])):
        pending = review.get(path, []) if review else [site for site in sites if site["id"] not in covered]
        if not pending or len(contexts) >= limit:
            continue
        candidate_lines = {site["line"] for site in pending}
        spans = sorted(sources.spans(path), key=lambda ref: (
            not any(ref["start"] <= line <= ref["end"] for line in candidate_lines), ref["start"]))
        if path in review:
            control = source_control(sources.lines(path), sources.paths[path]["kind"], pending)
            controls[path] = control
            if control["predicates"]:
                # Give the author only the selected statements. Keep the original
                # evidence ID so citations still resolve against the snapshot.
                first = min(item["line"] - 1 for item in control["predicates"])
                end = max(item["end"] for item in control["predicates"])
                spans = [{**ref, "start": lo, "end": hi,
                          "source": "\n".join(ref["source"].splitlines()[lo - ref["start"]:hi - ref["start"] + 1])}
                         for ref in spans if (lo := max(ref["start"], first)) <= (hi := min(ref["end"], end))]
            contexts.append(AgentContext(evidence=spans, claims=[], feedback=feedback, sections=["programs"],
                static_hints=[{"source_control": control}, *pending], capabilities=[],
                scope=f"Calculation control correction for {path}. Write exactly one replacement narrative for "
                "the listed calculations only. Write concise maintenance prose with plain business terms, and use "
                "the evidence field for citations. Copy source_control guards and predicates exactly into "
                "detail.calculation using the response schema fields. " + (
                    "Describe the aggregate and the full WHERE truth conditions. Describe each OR operand as "
                    "independently sufficient for inclusion, with exclusion only when no operand is true. Each "
                    "logical step describes one source expression, with no claim about runtime evaluation order, "
                    "procedural guards, validation success, assigned status or downstream consumers."
                    if control["predicates"] else
                    "Describe the indexed calculations and the ordered guards that govern them. State which "
                    "conditions immediately return and which only assign a result. Give an explicit success "
                    "decision and output for each nested validation that can pass, naming the conditions and "
                    "retained result. Treat preceding lookups as prerequisites unless they occur within the "
                    "selected validation. When guards pass, identify the next source operation. In the narrative "
                    "use the source-defined result exactly and omit surrounding SQL filters and error processing.")))
            continue
        support, _ = source_support(discovery, sources, path, limit=budget // 4)
        evidence, size = [], 0
        for ref in [*spans, *support]:
            cost = len(encode(ref))
            if size + cost <= budget * 3 // 4:
                size += cost
                evidence.append(ref)
        allowed = {ref["id"] for ref in evidence}
        related = []
        for row in by_member[path]:
            refs = [ident for ident in row["evidence"] if ident in allowed]
            if refs:
                related.append({"text": row["text"][:450], "feature": row.get("feature"), "evidence": refs})
        hints = [{key: value for key, value in site.items() if key in {"line", "category", "expression"}}
                 for site in pending if any(ref["path"] == path and ref["start"] <= site["line"] <= ref["end"]
                                            for ref in evidence)]
        contexts.append(AgentContext(evidence=evidence, claims=related[:8], feedback=feedback,
            sections=["programs"], static_hints=hints, capabilities=taxonomy,
            scope=f"Calculation documentation for {path}. Write only a material calculation in this implementing member. "
            "The static hints identify every calculation expression still needing documentation. Cover each hinted "
            "source line. Separate distinct SQL statements and independently initiated algorithms. "
            "Group intermediate aggregates and ordered guards with their owning calculation, and separate independent "
            "algorithms in separate findings. Use a business-oriented heading and the owning supplied module label "
            "as feature if supported. Use detail.site_topic=calculations. In detail.calculation.expressions copy the "
            "listed material technical expressions verbatim and cite each exact implementing line as direct. "
            "Supply structured inputs with source variable and origin, business formula, preconditions, ordered steps, "
            "decisions with actual operators and return codes, numeric precision and scale, outcomes and implementation "
            "effects. Always supply detail.formula as a business-readable description plus the technical expression. "
            "Omit temporary evidence aliases from narrative prose. Cite numeric declarations and data reads and writes. "
            "If the rounding mode is absent say so. "
            "For a simple arithmetic intermediate, provide an example using illustrative values and the exact "
            "cited expression from the hints. Use strings for values and result. Leave example null if not meaningful. "
            "Report limitations instead of inventing logic. Do not write other findings."))

    async def refine():
        async with asyncio.timeout(900):
            return await author_batches(contexts, cache, sources, allow_partial=True)

    outputs, metrics, _ = asyncio.run(refine()) if contexts else ([], {"requests": 0, "cache_hits": 0,
                                                                   "input_tokens": 0, "output_tokens": 0}, None)
    rejected = 0
    replacements = {}
    for output in outputs:
        for row in output["claims"]:
            if review:
                refs = [ref for ident in row["evidence"] if (ref := sources.resolve(ident))]
                paths = {ref["path"] for ref in refs}
                if len(paths) != 1 or (path := next(iter(paths))) not in controls:
                    rejected += 1
                    continue
                detail = row["detail"] or {}
                authored = (detail.get("calculation") or {}).get("control") or {}
                control = controls[path]
                cited = [(ref["start"], ref["end"]) for ref in refs]
                errors = validate_control(control, authored, cited) + narrative_conflicts(control, detail)
                fields = ("purpose", "formula", "preconditions", "steps", "branches", "outputs")
                selected = {site["id"] for site in review[path]}
                template = next((note for note in existing.values() if note["path"] == path
                                 and not note["missing_detail"] and set(note["sites"]) == selected), None)
                if errors or not template or not all(detail.get(key) for key in fields):
                    rejected += 1
                    continue
                merged = {**template["detail"], **{key: detail[key] for key in fields}}
                merged["calculation"] = {**template["detail"]["calculation"], "control": authored}
                extra = [{"path": path, "evidence_id": ref["id"], "start": ref["start"],
                          "end": ref["end"], "role": "direct"} for ref in refs]
                locations = list({(loc["evidence_id"], loc["start"], loc["end"], loc["role"]): loc
                                  for loc in [*template["locations"], *extra]}.values())
                replacements[path] = {**template, "text": row["text"], "detail": merged,
                                      "locations": locations, "source_control": control}
                continue
            direct_members = {ref["path"] for item in (row.get("detail") or {}).get("evidence_locations", [])
                              if item["role"] == "direct" and (ref := sources.resolve(item["evidence_id"]))}
            legacy = [claim for path in sorted(direct_members) for claim in by_member[path] if any(
                loc["role"] == "direct" and (ref := sources.resolve(loc["evidence_id"])) and ref["path"] == path
                for loc in (claim.get("detail") or {}).get("evidence_locations", []))]
            if note := verify_note(row, sources, sites_by_path, legacy):
                old = existing.get(note["id"])
                if not old or set(note["missing_detail"]) <= set(old["missing_detail"]):
                    existing[note["id"]] = note
            else:
                rejected += 1
    if review:
        for path, note in replacements.items():
            selected = set(note["sites"])
            if any(selected.intersection(old["sites"]) and not set(old["sites"]) <= selected for old in existing.values()):
                raise ValueError("Calculation review cannot partially replace an accepted note.")
            existing = {ident: old for ident, old in existing.items() if not selected.intersection(old["sites"])}
            existing[note["id"]] = note
    return {**preceding, "calculation_documentation": list(existing.values()),
            "calculation_gaps": list(dict.fromkeys(gap for output in outputs for gap in output["gaps"])),
            "metrics": {**metrics, "agent": "A3", "runtime": DIRECT_RUNTIME,
                         "material_refinement": preceding.get("metrics", {}).get("material_refinement", {}),
                         "duration_ms": round((time.monotonic() - started) * 1000),
                         "calculation_refinement": {"selected_members": len(contexts), "accepted": len(existing),
                                                    "rejected": rejected,
                                                    "reviewed_members": sorted(replacements),
                                                    "unresolved_review_members": sorted(review.keys() - replacements.keys())}}}


def refine_workflow_narratives(preceding, baseline, feedback, cache, sources):
    from .workflow_narratives import bind_narrative, narrative_contexts, prepare_narrative, unbind_narrative, validate_narrative

    if AGENT_RUNTIME != "direct" or sources is None:
        raise ValueError("Workflow narrative synthesis requires direct A3 and an original source snapshot.")
    workflows = {row["id"]: row for row in baseline.get("functional_workflows", []) if row["graph"]}
    if not workflows:
        raise ValueError("A saved source-backed workflow draft is required before narrative synthesis.")
    existing = {ident: note for ident, note in preceding.get("workflow_narratives", {}).items() if ident in workflows
                and note["graph_sha256"] == digest(encode(workflows[ident]["graph"]))}
    selected = {name.strip() for name in os.getenv("IBMI_WORKFLOW_REVIEW", "").split(",") if name.strip()}
    if selected - {row["title"] for row in workflows.values()}:
        raise ValueError("Select only workflow names from the current draft.")
    parts = {name.strip() for name in os.getenv("IBMI_WORKFLOW_NARRATIVE_PARTS", "").split(",") if name.strip()}
    if parts - {"trigger", "prerequisites", "stages", "outcomes", "transactions"} or parts and not selected:
        raise ValueError("Select valid narrative sections and name the workflows to revise.")
    contexts = list(narrative_contexts(baseline, feedback, selected, {}))
    outputs, metrics, _ = asyncio.run(author_batches(contexts, cache, sources, allow_partial=True)) if contexts else (
        [], {"requests": 0, "input_tokens": 0, "output_tokens": 0, "cache_hits": 0}, None)
    rejected = {}
    allowed = {row["workflow"] for context in contexts for row in context.static_hints}

    def retain(responses):
        for output in responses:
            for narrative in output.get("narratives", []):
                ident = narrative["workflow"]
                if ident not in allowed:
                    continue
                narrative = prepare_narrative(workflows[ident], narrative)
                if parts and ident in existing:
                    previous = unbind_narrative(workflows[ident], existing[ident])
                    narrative = {**previous, **{part: narrative[part] for part in parts}}
                if errors := validate_narrative(workflows[ident], narrative):
                    rejected[ident] = errors
                    continue
                existing[ident] = bind_narrative(workflows[ident], narrative)
                rejected.pop(ident, None)

    retain(outputs)
    repairs = (allowed - existing.keys()) | rejected.keys()
    if repairs:
        corrections = [f'{workflows[ident]["title"]}: {" ".join(rejected.get(ident, ["No narrative was returned."]))}'
                       for ident in sorted(repairs)]
        repair_contexts = narrative_contexts(baseline, feedback + "\nCorrect these validation findings:\n" + "\n".join(corrections),
                                            {workflows[ident]["title"] for ident in repairs}, {})
        corrected, usage, _ = asyncio.run(author_batches(repair_contexts, cache, sources, allow_partial=True))
        add_metrics(metrics, usage)
        retain(corrected)
    return {**preceding, "workflow_narratives": existing,
            "metrics": {**metrics, "agent": "A3", "runtime": DIRECT_RUNTIME,
                         "workflow_narratives": {"accepted": len(existing), "expected": len(workflows),
                                                "rejected": rejected, "pending": sorted(workflows.keys() - existing.keys())}}}


def refine_operations(discovery, preceding, feedback, cache, sources, scope, prior=(), *, require_operations=True):
    from .operation_model import combine_proposals, member_aliases, synthesis_context, validate_synthesis

    if AGENT_RUNTIME != "direct" or sources is None:
        raise ValueError("Canonical operation synthesis requires direct A3 and an original source snapshot.")
    existing = preceding.get("canonical_operations")
    aliases = member_aliases(discovery["inventory"])
    selected = set()
    if existing and require_operations:
        for name in filter(None, map(str.strip, os.getenv("IBMI_OPERATION_REVIEW", "").split(","))):
            matches = [path for path in aliases.values() if name == path or name.casefold() == path.rsplit("/", 1)[-1].casefold()]
            if len(matches) != 1:
                raise ValueError("Operation review requires a unique source filename or exact path.")
            selected.add(matches[0])
    context = synthesis_context(discovery, sources, [*preceding["claims"], *(row for role in prior for row in role["claims"])],
                                feedback, selected, existing)
    outputs, metrics, _ = asyncio.run(remote_analysis("A3", [context], cache, sources))
    proposal = combine_proposals(existing, outputs[0], selected, aliases) if selected else outputs[0]
    canonical = validate_synthesis(proposal, discovery, sources, scope)
    if require_operations and not canonical["operations"]:
        raise ValueError("A3 returned no operations with source-backed primary ownership.")
    return {**preceding, "canonical_operations": canonical,
            "metrics": {**metrics, "agent": "A3", "runtime": DIRECT_RUNTIME,
                         "ownership_synthesis": {"operations": len(canonical["operations"]),
                                                 "components": len(canonical["components"])}}}


def run_agent(agent_id, discovery, prior, feedback, cache=None, sources=None, section=None, application_scope=None):
    started = time.monotonic()
    profile, _, _, lifecycle = blueprint(agent_id)
    sections = [section] if section else profile["sections"]
    refinement_metrics = {}
    totals = {"requests": 0, "input_tokens": 0, "output_tokens": 0, "estimated_cost": None, "model": None,
              "cache_hits": 0}
    schema_version = lifecycle["schema_version"]
    contract = output_contract(agent_id, sources is not None)
    if AGENT_RUNTIME == "direct":
        groups = contexts_for(agent_id, discovery, prior, feedback, sections, AGENT_RUNTIME, sources)
        synthesis_sections = [s for s in sections if s in {"overview", "architecture"}] if sources is not None and agent_id == "A3" else []
        if synthesis_sections:
            groups = (entry for entry in groups if not entry.scope.startswith("Application synthesis:"))
        first = next(groups, None)
        if first is None and not synthesis_sections:
            first = AgentContext(evidence=[], claims=[], feedback=feedback, sections=sections,
                                 scope="No applicable source evidence or claims were discovered")
        if first is None:
            outputs = []
        else:
            contexts = chain((first,), groups)
            if agent_id == "A3" and sources is not None and section is None:
                try:
                    outputs, totals, schema_version = asyncio.run(author_batches(contexts, cache, sources))
                except ExceptionGroup as exc:
                    if all(isinstance(error, DirectModelError) for error in exc.exceptions):
                        raise exc.exceptions[0] from exc
                    raise
            else:
                outputs, totals, schema_version = asyncio.run(remote_analysis(agent_id, contexts, cache, sources))
        if agent_id == "A3" and sources is not None:
            findings = [row for output in outputs for row in output["claims"]]
            budget = semantic_context_budget()
            followup = list(program_synthesis(sources, findings, feedback, budget)) if "programs" in sections else []
            inputs = findings + [row for result in prior for row in result["claims"]]
            for key in synthesis_sections:
                followup.extend(application_synthesis_contexts(key, inputs, sources, feedback, max(24000, budget)))
            if followup:
                revised, metrics, schema_version = asyncio.run(author_batches(followup, cache, sources))
                outputs.extend(revised)
                totals["model"] = metrics["model"]
                add_metrics(totals, metrics)
            if "overview" in sections:
                covered_findings = [row for output in outputs for row in output["claims"]]
                taxonomy = module_taxonomy_context(sources, covered_findings + [
                    row for analysis in prior for row in analysis["claims"]], feedback, max(24000, budget))
                if taxonomy.evidence:
                    authored, metrics, schema_version = asyncio.run(author_batches([taxonomy], cache, sources))
                    canonical = [row for output in authored for row in output["claims"] if
                                 (row.get("detail") or {}).get("site_topic") == "module_taxonomy"]
                    if canonical:
                        for output in outputs:
                            output["claims"] = [row for row in output["claims"] if
                                                (row.get("detail") or {}).get("site_topic") != "module_taxonomy"]
                        outputs.append({"claims": canonical, "gaps": [gap for output in authored for gap in output["gaps"]]})
                    add_metrics(totals, metrics)
            if section is None:
                module_findings = [row for output in outputs for row in output["claims"]]
                modules = list(business_module_contexts(sources, module_findings, feedback, sections, budget))
                if modules:
                    authored, metrics, schema_version = asyncio.run(author_batches(modules, cache, sources))
                    outputs.extend(authored)
                    add_metrics(totals, metrics)
                    closure = list(contract_completion_contexts(discovery, sources, modules,
                        [row for output in outputs for row in output["claims"]]))
                    if closure:
                        completed, metrics, schema_version = asyncio.run(author_batches(closure, cache, sources))
                        outputs.extend(completed)
                        totals["contract_refinement_requests"] = metrics["requests"]
                        add_metrics(totals, metrics)
                repaired = list(incomplete_walkthroughs(discovery, sources,
                    [row for output in outputs for row in output["claims"]], feedback, budget))
                if repaired:
                    try:
                        repaired, refinement_metrics = asyncio.run(targeted_reanalysis(repaired, cache, sources))
                    except ExceptionGroup as exc:
                        if not all(isinstance(error, DirectModelError) for error in exc.exceptions):
                            raise
                        refinement_metrics = {"status": "analyst reanalysis unavailable",
                                              "errors": [str(error) for error in exc.exceptions]}
                    refined, metrics, schema_version = asyncio.run(author_batches(repaired, cache, sources))
                    totals["walkthrough_refinement_requests"] = metrics["requests"]
                    outputs.extend(refined)
                    add_metrics(totals, metrics)
                missing = list(uncovered_member_contexts(sources,
                    [row for output in outputs for row in output["claims"]], feedback, sections, budget))
                if missing:
                    authored, metrics, schema_version = asyncio.run(author_batches(missing, cache, sources))
                    outputs.extend(authored)
                    add_metrics(totals, metrics)
        result = {k: [item for output in outputs for item in output[k]] for k in ("claims", "gaps")}
        if agent_id == "A3" and sources is None:
            fallback = local_author(discovery, prior, feedback)
            covered = {(entry["section"], evidence) for entry in result["claims"] for evidence in entry["evidence"]
                       if entry["section"] in sections}
            result["claims"].extend(entry for entry in fallback["claims"]
                                    if entry["section"] in sections
                                    and any((entry["section"], evidence) not in covered for evidence in entry["evidence"]))
            result["gaps"].extend(fallback["gaps"])
    elif agent_id in {"A1", "A2"}:
        result = local_analysis(agent_id, discovery, feedback)
    else:
        result = local_author(discovery, prior, feedback)
    result["claims"] = [entry for entry in result["claims"] if entry["section"] in sections]
    if sources is not None and agent_id in {"A1", "A2"}:
        result["dependencies"] = [edge for output in outputs for edge in output["dependencies"]]
    result = contract.model_validate(result).model_dump()
    known = {f["id"] for f in discovery["facts"]
             if sources is None or agent_id == "A3" and f["category"] == "inventory"}
    if sources is not None:
        known.update(key for entry in result["claims"] for key in entry["evidence"] if sources.resolve(key))
    elif agent_id == "A3":
        known &= {key for option in [*prior, local_author(discovery, [], "")]
                  for entry in option["claims"] for key in entry["evidence"]}
    filtered = []
    for entry in result["claims"]:
        if entry["section"] not in sections or not entry["evidence"] or not set(entry["evidence"]) <= known:
            result["gaps"].append(f"Excluded one {agent_id} claim with invalid section or evidence.")
            continue
        filtered.append(entry)
    result["claims"] = [{**entry, "id": f"{agent_id}-{n:05}"} for n, entry in enumerate(filtered, 1)]
    if sources is not None and agent_id in {"A1", "A2"}:
        result["dependencies"] = collect_dependencies([result], sources, discovery)
        if agent_id == "A2":
            result["gaps"].append("Runtime library lists, overrides, and external object bindings require confirmation.")
    if sources is not None and agent_id == "A3" and "dependencies" in sections:
        by_claim = {(entry["text"], tuple(entry["evidence"])): entry["id"] for entry in result["claims"]}
        edges = {}
        for output in prior:
            for edge in output.get("dependencies", []):
                entry = dependency_claim(edge)
                key = (entry["text"], tuple(entry["evidence"]))
                if key not in by_claim:
                    by_claim[key] = f"A3-{len(result['claims']) + 1:05}"
                    result["claims"].append({**entry, "id": by_claim[key], "origin": "dependency index"})
                edges[key] = {**edge, "claim_id": by_claim[key]}
        result["source_edges"] = list(edges.values())
    result["gaps"] = list(dict.fromkeys(result["gaps"]))
    result["metrics"] = {**totals, "targeted_reanalysis": refinement_metrics, "agent": agent_id, "blueprint": profile["version"], "schema": schema_version,
                         "runtime": DIRECT_RUNTIME if AGENT_RUNTIME == "direct" else "Deterministic local runner",
                         "duration_ms": round((time.monotonic() - started) * 1000)}
    if sources is not None and agent_id in {"A1", "A2"}:
        from .source_coverage import source_processing_report
        result["metrics"]["source_processing"] = source_processing_report(
            agent_id, sources, result, totals.get("execution_events", []))
    from .agent_validation import validate_agent_output
    result["metrics"]["validation"] = validate_agent_output(agent_id, result, discovery, sources, prior if agent_id == "A3" else ())
    candidates = result["metrics"].pop("component_candidates", [])
    if candidates and result["metrics"]["validation"]["status"] in {"PASSED", "PASSED_WITH_LIMITATIONS"}:
        for target_key, origin_key in candidates:
            value = json.loads(cache[0].read(origin_key))
            cache[0].put(target_key, encode({"value": value, "sha256": digest(encode(value))}))
    if agent_id == "A3" and section is None and application_scope and sources is not None and AGENT_RUNTIME == "direct":
        canonical = refine_operations(discovery, result, feedback, cache, sources, application_scope, prior,
                                      require_operations=False)
        result["canonical_operations"] = canonical["canonical_operations"]
        add_metrics(result["metrics"], canonical["metrics"])
        result["metrics"]["ownership_synthesis"] = canonical["metrics"]["ownership_synthesis"]
    record("agent.duration", result["metrics"]["duration_ms"], {"agent": agent_id}, unit="ms")
    record("agent.input_tokens", totals["input_tokens"], {"agent": agent_id}, kind="counter")
    record("agent.output_tokens", totals["output_tokens"], {"agent": agent_id}, kind="counter")
    record("agent.estimated_cost", totals["estimated_cost"], {"agent": agent_id}, unit="USD", kind="counter")
    return result
