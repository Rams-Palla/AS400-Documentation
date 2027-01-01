import json
import time
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from datetime import datetime, timezone
from .agent_validation import USABLE
from .store import data_size, source_data, download_scope
from uuid import uuid4

from .agents import local_review, run_agent
from .assembly import assemble, package
from .config import AGENT_RUNTIME, MODE, ROOT
from .direct import DirectModelError, direct_settings
from .discovery import unpack
from .progress import phase_log, report
from .review import approval_ready, feedback_item, feedback_text
from .rework import recommend
from .source_evidence import SourceEvidence
from .store import Conflict, digest, encode, verify_blob
from .telemetry import record

PHASES = ["ingestion", "discovery", "analysis", "documentation", "evidence", "assembly", "publication"]
DEFAULT_GATES = ["assembly"]
MAX_ATTEMPTS = 3


def timestamp():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def event(run, action, actor="system", **detail):
    run["history"].append({"time": timestamp(), "action": action, "actor": actor, **detail})


def new_project(name, description, actor):
    return {"id": uuid4().hex, "name": name, "description": description, "created": timestamp(),
            "created_by": actor, "source": None, "runs": [], "releases": []}


def current(project):
    return project["runs"][-1] if project["runs"] else None


def by_run(project, run_id):
    return next(run for run in project["runs"] if run["id"] == run_id)


def add_source(store, project_id, file_name, data, origin, actor):
    project = store.get(project_id)
    if current(project) and current(project)["status"] not in {"published", "cancelled", "failed"}:
        raise Conflict("Finish or cancel the current run before replacing its source.")
    contents = unpack(data, validate_only=True)
    sha = digest(data)
    key = f"{project_id}/sources/{sha}.zip"
    store.put(key, data)
    verify_blob(store, key, sha)
    source = {"ingestion_id": uuid4().hex, "name": file_name, "key": key, "sha256": sha, "origin": origin, "bytes": data_size(data),
              "files": len(contents), "uploaded": timestamp(), "uploaded_by": actor}
    def apply(p):
        if current(p) and current(p)["status"] not in {"published", "cancelled", "failed"}:
            raise Conflict("Run state changed. Finish or cancel it before replacing source.")
        p["source"] = source
    return store.edit(project_id, apply)


def add_run(store, project_id, gates, actor, source_sha=None, allow_partial=False, *, expected_source=None,
            reviewed_material=None):
    gates = list(dict.fromkeys([*gates, *DEFAULT_GATES]))
    model_config = {"direct_model": direct_settings()} if MODE == "local" and AGENT_RUNTIME == "direct" else {}
    def change(p):
        if not p["source"]:
            raise Conflict("Add an approved source archive first.")
        if ((source_sha is not None and source_sha != p["source"]["sha256"])
                or (expected_source is not None and expected_source["sha256"] != p["source"]["sha256"])):
            raise Conflict("The source snapshot changed before the run was created. Retry using the intended source.")
        if expected_source is not None and expected_source != p["source"]:
            raise Conflict("The source record was superseded before the run was created. Retry using the intended source.")
        if reviewed_material and reviewed_material.get("source_sha256") != p["source"]["sha256"]:
            raise Conflict("Reviewed material belongs to a different source snapshot.")
        if current(p) and current(p)["status"] not in {"published", "cancelled", "failed", "dispatch_failed"}:
            raise Conflict("An execution is already active.")
        run = {"id": uuid4().hex, "created": timestamp(), "finished": None, "status": "queued",
               "phase": 0, "revision": 1, "attempt": 0, "source": p["source"], "gates": gates,
               "allow_partial": allow_partial, "artifacts": {}, "versions": [], "approvals": {}, "history": [], "feedback": {},
               "error": None, "quality": {}, "dispatch": "pending", "agent_runtime": AGENT_RUNTIME,
               "analysis_input": "source-v1" if AGENT_RUNTIME == "direct" else "facts-v1", **model_config}
        if reviewed_material:
            run["reviewed_material"] = {**reviewed_material, "imported_by": actor,
                                        "imported_at": timestamp(), "revision": 1}
        event(run, "run_started", actor)
        p["runs"].append(run)
    return store.edit(project_id, change)


def set_dispatch(store, project_id, run_id, outcome):
    def change(p):
        run = by_run(p, run_id)
        run["dispatch"] = outcome
        if outcome == "failed" and run["status"] == "queued":
            run["status"] = "dispatch_failed"
        if outcome == "sent" and run["status"] == "dispatch_failed":
            run["status"] = "queued"
    return store.edit(project_id, change)


def run_agent_runtime(run):
    return run.get("agent_runtime", "foundry" if run.get("hosted_release") else "deterministic")


def check_run_runtime(run):
    expected = run_agent_runtime(run)
    if expected == "foundry":
        raise Conflict("This historical Hosted Agent run is available for inspection and export. Start a new direct run to reprocess it.")
    if expected != AGENT_RUNTIME:
        raise Conflict(f"This run uses AGENT_RUNTIME={expected}. Restore that setting or start a new run.")
    if expected == "direct" and (previous := run.get("direct_model")):
        current_model = direct_settings()
        if any(previous.get(key) != value for key, value in current_model.items()):
            raise Conflict("Restore the run's Azure model endpoint and deployments or start a new run.")


def start_step(store, project_id, run_id):
    def change(p):
        run = by_run(p, run_id)
        if current(p)["id"] != run_id or run["status"] != "queued":
            return
        check_run_runtime(run)
        if AGENT_RUNTIME == "direct" and "direct_model" not in run:
            run["direct_model"] = direct_settings()
        run["status"] = "running"
        run["error"] = None
        run["attempt"] += 1
        event(run, "phase_started", phase=PHASES[run["phase"]], attempt=run["attempt"],
              revision=run["revision"], stage=run.get("assembly_stage"))
    p = store.edit(project_id, change)
    run = by_run(p, run_id)
    if current(p)["id"] == run_id and run["status"] == "running":
        return {"project_id": project_id, "run_id": run_id, "phase": PHASES[run["phase"]],
                "revision": run["revision"], "attempt": run["attempt"],
                **({"stage": run["assembly_stage"]} if PHASES[run["phase"]] == "assembly" and run.get("assembly_stage") else {})}
    return None


def read_json(store, key):
    return json.loads(store.read(key))


def phase_key(task):
    key = f'{task["project_id"]}/{task["run_id"]}/v{task["revision"]}/{task["phase"]}/{task["attempt"]}'
    return key + (f'/{task["stage"]}' if task.get("stage") else "")


def phase_activity_key(task, event, agent=None):
    role = agent or "phase"
    return f'{phase_key(task)}/activity/{role}/{event}.json'


