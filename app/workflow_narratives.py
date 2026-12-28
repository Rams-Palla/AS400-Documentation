"""A3 prose attached to existing, immutable workflow steps."""
import re
from collections import defaultdict
from typing import Literal

from pydantic import BaseModel

from .store import digest, encode

NARRATIVE_SCOPE = "Author functional workflow narratives"
SCHEDULE = re.compile(r"\b(?:ad[ -]hoc|as scheduled|scheduled (?:execution|run|job)|(?:nightly|daily|weekly) or manual|runs (?:nightly|daily|weekly|on demand)|"
                      r"every (?:night|day|week|\d+ (?:hours?|minutes?))|\d{1,2}:\d{2}\s*(?:am|pm))\b", re.I)
WRITE = re.compile(r"\b(?:INSERT\s+INTO|UPDATE|DELETE\s+FROM|MERGE\s+INTO)\s+([\w.$@#/]+)", re.I)
SUBMIT = re.compile(r"^SBMJOB\b", re.I)
REJECTION_RECEIPT = re.compile(r"\breject(?:ion|ed) receipt\b", re.I)


class CitedText(BaseModel):
    text: str
    steps: list[int]


class Stage(CitedText):
    title: str
    entry: str
    outcome: str


class Prerequisite(CitedText):
    owner: Literal["local", "caller"]


class Outcome(CitedText):
    kind: Literal["success", "rejection", "failure", "alternative", "query result"]


class WorkflowNarrative(BaseModel):
    workflow: str
    trigger: str
    prerequisites: list[Prerequisite]
    stages: list[Stage]
    outcomes: list[Outcome]
    transactions: list[CitedText]


class NarrativeOutput(BaseModel):
    narratives: list[WorkflowNarrative]


NARRATIVE_INSTRUCTIONS = (
    "Author the functional workflow explanation for each supplied workflow. Describe what is done, why, "
    "when the stage is entered, its consequential inputs or effects, and what happens next under each applicable outcome. "
    "Group related steps into 2–7 meaningful business-oriented stages, except a one-step workflow may have one stage. "
    "Use the provided workflow ID and integer step numbers exactly. Cite all required step numbers across the stages, outcomes "
    "and transaction descriptions. Explicitly mention each material data write, including interface and downstream records. "
    "Name supplied rejection and failure codes in prose. Keep row selection separate from aggregation in independent SQL. "
    "Describe an SBMJOB dispatch as asynchronous submission to the configured queue, without inferring actual scheduling. "
    "Only assert runtime triggers if supported by source. Caller prerequisites must use the supplied caller context. "
    "For locally executed transaction controls, cover all required commit and rollback sites and the distinct paths producing them. "
    "For caller-owned work, explain that local success leaves final transaction completion with the caller. "
    "Separate conditional, alternative, and repeating paths. Be concise. Cite steps rather than restating raw expressions. "
    "Preserve the authoritative workflow and processing relationships; return prose with references only."
)


def numbered_steps(workflow):
    nodes = [node for node in workflow["graph"]["nodes"] if node["source"]]
    return dict(enumerate(sorted(nodes, key=lambda row: (row["source"]["line"], row["ordinal"], row["id"])), 1))


def narrative_facts(workflow):
    required, results, writes, controls, submissions, queries = set(), {}, {}, set(), set(), {}
    steps = numbered_steps(workflow)
    independent = any(edge["type"] == "independent query" for edge in workflow["graph"]["transitions"])
    for number, node in steps.items():
        text = node["statement"] or ""
        if code := node.get("result"):
            if code.upper() != "OK":
                results[number] = code
        if match := WRITE.search(text):
            writes[number] = match[1]
        if node["type"] in {"commit", "rollback"}:
            controls.add(number)
        if node.get("invocations"):
            required.add(number)
        if SUBMIT.match(text):
            submissions.add(number)
        if independent:
            queries[number] = "aggregate" if re.search(r"\bGROUP\s+BY\b", text, re.I) else "row selection"
    required.update(results.keys() | writes.keys() | controls | submissions | queries.keys())
    outgoing = defaultdict(list)
    nodes = {node["id"]: node for node in workflow["graph"]["nodes"]}
    for edge in workflow["graph"]["transitions"]:
        outgoing[edge["source"]].append(edge["target"])
    early_results = set()
    for number, code in results.items():
        cursor = steps[number]["id"]
        seen = set()
        while cursor not in seen and len(outgoing[cursor]) == 1:
            seen.add(cursor)
            cursor, = outgoing[cursor]
            if nodes[cursor]["type"] == "return":
                early_results.add(code)
                break
            if nodes[cursor]["type"] != "rollback":
                break
    return {"required": sorted(required), "results": results, "writes": writes, "transactions": sorted(controls),
            "submissions": sorted(submissions), "queries": queries, "early_results": sorted(early_results)}


