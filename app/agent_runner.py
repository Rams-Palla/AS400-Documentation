"""Shared MAF role contracts, instructions and request-scoped tools."""
import asyncio
import json
from enum import Enum
from functools import lru_cache

from pydantic import ValidationError, create_model

from .agents import AgentContext, CalculationReviewDetail, SourceAuthorOutput, SourceClaim, blueprint, output_contract
from .config import ROOT
from .direct import InvocationResult
from .rework import ReworkInput, ReworkPlan
from .telemetry import record


class InvalidModelOutput(RuntimeError):
    """The model response failed validation without exposing its contents."""


class OutputValidationFailed(InvalidModelOutput):
    """The structured response remained invalid after the model retry."""


def remap_claim_evidence(claim, ids):
    row = {**claim, "evidence": [ids.get(key, key) for key in claim.get("evidence", [])]}
    if detail := claim.get("detail"):
        if "evidence_locations" in detail:
            row["detail"] = {**detail, "evidence_locations": [
                {**location, "evidence_id": ids.get(location["evidence_id"], location["evidence_id"])}
                for location in detail["evidence_locations"]]}
    return row


def alias_request_evidence(context):
    """Use short IDs in authoring requests and retain the real source IDs for validation."""
    keys = {ref["id"]: f"R{number}" for number, ref in enumerate(context.evidence, 1)}
    return context.model_copy(update={
        "evidence": [{**ref, "id": keys[ref["id"]]} for ref in context.evidence],
        "claims": [remap_claim_evidence(row, keys) for row in context.claims],
        "static_hints": [{**row, "support_id": keys.get(row["support_id"], row["support_id"])}
                         if "support_id" in row else row for row in context.static_hints],
    }), {alias: source for source, alias in keys.items()}


def restore_evidence_ids(output, aliases):
    return {**output, "claims": [remap_claim_evidence(claim, aliases) for claim in output["claims"]]}


@lru_cache(maxsize=64)
def scoped_author_contract(sections, references, calculation_review=False):
    section = Enum("RequestedSection", {f"section_{i}": value for i, value in enumerate(sections)}, type=str)
    fields = {"section": (section, ...)}
    if calculation_review:
        fields["detail"] = (CalculationReviewDetail, ...)
    if references:
        evidence = Enum("RequestEvidence", {f"ref_{i}": value for i, value in enumerate(references)}, type=str)
        fields["evidence"] = (list[evidence], ...)
    claim = create_model("ScopedAuthorFinding", __base__=SourceClaim, **fields)
    return create_model("ScopedAuthorOutput", __base__=SourceAuthorOutput, claims=(list[claim], ...))