def write_phase_activity(store, task, event, *, agent=None, **detail):
    value = {"schema": "phase-activity/v1", "event": event, "time": timestamp(),
             "project_id": task["project_id"], "run_id": task["run_id"], "phase": task["phase"],
             "revision": task["revision"], "attempt": task["attempt"], "stage": task.get("stage"),
             "agent": agent, **detail}
    key = phase_activity_key(task, event, agent)
    store.put(key, encode(value))
    return key


def get_input(store, run, phase):
    return read_json(store, run["artifacts"][phase]["key"])


def get_discovery_input(store, project_id, run):
    from .reviewed_material import effective_discovery

    return effective_discovery(store, project_id, run, get_input(store, run, "discovery"))


def pipeline_code_signature():
    """Fingerprint production code and versioned prompts without reading secrets."""
    paths = sorted([*(ROOT / "app").rglob("*.py"), ROOT / "requirements.txt",
                    *(path for path in (ROOT / "blueprints").rglob("*") if path.is_file())],
                   key=lambda path: path.relative_to(ROOT).as_posix())
    return digest(encode([(path.relative_to(ROOT).as_posix(), digest(path.read_bytes())) for path in paths]))


def phase_checkpoint_key(project, run, task, agent, discovery, sources, feedback, *, prior=None, section=None):
    from .config import BATCH_BYTES
    model = run.get("direct_model") if run_agent_runtime(run) == "direct" else None
    if run_agent_runtime(run) == "direct" and model is None:
        model = direct_settings()
    cached_prior = ([{key: value for key, value in row.items() if key != "metrics"} for row in prior]
                    if isinstance(prior, list) else prior)
    identity = ["agent-phase-checkpoint-v2", BATCH_BYTES, task["phase"], agent, run["source"]["sha256"],
                digest(encode({k: v for k, v in discovery.items() if k != "source_changes"})), sources.policy_signature if sources else None,
                run_agent_runtime(run), MODE, run.get("analysis_input"), model,
                pipeline_code_signature(), feedback, project["name"], section,
                digest(encode(cached_prior)) if cached_prior is not None else None,
                run.get("validation_profile", "existing")]
    return f'{project["id"]}/phase-cache/agent-v1/{digest(encode(identity))}.json'


def run_cached_agent(store, key, run, agent, produce):
    """Reuse the whole safe agent result when all model and processing inputs match."""
    if store.exists(key):
        checkpoint = read_json(store, key)
        if checkpoint.get("fingerprint") != key.rsplit("/", 1)[-1][:-5]:
            raise ValueError("Agent checkpoint fingerprint does not match its storage key.")
        result = checkpoint["result"]
        if checkpoint.get("checksum") != digest(encode(result)):
            raise Conflict("Agent checkpoint checksum mismatch.")
        metrics = dict(result.get("metrics", {}))
        avoided = int(metrics.get("requests", 0))
        metrics.update(requests=0, input_tokens=0, output_tokens=0, estimated_cost=0,
                       completed_invocation_attempts=0, phase_checkpoint_reused=True,
                       phase_checkpoint_hits=1, checkpoint_model_requests_avoided=avoided,
                       checkpoint_origin_run_id=checkpoint.get("run_id"),
                       checkpoint_origin_revision=checkpoint.get("revision"))
        result["metrics"] = metrics
        report("checkpoint_reused", agent=agent, requests_avoided=avoided)
        return result
    report("agent_started", agent=agent)
    result = produce()
    if result.get("metrics", {}).get("validation", {}).get("status") == "FAILED":
        return result
    checkpoint = {"checksum": digest(encode(result)), "fingerprint": key.rsplit("/", 1)[-1][:-5], "run_id": run["id"],
                  "revision": run["revision"], "result": result}
    store.put(key, encode(checkpoint))
    report("agent_completed", agent=agent)
    result["metrics"] = {**result.get("metrics", {}), "phase_checkpoint_reused": False,
                          "phase_checkpoint_hits": 0, "checkpoint_model_requests_avoided": 0}
    return result


def execute(store, task, agent=None):
    try:
        with download_scope(store, task["run_id"]):
            return _execute(store, task, agent)
    except Exception as exc:
        try:
            write_phase_activity(store, task, "failed", agent=agent, error=error_code(exc))
        except Exception:
            pass
        raise