def narrative_context(workflow, accepted, shared):
    steps = numbered_steps(workflow)
    numbers = {row["id"]: number for number, row in steps.items()}
    return {"workflow": workflow["id"], "title": workflow["title"], "member": workflow["path"],
            "purpose": workflow["purpose"], "trigger_candidate": workflow["triggers"], "outcome_candidate": workflow["outcome"],
            "limitations": workflow["limitations"], "dispatch_conditions": [row["condition"] for row in workflow["dispatch"]],
            "caller_prerequisites": [{"caller_member": row["caller_path"], "call_site_line": row["caller_line"],
                                       "target_member": row["target_path"], "role": row["relationship_role"],
                                       "condition": row.get("condition"), "condition_line": row.get("condition_line")}
                                     for row in workflow["prerequisites"]],
            "caller_transactions": [{"path": row["path"], "dispatch_line": row["line"],
                                      "context": shared.get(row["workflow"], [])}
                                    for row in workflow["transaction"]["caller"]],
            "accepted_context": accepted,
            "steps": [[number, node["source"]["line"], node["type"], node["statement"],
                       [item["target"].rsplit("/", 1)[-1] for item in node.get("invocations", [])]]
                      for number, node in steps.items()],
            "transitions": [[numbers.get(edge["source"], edge["source"] == workflow["graph"]["entry"] and "entry" or "exit"),
                             numbers.get(edge["target"], "exit"), edge["label"] or edge["type"]]
                            for edge in workflow["graph"]["transitions"]], "facts": narrative_facts(workflow)}


def asserted_outcome_text(text):
    """Ignore explicit exclusions when checking which result belongs to an outcome."""
    return re.sub(r"\b[A-Z][A-Z0-9_-]+\s+(?:is not|does not apply|does not occur)\b[^.]*\.?", "", text, flags=re.I)


def validate_narrative(workflow, narrative):
    steps = numbered_steps(workflow)
    facts = narrative_facts(workflow)
    sections = [*narrative["prerequisites"], *narrative["stages"], *narrative["outcomes"], *narrative["transactions"]]
    productive = [*narrative["stages"], *narrative["outcomes"], *narrative["transactions"]]
    texts = [narrative["trigger"], *(row["text"] for row in sections),
             *(row[key] for row in narrative["stages"] for key in ("title", "entry", "outcome"))]
    errors = []
    if not narrative["stages"] or (len(steps) >= 8 and len(narrative["stages"]) < 2):
        errors.append("The narrative does not group the workflow into functional stages.")
    statements = {(node["statement"] or "").strip().casefold() for node in steps.values()}
    if any(row["title"].strip().casefold() in statements for row in narrative["stages"]):
        errors.append("A stage title repeats a technical source statement.")
    if len(narrative["stages"]) > 7 or not narrative["outcomes"] or not all(text.strip() for text in texts):
        errors.append("Required functional descriptions are empty or fragmented.")
    caller_evidence = {(row["caller_path"], row["caller_line"]) for row in workflow["prerequisites"]}
    caller_evidence.update((row["caller"], row["line"]) for row in workflow["dispatch"])
    if any((not row["steps"] and not row.get("caller_sources")) or not set(row["steps"]) <= steps.keys()
           or any((ref["path"], ref["line"]) not in caller_evidence for ref in row.get("caller_sources", []))
           for row in sections):
        errors.append("A narrative reference is empty or outside this workflow.")
    coverage = {step for row in productive for step in row["steps"]}
    if missing := sorted(set(facts["required"]) - coverage):
        errors.append(f"Missing consequential step references: {missing}.")
    if not set(facts["transactions"]) <= {step for row in narrative["transactions"] for step in row["steps"]}:
        errors.append("Transaction prose does not cover all local commit and rollback statements.")
    tx = " ".join(row["text"] for row in narrative["transactions"]).casefold()
    if workflow["transaction"]["caller"] and not (re.search(r"\b(?:caller|calling|upstream)\b", tx)
            and re.search(r"commit|transaction completion|transaction finalization", tx)):
        errors.append("Caller-owned transaction completion is not stated.")
    if (not workflow["transaction"]["local"] and re.search(
            r"\b(?:this (?:operation|workflow|routine|program)|locally)\s+(?:then\s+)?(?:commits|rolls back)\b", tx)):
        errors.append("Transaction prose assigns local control without a local source statement.")
    if any(row["owner"] == "caller" for row in narrative["prerequisites"]) and not (
            workflow["dispatch"] or workflow["prerequisites"] or workflow["transaction"]["caller"]):
        errors.append("A caller prerequisite lacks supporting source evidence.")
    if any(SCHEDULE.search(text) for text in texts):
        errors.append("The narrative claims unverified run or schedule information.")
    if facts["submissions"]:
        if not any(re.search(r"asynchron|submit.*queue|queue.*job", text, re.I) for text in texts):
            errors.append("Job submission is not explained as queued or asynchronous.")
        if any(re.search(r"\b(?:synchronously (?:invokes|runs|calls)|waits for .{1,65}(?:to complete|to finish))\b", text, re.I)
               for text in texts):
            errors.append("The job submission narrative claims synchronous execution or completion.")
    searchable = " ".join(texts)
    if missing := sorted(set(facts["results"].values()) - {code for code in facts["results"].values()
                                                           if re.search(rf"\b{re.escape(code)}\b", searchable, re.I)}):
        errors.append(f"The narrative omits source result codes: {missing}.")
    for outcome in narrative["outcomes"]:
        text = asserted_outcome_text(outcome["text"])
        if REJECTION_RECEIPT.search(text):
            terminal = [code for code in facts["early_results"] if code.upper() != "SQLERROR" and
                        re.search(rf"\b{re.escape(code)}\b", text, re.I)]
            if terminal:
                errors.append(f"A rejection-receipt outcome groups terminal result codes with receipt creation: {terminal}.")
    if facts["queries"]:
        if missing := sorted(facts["queries"].keys() - {step for row in narrative["outcomes"] if row["kind"] == "query result"
                                                              and len(row["steps"]) == 1 for step in row["steps"]}):
            errors.append(f"Independent queries need separate result explanations: {missing}.")
        if re.search(r"\b(?:query|queries) (?:is|are) (?:executed|run) independently\b", searchable, re.I):
            errors.append("The source establishes separate query definitions, not how they are executed at runtime.")
    return errors