def make_agent(role, context, client, feedback_routing, sources, source_reads, tool_calls):
    from agent_framework import Agent, tool

    if feedback_routing:
        if role != "A3":
            raise ValueError("Only A3 can interpret ambiguous documentation feedback.")
        _, instructions, _, _ = blueprint(role)
        task = (ROOT / "blueprints/agents/A3/rework.md").read_text(encoding="utf-8")
        prompt = f"{instructions}\n\nFor this request, perform only the feedback routing task below.\n{task}"
        return Agent(client=client, name=role, instructions=prompt), ReworkPlan
    from .operation_model import BusinessOperation, CanonicalSynthesis, SCOPE
    from .workflow_narratives import NARRATIVE_INSTRUCTIONS, NARRATIVE_SCOPE, NarrativeOutput

    profile, prompt, tool_registry, _ = blueprint(role)
    if role == "A3" and context.scope == NARRATIVE_SCOPE:
        return Agent(client=client, name=role, instructions=NARRATIVE_INSTRUCTIONS), NarrativeOutput
    if role == "A3" and context.scope == SCOPE:
        entries = [row["id"] for item in context.static_hints for row in item.get("conditional_calls", [])]
        schema = CanonicalSynthesis
        if entries:
            dispatch = Enum("DispatchIdentifier", {ident: ident for ident in entries}, type=str)
            operation = create_model("SourcedBusinessOperation", __base__=BusinessOperation, dispatch=(list[dispatch], ...))
            schema = create_model("CanonicalOwnershipResponse", __base__=CanonicalSynthesis, operations=(list[operation], ...))
        return Agent(client=client, name=role, instructions=(
            "You are the application-wide IBM i business operation author. Begin with conditional_calls. For each "
            "entry that selects a transaction or interface action, describe the distinct business operation under "
            "its implementing target. Copy the D identifier alone into dispatch and use the target M identifier "
            "alone in implementation. If multiple actions invoke the same member, produce separate operations "
            "with the ranges for their different effects. A dispatch is entry evidence; the implementation range "
            "belongs in the actual handler. Distinguish guarded common prerequisites from independently dispatched "
            "transactions. A dedicated authorization decision can be an operation and a prerequisite for many "
            "transactions. Relate that service to each applicable downstream operation as an authorization "
            "dependency. Use components for build, initialization, menu routing, scheduling, and batch or "
            "transaction orchestration. Do not put those components in primary implementation. Treat isolated "
            "validations and called utility routines as supporting unless they deliver a separately meaningful "
            "business outcome. Include independent interface, inquiry and reporting activities evidenced in the "
            "original source. Assign coherent modules based on purpose and outcome. Use short business verbs and "
            "nouns as names, with no program aliases, action codes or technical suffixes in the title. Use exact "
            "source ranges spanning the significant implementation, and describe the business outcome. "
            "Use the supplied original source and accepted context only."
        )), schema
    calculation_review = role == "A3" and context.scope.startswith("Calculation control correction for ")
    if calculation_review:
        schema = scoped_author_contract(tuple(context.sections), tuple(ref["id"] for ref in context.evidence), True)
        return Agent(client=client, name=role, instructions=(
            "You are A3, the IBM i documentation author. Correct only the scoped calculation. "
            "The original source controls the technical narrative. Follow the request scope exactly."
        )), schema
    if role == "A3" and sources is not None:
        prompt += "\n\n" + (ROOT / "blueprints/golden/business-site-authoring.md").read_text(encoding="utf-8")
    if role == "A3":
        from .section_prompts import section_instructions
        prompt += "\n\n" + section_instructions(context.sections)
    elif role in {"A1", "A2"} and sources is not None:
        from .material_obligations import EFFECT_FIELDS, MATERIAL_SECTIONS

        choices = []
        for kind, sections in MATERIAL_SECTIONS.items():
            assigned = sorted(sections.intersection(context.sections, profile["sections"]))
            if assigned:
                fields = "/".join(EFFECT_FIELDS.get(kind, ("branches.condition/action/outcome",)))
                choices.append(f"{kind} -> {'/'.join(assigned)} (detail.{fields})")
        prompt += ("\n\nFor this member use only the assigned sections. Supported observation mappings: "
                   + (", ".join(choices) or "none") + ". Copy evidence IDs alone from supplied records or"
                   " successful read_source results. Use the exact primary member, one-based claim_index,"
                   " and matching direct location. Copy each structured outcome verbatim. Bind multiple"
                   " direct sites with location.effect and distinct guards with location.condition."
                   " Keep unsupported observations unresolved with a reason and null claim_index.")
    allowed = {entry["id"]: entry for entry in context.evidence}
    def lookup_evidence(evidence_id: str) -> str:
        """Read an evidence record already present in the current request."""
        found = allowed.get(evidence_id)
        tool_calls.append({"tool": "lookup_evidence", "evidence_id": evidence_id, "found": found is not None})
        return json.dumps(found or {"missing": True}, ensure_ascii=False)

    tools = [tool(lookup_evidence)] if "lookup_evidence" in profile["tools"] and "lookup_evidence" in tool_registry else []
    if (sources is not None and role in {"A1", "A2"}
            and "list_repository" in profile["tools"] and "list_repository" in tool_registry):
        inventory = [row for row in getattr(sources, "repository_manifest", {}).get("inventory", [])
                     if row.get("entry_type") == "file"]

        def list_repository(offset: int = 0, limit: int = 100, source_type: str = "") -> str:
            """Page through the complete source inventory and its deterministic ownership dispositions."""
            offset = max(0, offset)
            limit = min(200, max(1, limit))
            rows = [row for row in inventory if not source_type or
                    row.get("source_type", "").casefold() == source_type.casefold()]
            selected = rows[offset:offset + limit]
            next_offset = offset + len(selected) if offset + len(selected) < len(rows) else None
            tool_calls.append({"tool": "list_repository", "offset": offset, "limit": limit,
                               "source_type": source_type[:80], "returned": len(selected),
                               "total": len(rows), "next_offset": next_offset})
            return json.dumps({"total": len(rows), "offset": offset, "next_offset": next_offset,
                               "entries": [{key: row.get(key) for key in
                                            ("path", "source_type", "bytes", "sha256", "disposition",
                                             "analysis_eligible", "primary_agent", "cross_agent_access")}
                                           for row in selected]}, ensure_ascii=False)

        tools.append(tool(list_repository))
    if (sources is not None and role in {"A1", "A2"}
            and "read_source" in profile["tools"] and "read_source" in tool_registry):
        reads = 0

        def read_source(member: str, line: int = 1) -> str:
            """Read a bounded span from an exported member by exact relative path or unique member name."""
            nonlocal reads
            if reads >= 4:
                tool_calls.append({"tool": "read_source", "member": member[:300], "line": line,
                                   "status": "limit_reached", "reads_used": reads,
                                   "read_limit": 4, "reads_remaining": 0})
                return json.dumps({"status": "limit_reached", "reason": "retrieval_exhausted",
                                   "reads_used": reads, "read_limit": 4, "reads_remaining": 0})
            reads += 1
            found = sources.read(member, line)
            if "id" in found:
                source_reads.append(found["id"])
            tool_calls.append({"tool": "read_source", "member": member[:300], "line": line,
                               "status": found.get("status", "available"), "path": found.get("path"),
                               "start": found.get("start"), "end": found.get("end"),
                               "evidence_id": found.get("id")})
            return json.dumps(found, ensure_ascii=False)

        tools.append(tool(read_source))
    schema = (scoped_author_contract(tuple(dict.fromkeys(context.sections)), tuple(allowed))
              if role == "A3" and sources is not None and context.sections else output_contract(role, sources is not None))
    return Agent(client=client, name=role, instructions=prompt, tools=tools), schema