def _execute(store, task, agent=None):
    phase = task["phase"]
    base = phase_key(task)
    output_key = base + (f"/{agent}.json" if agent else "/result.json")
    if store.exists(output_key):
        stored = read_json(store, output_key)
        stored.pop("result", None)
        return stored
    project = store.get(task["project_id"])
    run = by_run(project, task["run_id"])
    if phase in {"analysis", "documentation", "evidence"}:
        check_run_runtime(run)
    discovery = None
    sources = None
    source_cache_metrics = None
    if phase in {"documentation", "evidence", "assembly", "analysis"}:
        discovery = get_discovery_input(store, task["project_id"], run)
        if run.get("analysis_input") == "source-v1" and (phase != "analysis" or agent):
            from .source_cache import load_source_evidence
            sources, source_cache_metrics = load_source_evidence(store, task["project_id"], run["source"], discovery)
    input_refs = {name: item["key"] for name, item in run.get("artifacts", {}).items()}
    input_refs["source_snapshot"] = run["source"]["key"]
    if source_cache_metrics and source_cache_metrics.get("index_key"):
        input_refs["decoded_source_cache"] = source_cache_metrics["index_key"]
    write_phase_activity(store, task, "started", agent=agent, input_refs=input_refs,
                         source_sha256=run["source"]["sha256"], runtime=run_agent_runtime(run))
    started = time.monotonic()
    cache = (store, f'{task["project_id"]}/analysis-cache')
    feedback = "\n".join(text for phase_name, text in run["feedback"].items()
                         if PHASES.index(phase_name) <= PHASES.index(phase))
    runtime = {}
    quality = {}
    bundle = None
    if phase == "ingestion":
        contents = unpack(source_data(store, run["source"]["key"]), validate_only=True)
        result = {"source": run["source"], "validated_files": len(contents)}
    elif phase == "discovery":
        from .source_cache import ensure_source_cache, load_discovery
        from .repository_manifest import build_manifest, dependency_graph
        result, archive, discovery_cache = load_discovery(store, task["project_id"], run["source"])
        source_cache = ensure_source_cache(store, task["project_id"], run["source"], result, archive)
        result["repository_manifest"] = build_manifest(result, archive if archive is not None else source_data(store, run["source"]["key"]))
        result["dependency_graph"] = dependency_graph(result)
        from .reviewed_material import effective_discovery
        reviewed_view = effective_discovery(store, task["project_id"], run, result)
        from .repository_manifest import source_changes
        previous = next((item for item in reversed(project["runs"]) if item["id"] != run["id"]
                         and "discovery" in item.get("artifacts", {})), None)
        if previous:
            old = get_input(store, previous, "discovery")
            if "analysis" in previous["artifacts"]:
                old["dependency_graph"] = get_input(store, previous, "analysis").get("dependency_graph", {})
            if all("symbol" in edge for edge in old.get("dependency_graph", {}).get("edges", [])):
                result["source_changes"] = source_changes(old, result)
                store.put(base + "/source-changes.json", encode(result["source_changes"]))
        manifest_key = base + "/repository-manifest.json"
        graph_key = base + "/dependency-graph.json"
        store.put(manifest_key, encode(result["repository_manifest"]))
        store.put(graph_key, encode(result["dependency_graph"]))
        runtime = {"discovery_checkpoint": discovery_cache, "source_file_cache": source_cache,
                   "repository_manifest_ref": manifest_key, "dependency_graph_ref": graph_key,
                   "material_review_ref": reviewed_view.get("material_review")}
        record("discovery.files", len(result["inventory"]))
    elif phase == "analysis" and agent and agent in run.get("promoted", {}):
        from .agent_validation import validate_agent_output
        ref = run["promoted"][agent]
        result = read_json(store, ref)
        validation = validate_agent_output(agent, result, discovery, sources)
        if validation["status"] not in USABLE:
            raise Conflict("Promoted output failed revalidation.")
        runtime = result["metrics"] = {**result["metrics"], "validation": validation,
            "promoted_from": ref, "requests": 0, "input_tokens": 0, "output_tokens": 0, "estimated_cost": 0}
    elif phase == "analysis" and agent:
        checkpoint_key = phase_checkpoint_key(project, run, task, agent, discovery, sources, feedback)
        result = run_cached_agent(store, checkpoint_key, run, agent,
                                  lambda: run_agent(agent, discovery, [], feedback, cache, sources))
        if source_cache_metrics:
            result["metrics"]["source_file_cache"] = source_cache_metrics
        runtime = result["metrics"]
    elif phase == "analysis":
        result = {name: read_json(store, base + f"/{name}-data.json")
                  for name in ("A1", "A2")}
        from .repository_manifest import with_processing
        from .repository_manifest import dependency_graph
        result["dependency_graph"] = dependency_graph(discovery, result)
        result["repository_manifest"] = with_processing(discovery.get("repository_manifest", {}), result)
        store.put(base + "/dependency-graph.json", encode(result["dependency_graph"]))
        manifest_key = base + "/repository-manifest.json"
        store.put(manifest_key, encode(result["repository_manifest"]))
        from .agent_validation import completeness_gate
        result["completeness_gate"] = completeness_gate(discovery, result,
                                                          result["repository_manifest"])
        runtime = {name: result[name]["metrics"] for name in ("A1", "A2")}
        runtime["completeness_gate"] = result["completeness_gate"]
        runtime["repository_manifest_ref"] = manifest_key
        runtime["incremental"] = {"changes": discovery.get("source_changes"), "roles": {
            role: {field: result[role]["metrics"].get(field, 0) for field in
                   ("component_cache_hits", "requests", "phase_checkpoint_hits", "checkpoint_model_requests_avoided")}
            for role in ("A1", "A2")}}
    elif phase in {"documentation", "evidence"}:
        if phase == "documentation":
            prior = get_input(store, run, "analysis")
            discovery["dependency_graph"] = prior.get("dependency_graph", discovery.get("dependency_graph"))
            gate = prior.get("completeness_gate")
            if gate and gate["status"] == "INCOMPLETE" and not run.get("allow_partial"):
                raise Conflict("Missing analyst batches. Retry analysis or request a partial draft.")
            if discovery.get("repository_manifest") and not gate:
                raise Conflict("Missing pre-A3 report. Rerun analysis.")
            if gate and gate.get("status") == "BLOCKED":
                raise Conflict("Pre-A3 completeness gate is BLOCKED: " + "; ".join(gate.get("blockers", [])))
            selected = run.get("documentation_rework")
            preceding = read_json(store, selected["key"]) if selected else None
            limitation = []
            if gate and gate.get("status") != "COMPLETE":
                limitation = ["Pre-A3 completeness status: " + gate["status"] +
                              ". Review the persisted completeness report; structural checks do not certify semantic completeness."]
            inputs = [{**prior[role], "gaps": list(dict.fromkeys([*prior[role].get("gaps", []), *limitation]))}
                      for role in ("A1", "A2")]
            reconciled = prior.get("dependency_graph", {}).get("reconciled_dependencies", {})
            inputs = [{**item, "dependencies": reconciled.get(role, item.get("dependencies", []))}
                      for role, item in zip(("A1", "A2"), inputs)]
            if sources is not None and selected and selected["section"] in {"overview", "architecture"}:
                inputs.insert(0, {"claims": [row for row in preceding["claims"] if row["section"] != selected["section"]
                                              and row.get("origin") != "dependency index"], "gaps": []})
            material = bool(selected and selected["section"] == "material-gaps")
            calculations = bool(selected and selected["section"] == "calculation-gaps")
            operations = bool(selected and selected["section"] == "operation-ownership")
            narratives = bool(selected and selected["section"] == "workflow-narratives")
            if "A3" in run.get("promoted", {}):
                ref = run["promoted"]["A3"]
                result = read_json(store, ref)
                result["metrics"].update(promoted_from=ref, requests=0, input_tokens=0, output_tokens=0, estimated_cost=0)
            elif narratives:
                from .agents import refine_workflow_narratives
                result = refine_workflow_narratives(preceding, read_json(store, selected["assembly_key"]), feedback, cache, sources)
            elif operations:
                from .agents import refine_operations
                result = refine_operations(discovery, preceding, feedback, cache, sources, project["name"], inputs)
            elif calculations:
                from .agents import refine_calculations
                result = refine_calculations(discovery, preceding, feedback, cache, sources)
            elif material:
                from .agents import refine_material_documentation
                preserved = read_json(store, selected["preservation_key"]) if selected.get("preservation_key") else None
                result = refine_material_documentation(discovery, preceding, feedback, cache, sources,
                                                       run["revision"], preserved)
            else:
                selected_section = selected["section"] if selected else None
                checkpoint_key = phase_checkpoint_key(project, run, task, "A3", discovery, sources, feedback,
                                                      prior=inputs, section=selected_section)
                result = run_cached_agent(
                    store, checkpoint_key, run, "A3",
                    lambda: run_agent("A3", discovery, inputs, feedback, cache, sources,
                                      section=selected_section, application_scope=project["name"]))
                if source_cache_metrics:
                    result["metrics"]["source_file_cache"] = source_cache_metrics
            if selected and not (material or calculations or operations or narratives):
                fresh_claims = result["claims"]
                ids = {entry["id"]: f'R{run["revision"]}-{entry["id"]}' for entry in fresh_claims}
                result["claims"] = [
                    *(entry for entry in preceding["claims"] if entry["section"] != selected["section"]),
                    *({**entry, "id": ids[entry["id"]]} for entry in fresh_claims),
                ]
                result["gaps"] = list(dict.fromkeys([*preceding["gaps"], *result["gaps"]]))
                if selected["section"] == "dependencies":
                    result["source_edges"] = [{**edge, "claim_id": ids[edge["claim_id"]]}
                                              for edge in result.get("source_edges", [])]
                elif "source_edges" in preceding:
                    result["source_edges"] = preceding["source_edges"]
                for retained in ("canonical_operations", "calculation_documentation", "calculation_gaps", "workflow_narratives"):
                    if retained in preceding:
                        result[retained] = preceding[retained]
            from .agent_validation import validate_agent_output
            validation = validate_agent_output("A3", result, discovery, sources, inputs)
            result.setdefault("metrics", {})["validation"] = validation
            if limitation:
                result["gaps"] = list(dict.fromkeys([*result["gaps"], *limitation]))
            if validation["status"] == "FAILED":
                raise Conflict("A3 output failed deterministic source-reference validation.")
        else:
            draft = get_input(store, run, "documentation")
            result = local_review(discovery, draft, sources)
            result["method"] = "deterministic citation validation"
            result["metrics"] = {"runtime": result["method"], "requests": 0, "input_tokens": 0, "output_tokens": 0}
        runtime = result["metrics"]
    elif phase == "assembly":
        snapshot = sources or SourceEvidence(source_data(store, run["source"]["key"]), discovery)
        if run.get("dox_approval"):
            staged = run["artifacts"].get("assembly")
            approval = run["dox_approval"]
            if not staged or not approval.get("key"):
                raise Conflict("The reviewed Doxygen source or its prepared documentation artifact is missing.")
            result = read_json(store, staged["key"])
            approved_dox = store.read(approval["key"])
            if digest(approved_dox) != approval.get("sha256"):
                raise Conflict("The approved Doxygen source hash no longer matches the stored review.")
            from .config import DATA
            from .staging_lifecycle import staging
            bundle = base + "/documentation.zip"
            with staging(DATA) as (folder, bind):
                bind(run["id"])
                rendered = package(result, snapshot, approved_dox=approved_dox, output=folder / "release.zip")
                bundle_sha = digest(rendered)
                store.put(bundle, rendered)
            quality = result["quality"]
            runtime = {"bundle_sha256": bundle_sha, "dox_review": {"approved_sha256": approval["sha256"],
                                      "approved_by": approval["actor"], "doxygen_executed": True}}
            for metric, value in (("documentation.coverage", quality["coverage_percent"]),
                                  ("documentation.traceability", quality["verified_citations_percent"]),
                                  ("documentation.retention", quality["quality_score"])):
                if value is not None:
                    record(metric, value, unit="%")
        else:
            analysis = get_input(store, run, "analysis")
            from .repository_manifest import dependency_graph, with_processing
            from .agent_validation import completeness_gate
            if discovery.get("repository_manifest"):
                analysis["dependency_graph"] = dependency_graph(discovery, analysis)
                analysis["repository_manifest"] = with_processing(discovery["repository_manifest"], analysis)
                analysis["completeness_gate"] = completeness_gate(discovery, analysis, analysis["repository_manifest"])
                if analysis["completeness_gate"]["status"] == "BLOCKED":
                    raise Conflict("Current relationship or validation conflicts block assembly.")
            provenance = {"run_id": run["id"], "revision": run["revision"], "source_name": run["source"]["name"],
                          "snapshot_files": run["source"]["files"], "runtime": run_agent_runtime(run),
                          "source_uploaded": run["source"]["uploaded"], "sme_status": "pending"}
            author = get_input(store, run, "documentation")
            evidence = get_input(store, run, "evidence")
            selected = run.get("documentation_rework", {})
            previous = None
            if sources is not None and selected.get("section") in {"material-gaps", "calculation-gaps", "operation-ownership", "workflow-narratives"} and selected.get("preservation_key"):
                from .semantic_recovery import carry_previous
                previous = read_json(store, selected["preservation_key"])
                restored, recovery = carry_previous(author["claims"], previous, sources)
                if restored:
                    author = {**author, "claims": [*author["claims"], *restored]}
                    evidence = local_review(discovery, author, sources)
                provenance["historical_citation_recovery"] = recovery
            result = assemble(project, discovery, author, evidence, sources, snapshot, provenance=provenance, analysis=analysis,
                              previous=previous)
            if analysis.get("completeness_gate"):
                readiness = dict(analysis["completeness_gate"])
                readiness["A3"] = author.get("metrics", {}).get("validation", {})
                if readiness["A3"].get("status") not in USABLE:
                    raise Conflict("A3 validation required.")
                if readiness["A3"]["status"] == "INCOMPLETE":
                    readiness["publication_readiness"] = "PARTIAL_ONLY"
                result["quality"]["repository_completeness"] = readiness
            result["quality"]["evidence_validation"] = run["artifacts"]["evidence"]["runtime"]
            result["quality"]["validation_profile"] = run.get("validation_profile", "existing")
            if run_agent_runtime(run) == "direct":
                provenance = {**{role: run["artifacts"]["analysis"]["runtime"][role] for role in ("A1", "A2")},
                              "A3": run["artifacts"]["documentation"]["runtime"]}
                result["quality"]["model_execution"] = {"runtime": "direct", "roles": provenance,
                    "provider": "Azure OpenAI", "orchestration": MODE, "engine": "Microsoft Agent Framework",
                    "deterministic_stages": ["ingestion", "discovery", "citation validation", "assembly", "publication"],
                    "targeted_reanalysis": provenance["A3"].get("targeted_reanalysis", {}),
                    "independent_semantic_validation": "not validated",
                    "usage_scope": "Provider-reported tokens from returned responses; failed transport and SDK retry usage may be unavailable."}
            prepared = package(result, snapshot, prepare_only=True)
            dox_key = base + "/documentation.dox"
            store.put(dox_key, prepared["dox_bytes"])
            runtime = {"dox_review": {"key": dox_key, "sha256": prepared["dox_sha256"],
                                      "path": prepared["dox_path"], "relative_path": prepared["dox_relative_path"],
                                      "bytes": len(prepared["dox_bytes"]), "doxygen_executed": False}}
            quality = result["quality"]
    elif phase == "publication":
        draft = run["artifacts"]["assembly"]
        approval = run["approvals"].get("assembly")
        if not approval or approval["key"] != draft["key"]:
            raise Conflict("Current documentation version requires SME approval.")
        gate = run["quality"].get("repository_completeness", {})
        if (gate.get("publication_readiness") not in {"READY_WITH_LIMITATIONS", "PARTIAL_ONLY"}
                or gate.get("A3", {}).get("status") not in USABLE or
                gate["publication_readiness"] == "PARTIAL_ONLY" and not approval.get("accepted_partial")):
            raise Conflict("Missing readiness assessment or partial approval.")
        archive = source_data(store, draft["bundle"], draft.get("runtime", {}).get("bundle_sha256"))
        key = f'{task["project_id"]}/releases/{task["run_id"]}-v{draft["revision"]}.zip'
        store.put(key, archive)
        result = {"id": f'{task["run_id"]}-v{draft["revision"]}', "label": f'Version {draft["revision"]}',
                  "bundle": key, "sha256": digest(archive), "approved_by": approval["actor"],
                  "accepted_partial": approval.get("accepted_partial", False), "approved_at": approval["time"], "published_at": timestamp(), "quality": run["quality"]}
    else:
        raise ValueError("Unknown workflow phase.")
    data_key = base + (f"/{agent}-data.json" if agent else "/artifact.json")
    store.put(data_key, encode(result))
    output = {"key": data_key, "bundle": bundle, "runtime": runtime, "quality": quality,
              "duration_ms": round((time.monotonic() - started) * 1000)}
    if phase == "publication":
        output["release"] = result
    store.put(output_key, encode(output))
    metrics_rows = runtime if isinstance(runtime, dict) else {}
    if "agent" in metrics_rows:
        metrics_rows = {metrics_rows["agent"]: metrics_rows}
    metrics_summary = {name: {key: item[key] for key in
                              ("model", "requests", "cache_hits", "input_tokens", "output_tokens",
                               "tool_invocations", "tool_call_details", "source_tool_reads", "execution_events")
                              if key in item}
                       for name, item in metrics_rows.items() if isinstance(item, dict)}
    write_phase_activity(store, task, "completed", agent=agent,
                         output_artifact_ref=data_key, output_envelope_ref=output_key,
                         bundle_ref=bundle, metrics_summary=metrics_summary)
    return read_json(store, output_key)