def prepare_narrative(workflow, narrative):
    """Discard optional uncited prerequisite remarks before validating publishable prose."""
    caller_support = workflow["dispatch"] or workflow["prerequisites"] or workflow["transaction"]["caller"]
    prerequisites = []
    for row in narrative["prerequisites"]:
        if not row["steps"] or (row["owner"] == "caller" and not caller_support):
            continue
        if row["owner"] == "caller":
            sources = {item["line"]: item["caller"] for item in workflow["dispatch"]}
            sources.update({item["caller_line"]: item["caller_path"] for item in workflow["prerequisites"]})
            external = [step for step in row["steps"] if step in sources]
            row = {**row, "steps": [step for step in row["steps"] if step not in external],
                   "caller_sources": [{"path": sources[line], "line": line} for line in dict.fromkeys(external)]}
        prerequisites.append(row)
    trigger = narrative["trigger"] or "The source shows this member's entry point. Runtime initiation is unverified."
    if narrative_facts(workflow)["queries"]:
        trigger = "The source defines independent queries. Runtime initiation is unverified."
    return {**narrative, "prerequisites": prerequisites, "trigger": trigger}


def bind_narrative(workflow, narrative):
    steps = numbered_steps(workflow)
    bound = {**narrative, "graph_sha256": digest(encode(workflow["graph"]))}
    for key in ("prerequisites", "stages", "outcomes", "transactions"):
        bound[key] = [{**row, "steps": [steps[number]["id"] for number in dict.fromkeys(row["steps"])]}
                      for row in narrative[key]]
    return bound


def unbind_narrative(workflow, narrative):
    numbers = {step["id"]: number for number, step in numbered_steps(workflow).items()}
    return {key: ([{**item, "steps": [numbers[ident] for ident in item["steps"]]} for item in value]
                  if key in {"stages", "prerequisites", "outcomes", "transactions"} else value)
            for key, value in narrative.items() if key != "graph_sha256"}


def narrative_contexts(document, feedback, selected, existing):
    from .agents import AgentContext

    workflows = document["functional_workflows"]
    claims = {row["id"]: row for section in document["sections"] for row in section["claims"]}
    shared = {row["id"]: [f'{node["source"]["line"]}: {node["statement"]}' for node in row["graph"]["nodes"]
                          if node["source"] and (node["type"] in {"decision", "commit", "rollback"} or node.get("result"))]
              for row in workflows if row["graph"] and not row["operation"]}
    batch = []
    for row in workflows:
        if not row["graph"] or (selected and row["title"] not in selected) or (not selected and row["id"] in existing):
            continue
        related = [claims[ident] for ident in row["findings"] if ident in claims]
        accepted = [{"purpose": (item.get("detail") or {}).get("purpose"), "finding": item["text"][:250]}
                    for item in sorted(related, key=lambda item: (item["section"] != "programs", item["id"]))[:4]]
        packet = narrative_context(row, accepted, shared)
        if selected:
            yield AgentContext(scope=NARRATIVE_SCOPE, evidence=[], claims=[], sections=[], feedback=feedback,
                               static_hints=[packet])
            continue
        if batch and (len(batch) >= 4 or len(encode([*batch, packet])) > 22000):
            yield AgentContext(scope=NARRATIVE_SCOPE, evidence=[], claims=[], sections=[], feedback=feedback, static_hints=batch)
            batch = []
        batch.append(packet)
    if batch:
        yield AgentContext(scope=NARRATIVE_SCOPE, evidence=[], claims=[], sections=[], feedback=feedback, static_hints=batch)