async def run_role(role, payload, client, model, *, feedback_routing=False, sources=None,
                   max_output_tokens=None, response_check=None, retry_marker=None):
    from agent_framework.exceptions import ChatClientException
    from .operation_model import SCOPE

    context = (ReworkInput if feedback_routing else AgentContext).model_validate(payload)
    aliases = {}
    if role == "A3" and sources is not None and not feedback_routing and context.scope != SCOPE:
        context, aliases = alias_request_evidence(context)
    source_reads = []
    tool_calls = []
    agent, schema = make_agent(role, context, client, feedback_routing, sources, source_reads, tool_calls)
    input_tokens = output_tokens = 0
    for attempt in range(2):
        prompt = context.model_dump_json()
        if attempt:
            prompt += "\nReturn one concise, complete JSON object matching the required schema."
            if not feedback_routing:
                prompt += " Use only the supplied evidence and cite the most relevant IDs."
            if role == "A2" and sources is not None:
                prompt += " Group repeated operations and related fields. Describe each distinct dependency once."
        try:
            async with asyncio.timeout(140):
                options = {
                    "response_format": schema, "store": False, "truncation": "disabled",
                }
                if max_output_tokens is not None:
                    options["max_output_tokens"] = max_output_tokens
                response = await agent.run(prompt, options=options)
            usage = response.usage_details or {}
            input_tokens += usage.get("input_token_count") or 0
            output_tokens += usage.get("output_token_count") or 0
            problem = response_check() if response_check is not None else None
            if problem:
                if attempt:
                    raise OutputValidationFailed(f"Provider response incomplete after one retry ({problem}).")
                if retry_marker is not None:
                    retry_marker()
                record("agent.validation_retries", 1, {"agent": role}, kind="counter")
                continue
            if str(response.finish_reason) == "content_filter":
                raise InvalidModelOutput("Azure filtered the model response.")
            if str(response.finish_reason) == "length":
                if attempt:
                    raise OutputValidationFailed("Azure reached its response token limit after one retry.")
                if retry_marker is not None:
                    retry_marker()
                record("agent.validation_retries", 1, {"agent": role}, kind="counter")
                continue
            result = (schema.model_validate(response.value) if response.value is not None
                      else schema.model_validate_json(response.text))
        except (ChatClientException, ValidationError) as exc:
            invalid = exc.__cause__ if isinstance(exc, ChatClientException) else exc
            problem = response_check() if response_check is not None else None
            if problem:
                if attempt:
                    raise OutputValidationFailed(f"Provider response incomplete after one retry ({problem}).") from exc
                if retry_marker is not None:
                    retry_marker()
                record("agent.validation_retries", 1, {"agent": role}, kind="counter")
                continue
            if not isinstance(invalid, ValidationError):
                raise
            if attempt:
                codes = ", ".join(sorted({issue["type"] for issue in invalid.errors(
                    include_url=False, include_context=False, include_input=False)}))
                raise OutputValidationFailed(f"Structured output failed validation after one retry ({codes}).") from exc
            if retry_marker is not None:
                retry_marker()
            record("agent.validation_retries", 1, {"agent": role}, kind="counter")
        else:
            break
    data = result.model_dump(mode="json")
    if role == "A3" and not feedback_routing and context.scope.startswith("Calculation control correction for "):
        for claim in data["claims"]:
            detail = claim["detail"]
            detail["calculation"] = {"expressions": [], "inputs": [], "control": detail["calculation"]}
    if aliases:
        data = restore_evidence_ids(data, aliases)
    return InvocationResult(role=role, model=model, data=data,
                            input_tokens=input_tokens, output_tokens=output_tokens, source_reads=source_reads,
                            tool_calls=tool_calls,
                            structured_attempts=attempt + 1)