def execution_trace(store, project, run_id=None):
    run = by_run(project, run_id) if run_id else current(project)
    if not run:
        raise Conflict("This project has no workflow run.")
    phases = []
    for history in run["history"]:
        if history.get("action") != "phase_started":
            continue
        phase = history["phase"]
        task = {"project_id": project["id"], "run_id": run["id"], "phase": phase,
                "revision": history["revision"], "attempt": history["attempt"], "stage": history.get("stage")}
        roles = ("A1", "A2", None) if phase == "analysis" else (None,)
        activities = []
        for role in roles:
            records = []
            for name in ("started", "completed", "failed"):
                key = phase_activity_key(task, name, role)
                if store.exists(key):
                    records.append(read_json(store, key))
            for record in records:
                if record.get("event") != "completed" or not record.get("output_artifact_ref"):
                    continue
                artifact_key = record["output_artifact_ref"]
                artifact = read_json(store, artifact_key)
                if isinstance(artifact, dict) and isinstance(artifact.get("metrics"), dict):
                    metrics = artifact["metrics"]
                    record.update(validation=metrics.get("validation"), duration_ms=metrics.get("duration_ms"),
                                  retries=metrics.get("validation_retries", 0),
                                  source_processing=metrics.get("source_processing", {}).get("summary"),
                                  checkpoint_reused=metrics.get("phase_checkpoint_reused", False))
                    record["agent_execution_events"] = artifact["metrics"].get("execution_events", [])
                    record["tool_invocations"] = artifact["metrics"].get("tool_call_details", [])
            if records:
                activities.extend(records)
        phases.append({"phase": phase, "revision": history["revision"],
                       "attempt": history["attempt"], "activities": activities})
    agent_reruns = []
    for item in run.get("agent_reruns", []):
        value = dict(item)
        if value.get("artifact_ref") and store.exists(value["artifact_ref"]):
            artifact = read_json(store, value["artifact_ref"])
            value["validation"] = artifact.get("metrics", {}).get("validation")
            value["metrics"] = {key: artifact.get("metrics", {}).get(key) for key in
                                 ("requests", "input_tokens", "output_tokens", "cache_hits", "duration_ms",
                                  "completed_invocation_attempts", "failed_invocations", "split_batches",
                                  "validation_retries", "tool_invocations")
                                 if key in artifact.get("metrics", {})}
        agent_reruns.append(value)
    return {"schema": "execution-trace/v1", "project_id": project["id"], "run_id": run["id"],
            "source_sha256": run["source"]["sha256"], "phases": phases,
            "independent_agent_runs": agent_reruns,
            "stale_independent_runs": [row["id"] for row in agent_reruns if row["status"] == "RUNNING"
                and (datetime.now(timezone.utc) - datetime.fromisoformat(row["started"])).total_seconds() > 14400],
            "privacy": "Structured execution metadata and evidence references only; no prompts, source text, or private reasoning."}


def run_agent_independently(store, project_id, agent, reason, actor):
    with download_scope(store, project_id):
        return _independent(store, project_id, agent, reason, actor)


def _independent(store, project_id, agent, reason, actor):
    """Run one registered agent against a completed discovery snapshot without advancing workflow state."""
    if agent not in {"A1", "A2", "A3"}:
        raise Conflict("Select one of the existing agents: A1, A2, or A3.")
    if not reason.strip():
        raise Conflict("Provide a reason for the independent agent run.")
    project = store.get(project_id)
    run = current(project)
    if not run or not run.get("artifacts", {}).get("discovery"):
        raise Conflict("Independent agent execution requires a completed discovery artifact.")
    if run["status"] in {"running", "queued", "dispatch_failed"}:
        raise Conflict("Wait for the active workflow phase before starting an independent agent run.")
    check_run_runtime(run)
    discovery = get_discovery_input(store, project_id, run)
    prior = []
    overrides = {}
    if agent == "A3":
        analysis_artifact = run.get("artifacts", {}).get("analysis")
        if not analysis_artifact:
            raise Conflict("A3 requires completed A1 and A2 outputs from this source revision.")
        analysis = read_json(store, analysis_artifact["key"])
        for event in run.get("agent_reruns", []):
            if (event["agent"] in {"A1", "A2"} and event["status"] == "SUCCEEDED"
                    and event.get("revision") == run.get("revision")
                    and event["source_sha256"] == run["source"]["sha256"]):
                overrides[event["agent"]] = event["artifact_ref"]
        if overrides or discovery.get("repository_manifest", {}).get("summary"):
            from .agent_validation import completeness_gate
            from .repository_manifest import dependency_graph
            analysis.update({key: read_json(store, ref) for key, ref in overrides.items()})
            analysis["dependency_graph"] = dependency_graph(discovery, analysis)
            analysis["completeness_gate"] = completeness_gate(discovery, analysis)
        if analysis.get("completeness_gate", {}).get("status") == "BLOCKED":
            raise Conflict("A3 cannot run because the persisted pre-A3 completeness gate is BLOCKED.")
        reconciled = analysis.get("dependency_graph", {}).get("reconciled_dependencies", {})
        prior = [{**analysis.get(role, {}), "dependencies": reconciled.get(
            role, analysis.get(role, {}).get("dependencies", []))} for role in ("A1", "A2")]
        if any(item.get("metrics", {}).get("validation", {}).get("status") not in USABLE for item in prior):
            raise Conflict("A3 requires A1 and A2 outputs with persisted passing structural validation.")
        gate_status = analysis.get("completeness_gate", {}).get("status")
        if gate_status and gate_status != "COMPLETE":
            notice = f"Pre-A3 completeness status: {gate_status}. Structural checks do not certify semantic completeness."
            prior = [{**item, "gaps": list(dict.fromkeys([*item.get("gaps", []), notice]))} for item in prior]
    sources = None
    cache_metrics = None
    if run.get("analysis_input") == "source-v1":
        from .source_cache import load_source_evidence
        sources, cache_metrics = load_source_evidence(store, project_id, run["source"], discovery)
    execution_id = uuid4().hex
    base = f'{project_id}/{run["id"]}/agent-reruns/{execution_id}'
    started = timestamp()
    record = {"pipeline_signature": pipeline_code_signature(), "revision": run.get("revision"), "id": execution_id, "agent": agent, "status": "RUNNING", "reason": reason.strip(),
              "actor": actor, "started": started, "source_sha256": run["source"]["sha256"],
              "input_refs": {"discovery": run["artifacts"]["discovery"]["key"],
                             "material_review": (run.get("reviewed_material") or {}).get("content_sha256")}}
    if agent == "A3":
        record["input_refs"].update(overrides)
        record["input_refs"]["analysis"] = run["artifacts"]["analysis"]["key"]
    store.put(base + "/started.json", encode(record))
    def register(p):
        target = by_run(p, run["id"])
        if (target.get("revision") != run.get("revision") or target["status"] != run["status"]
                or target.get("agent_reruns", []) != run.get("agent_reruns", [])
                or any(item["status"] == "RUNNING" for item in target.get("agent_reruns", []))):
            raise Conflict("Run changed or another independent execution is active.")
        target.setdefault("agent_reruns", []).append({**record, "artifact_ref": None})
    store.edit(project_id, register)
    try:
        result = run_agent(agent, discovery, prior, reason, (store, f'{project_id}/analysis-cache'), sources,
                           application_scope=project["name"] if agent == "A3" else None)
        if cache_metrics:
            result.setdefault("metrics", {})["source_file_cache"] = cache_metrics
        validation = result.get("metrics", {}).get("validation", {})
        if validation.get("status") not in USABLE:
            raise Conflict(f"{agent} output failed deterministic source-reference validation.")
        artifact_ref = base + f"/{agent}-data.json"
        store.put(artifact_ref, encode(result))
        status, error = "SUCCEEDED", None
    except Exception as exc:
        artifact_ref = base + "/failure.json"
        error = error_code(exc)
        store.put(artifact_ref, encode({"agent": agent, "error": error}))
        status = "FAILED"
        result = None
    completed = timestamp()
    final = {**record, "status": status, "completed": completed, "duration_ms": round(
        (datetime.fromisoformat(completed) - datetime.fromisoformat(started)).total_seconds() * 1000),
        "artifact_ref": artifact_ref, "validation": (result or {}).get("metrics", {}).get("validation"),
        "error": error, "supersedes": [item["id"] for item in run.get("agent_reruns", [])
            if status == "SUCCEEDED" and item["agent"] == "A3" and item["status"] == "SUCCEEDED"]}
    store.put(base + "/result.json", encode(final))
    def finish(p):
        target = by_run(p, run["id"])
        for index in range(len(target.get("agent_reruns", [])) - 1, -1, -1):
            if target["agent_reruns"][index]["id"] == execution_id:
                if target["agent_reruns"][index]["status"] != "RUNNING":
                    raise Conflict("Independent execution was abandoned.")
                target["agent_reruns"][index] = final
                break
    store.edit(project_id, finish)
    if result is None:
        raise Conflict(f"Independent {agent} execution failed ({error['type']}). Review trace {execution_id}.")
    return {"project_id": project_id, "run_id": run["id"], **final, "result": result}


def commit(store, task, output=None, error=None):
    project_id = task["project_id"]
    phase = task["phase"]
    def change(p):
        run = by_run(p, task["run_id"])
        active = (run["status"], PHASES[run["phase"]], run["revision"], run["attempt"])
        expected = ("running", phase, task["revision"], task["attempt"])
        if active != expected:
            return
        if error:
            run["error"] = error
            run["status"] = "queued" if run["attempt"] < MAX_ATTEMPTS else "failed"
            if run["status"] == "failed":
                run["finished"] = timestamp()
            event(run, "phase_failed", phase=phase, attempt=run["attempt"], error=error)
            return
        version = {k: v for k, v in output.items() if k not in {"release"}}
        version.update({"phase": phase, "revision": task["revision"], "created": timestamp()})
        run["artifacts"][phase] = version
        run["versions"].append(version)
        event(run, "phase_completed", phase=phase, revision=task["revision"], duration_ms=output["duration_ms"])
        run["attempt"] = 0
        run["error"] = None
        if phase == "publication":
            if all(item["id"] != output["release"]["id"] for item in p["releases"]):
                p["releases"].append(output["release"])
            run["status"] = "published"
            run["finished"] = timestamp()
        elif phase == "assembly":
            run["quality"] = output["quality"]
            run["status"] = "awaiting_dox_review" if output.get("runtime", {}).get("dox_review", {}).get("doxygen_executed") is False else "awaiting_review"
            if run["status"] == "awaiting_review":
                run.pop("assembly_stage", None)
        elif phase in run["gates"]:
            run["status"] = "awaiting_review"
        else:
            run["phase"] += 1
            run["status"] = "queued"
    run = by_run(store.edit(project_id, change), task["run_id"])
    if error:
        record("workflow.failures", 1, {"phase": phase}, kind="counter")
    else:
        record("workflow.phase_duration", output["duration_ms"], {"phase": phase}, unit="ms")
        if phase == "publication" and run["status"] == "published":
            elapsed = datetime.fromisoformat(run["finished"]) - datetime.fromisoformat(run["created"])
            record("workflow.duration", elapsed.total_seconds(), unit="s")
    return run["status"]


def command(store, project_id, run_id, action, phase, feedback, actor, expected_revision, expected_phase, command_id,
            routing="manual", review=None, feedback_ids=None, section=None, preservation_key=None,
            dox_key=None, dox_sha256=None, accept_partial=False, execution_id=None):
    route = {}
    if feedback_ids:
        if action not in {"rerun", "request_changes"}:
            raise Conflict("Feedback references are valid only for rework.")
        project = store.get(project_id)
        run = by_run(project, run_id)
        if any(h.get("command_id") == command_id for h in run["history"]):
            return project
        selected = [feedback_item(run, key)[1] for key in feedback_ids]
        feedback = feedback_text(selected)
        engineering = [item for item in selected if item["lane"] == "engineering"]
        if engineering and (routing != "manual" or phase is None):
            raise Conflict("Select a phase manually for engineering feedback.")
        if any(not item.get("addressed") or PHASES.index(phase) > PHASES.index(item["phase"])
               for item in engineering):
            raise Conflict("Record the engineering change and rerun from its required phase or earlier.")
        route["feedback_ids"] = feedback_ids
    if routing == "feedback":
        if phase is not None or action not in {"rerun", "request_changes"}:
            raise Conflict("Feedback routing requires a rework action without a manually selected phase.")
        project = store.get(project_id)
        run = by_run(project, run_id)
        if any(h.get("command_id") == command_id for h in run["history"]):
            return project
        if (current(project)["id"] != run_id or run["revision"] != expected_revision
                or PHASES[run["phase"]] != expected_phase):
            raise Conflict("Run changed. Reload and review the current version.")
        if run["status"] in {"running", "dispatch_failed"}:
            raise Conflict("Wait for the current phase or cancel the run before rework.")
        check_run_runtime(run)
        phase, automatic = recommend(feedback, PHASES[:min(run["phase"] + 1, len(PHASES) - 1)])
        route.update(automatic)

    if action == "import_material_review":
        from .reviewed_material import effective_discovery

        if not isinstance(review, dict):
            raise Conflict("Import a staged reviewed-material file.")
        candidate = by_run(store.get(project_id), run_id)
        if not candidate.get("artifacts", {}).get("discovery"):
            raise Conflict("Complete discovery before importing reviewed material into an existing run.")
        effective_discovery(store, project_id, {**candidate, "reviewed_material": review},
                            get_input(store, candidate, "discovery"))

    def change(p):
        run = by_run(p, run_id)
        if current(p)["id"] != run_id:
            raise Conflict("Only the current run can be changed.")
        if any(h.get("command_id") == command_id for h in run["history"]):
            return
        if action in {"approve", "publish", "retry", "rerun", "reject", "request_changes", "restart",
                      "import_material_review"}:
            check_run_runtime(run)
        index = run["phase"]
        active = PHASES[index]
        if run["revision"] != expected_revision or active != expected_phase:
            raise Conflict("Run changed. Reload and review the current version.")
        status = run["status"]
        active_jobs = [job for job in run.get("agent_reruns", []) if job["status"] == "RUNNING"]
        if action == "abandon":
            job = next((job for job in active_jobs if job["id"] == execution_id), None)
            if not job or not feedback.strip():
                raise Conflict("Select a running execution and provide an abandonment reason.")
            job.update(status="ABANDONED", completed=timestamp(), abandoned_by=actor, abandonment_reason=feedback)
            route["execution_id"] = execution_id
        elif active_jobs:
            raise Conflict("Wait for the independent execution or abandon it explicitly.")
        elif action == "import_material_review":
            if (status in {"running", "queued", "dispatch_failed", "published", "cancelled"}
                    or not run["artifacts"].get("discovery")):
                raise Conflict("Import reviewed material after discovery while the run is paused for review.")
            run["reviewed_material"] = {**review, "imported_by": actor,
                                        "imported_at": timestamp(), "revision": run["revision"] + 1}
            run.pop("promoted", None)
            for name in PHASES[PHASES.index("analysis"):]:
                run["artifacts"].pop(name, None)
                run["approvals"].pop(name, None)
                run["feedback"].pop(name, None)
            for field in ("dox_approval", "assembly_stage", "documentation_rework"):
                run.pop(field, None)
            run.update(phase=PHASES.index("analysis"), revision=run["revision"] + 1,
                       attempt=0, status="queued", quality={}, error=None, finished=None)
            route.update(material_review_sha256=review["content_sha256"])
        elif action == "promote":
            check_run_runtime(run)
            job = next((j for j in run.get("agent_reruns", []) if j["id"] == execution_id), None)
            if (status not in {"awaiting_review", "awaiting_dox_review", "rejected", "failed"}
                    or not job or job["status"] != "SUCCEEDED" or job.get("revision") != run["revision"]
                    or job["source_sha256"] != run["source"]["sha256"]
                    or job.get("pipeline_signature") != pipeline_code_signature()
                    or job.get("validation", {}).get("status") not in USABLE
                    or job["input_refs"]["discovery"] != run["artifacts"]["discovery"]["key"]
                    or job["input_refs"].get("material_review") !=
                    (run.get("reviewed_material") or {}).get("content_sha256")
                    or "analysis" not in run["artifacts"]):
                raise Conflict("Promotion requires a validated current execution and an unpublished draft.")
            role = job["agent"]
            if role == "A3" and any(k in job["input_refs"] for k in ("A1", "A2")):
                raise Conflict("Promote the analyst changes first so A3 uses the approved analysis revision.")
            target = "documentation" if role == "A3" else "analysis"
            run["promoted"] = {role: job["artifact_ref"]}
            for name in PHASES[PHASES.index(target):]:
                for collection in ("artifacts", "approvals", "feedback"):
                    run[collection].pop(name, None)
            for field in ("dox_approval", "assembly_stage", "documentation_rework"):
                run.pop(field, None)
            run.update(phase=PHASES.index(target), revision=run["revision"]+1, attempt=0,
                       quality={}, status="queued", error=None, finished=None)
            route.update(execution_id=execution_id, superseded_revision=expected_revision, agent=role)
        elif action == "record_feedback":
            if not isinstance(review, dict) or not review.get("draft_revision") or not review.get("items"):
                raise Conflict("A draft revision and structured feedback items are required.")
            draft = run["artifacts"].get("assembly")
            if status != "awaiting_review" or not draft or active != "assembly" or draft["revision"] != review["draft_revision"]:
                raise Conflict("Submit feedback against the draft currently awaiting review.")
            run.setdefault("review_feedback", []).append({**review, "actor": actor, "time": timestamp(),
                                                          "draft_key": draft["key"]})
        elif action == "address_feedback":
            if not isinstance(review, dict) or not review.get("id") or not review.get("change_ref"):
                raise Conflict("An engineering item ID and change reference are required.")
            packet, item = feedback_item(run, review["id"])
            critical_agent = item["lane"] == "agent" and item.get("severity") == "critical"
            if status != "awaiting_review" or not (item["lane"] == "engineering" or critical_agent) or item.get("addressed"):
                raise Conflict("Only open engineering or critical agent feedback on a draft awaiting review can be addressed.")
            if critical_agent and not any(item["id"] in row.get("feedback_ids", [])
                                          and packet["draft_revision"] < row["revision"] <= run["revision"]
                                          for row in run["history"]):
                raise Conflict("Re-execute the critical agent finding before recording its disposition.")
            item["addressed"] = {"revision": run["revision"], "actor": actor,
                                 "change_ref": review["change_ref"], "time": timestamp()}
            item["disposition"] = "addressed"
        elif action == "cancel":
            if status in {"published", "cancelled"}:
                raise Conflict("Run is already closed.")
            run["status"] = "cancelled"
            run["finished"] = timestamp()
        elif action == "approve":
            if status == "awaiting_dox_review":
                prefix = f"{project_id}/{run_id}/v{run['revision']}/dox-approved/"
                if active != "assembly" or not dox_key or not dox_key.startswith(prefix):
                    raise Conflict("Approve the current consolidated Doxygen source with its staged review artifact.")
                approved = store.read(dox_key)
                if not dox_sha256 or digest(approved) != dox_sha256:
                    raise Conflict("The staged Doxygen source does not match its approval hash.")
                run["dox_approval"] = {"key": dox_key, "sha256": dox_sha256, "actor": actor, "time": timestamp()}
                run["assembly_stage"] = "dox-approved"
                run["status"] = "queued"
                run["attempt"] = 0
            elif status != "awaiting_review":
                raise Conflict("No phase is awaiting review.")
            else:
                draft = run["artifacts"][active]
                if active == "assembly":
                    approval_ready(run, draft)
                    gate = run["quality"].get("repository_completeness", {})
                    if gate.get("publication_readiness") == "PARTIAL_ONLY" and not accept_partial:
                        raise Conflict("Partial release requires explicit approval with --accept-partial.")
                    route["accepted_partial"] = bool(accept_partial)
                run["approvals"][active] = {"accepted_partial": accept_partial, "key": draft["key"], "actor": actor, "time": timestamp()}
                run["phase"] += 1
                run["status"] = "awaiting_publication" if active == "assembly" else "queued"
        elif action == "record_rejection":
            if status != "awaiting_review" or not feedback.strip():
                raise Conflict("Only a draft awaiting review can be rejected with feedback.")
            run["status"] = "rejected"
        elif action == "publish":
            if status != "awaiting_publication":
                raise Conflict("Publication requires the current draft's SME approval.")
            run["status"] = "queued"
        elif action == "retry":
            if status != "failed":
                raise Conflict("Retry requires a failed phase.")
            run["revision"] += 1
            run["attempt"] = 0
            run["finished"] = None
            run["error"] = None
            run["status"] = "queued"
        elif action in {"rerun", "reject", "request_changes", "restart"}:
            if status == "running" and action != "restart" or status == "dispatch_failed":
                raise Conflict("Wait for the current phase or cancel the run before rework.")
            target = "ingestion" if action == "restart" else phase or active
            if target not in PHASES[:-1] or PHASES.index(target) > index:
                raise Conflict("Select the current or a preceding phase before publication.")
            if action in {"request_changes", "reject"} and not feedback.strip():
                raise Conflict("Enter review feedback.")
            start = PHASES.index(target)
            run.pop("promoted", None)
            affected = PHASES[start:]
            if section:
                from .agents import TITLES
                previous = run["artifacts"].get("documentation")
                if (target != "documentation" or not previous
                        or section not in {*TITLES, "material-gaps", "calculation-gaps", "operation-ownership", "workflow-narratives"}
                        or section in {"traceability", "quality"}):
                    raise Conflict("Select an authored section and rerun from documentation after a draft exists.")
                retained_key = run.get("documentation_rework", {}).get("preservation_key")
                run["documentation_rework"] = {"section": section, "key": previous["key"],
                                               "review_key": run["artifacts"].get("evidence", {}).get("key")}
                if section == "workflow-narratives":
                    if not (draft := run["artifacts"].get("assembly")):
                        raise Conflict("Workflow narratives require a previously assembled draft.")
                    run["documentation_rework"]["assembly_key"] = draft["key"]
                if section in {"calculation-gaps", "operation-ownership", "workflow-narratives"} and retained_key:
                    run["documentation_rework"]["preservation_key"] = retained_key
                if section == "material-gaps":
                    run["validation_profile"] = "pragmatic-strict"
                    if preservation_key:
                        prefix = f'{project_id}/{run_id}/recovery/'
                        suffix = preservation_key.removeprefix(prefix)
                        if not preservation_key.startswith(prefix) or len(suffix) != 69 or not suffix.endswith(".json") or any(
                                char not in "0123456789abcdef" for char in suffix[:-5]):
                            raise Conflict("The recovery bundle is outside this workflow.")
                        run["documentation_rework"]["preservation_key"] = preservation_key
                route["section"] = section
            elif "documentation" in affected:
                run.pop("documentation_rework", None)
            for name in affected:
                run["artifacts"].pop(name, None)
                run["approvals"].pop(name, None)
                run["feedback"].pop(name, None)
            if "assembly" in affected:
                run.pop("dox_approval", None)
            if feedback:
                run["feedback"][target] = feedback
            run.update({"phase": start, "revision": run["revision"] + 1, "attempt": 0, "finished": None,
                        "status": "rejected" if action == "reject" else "queued", "quality": {}, "error": None})
        else:
            raise Conflict("Unsupported workflow action.")
        event(run, action, actor, phase=phase or ("ingestion" if action == "restart" else active),
              revision=run["revision"], feedback=feedback, command_id=command_id, **route)
    updated = store.edit(project_id, change)
    record("workflow.decisions", 1, {"action": action}, kind="counter")
    return updated


def error_code(exc):
    if isinstance(exc, ExceptionGroup):
        # Task groups wrap provider failures. Preserve the already sanitized diagnostic.
        pending = list(exc.exceptions)
        for error in pending:
            if isinstance(error, ExceptionGroup):
                pending.extend(error.exceptions)
            elif isinstance(error, DirectModelError):
                return error_code(error)
    if isinstance(exc, DirectModelError):
        return {"type": type(exc).__name__, "message": str(exc)}
    return {"type": type(exc).__name__, "message": "Phase execution failed. Check service diagnostics and retry configuration."}


def local_tick(store, project_id=None):
    for project in [store.get(project_id)] if project_id else store.list():
        run = current(project)
        if not run or run["status"] not in {"queued", "running"}:
            continue
        task = start_step(store, project["id"], run["id"])
        if not task:
            continue
        with phase_log(task):
            try:
                if task["phase"] == "analysis":
                    with ThreadPoolExecutor(max_workers=2) as agents:
                        futures = [agents.submit(copy_context().run, execute, store, task, agent)
                                   for agent in ("A1", "A2")]
                        for future in futures:
                            future.result()
                output = execute(store, task)
                status = commit(store, task, output=output)
                report("phase_completed", status=status)
            except Exception as exc:
                error = error_code(exc)
                write_phase_activity(store, task, "failed", error=error)
                status = commit(store, task, error=error)
                report("phase_failed", error_type=error["type"], status=status)
                if status == "queued":
                    delay = min(2 ** task["attempt"] / 4, 2)
                    report("retry_scheduled", delay_s=delay)
                    time.sleep(delay)
