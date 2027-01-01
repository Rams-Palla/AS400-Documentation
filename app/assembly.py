import html
import io
import json
import os
import re
import shutil
import subprocess
from collections import Counter, defaultdict
from collections.abc import Mapping, MutableMapping
from functools import lru_cache
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlsplit
from zipfile import ZIP_DEFLATED, ZipFile

from .agent_validation import claim_identity, reconcile_claims
from .agents import SECTIONS
from .catalog import (DATABASE_KINDS, add_display_positions, declared_layouts, feature_associations, feature_index,
                      language_layouts, related_claims)
from .config import AGENT_RUNTIME, MODE, ROOT
from .completeness import coverage_ledger
from .developer import developer_index
from .discovery import DDS, PROGRAMS
from .maintenance import build_reference, compare_signatures
from .manual import (consolidate_risks, evidence_status, inventory_status, quality_gates, reconcile_edges, redact_lines, redact_record,
                     redact_text, risk_register, source_references, stable_id, verdicts_for)
from .staging_lifecycle import lease
from .store import digest, encode


PACKAGE_ROOT = None


def _direct_documented_paths(traces):
    return {ref["path"] for row in traces if row["section"] != "inventory"
            for ref in row["evidence"] if ref.get("assertion_support") or
            any(loc.get("role") == "direct" for loc in ref.get("locations", []))}


def traceability_sidecar(doc, destinations, assets):
    """Reconcile source, analyst, A3 and published claim references."""
    inventory = {row["path"]: row for row in doc["inventory"]}
    traces = {row["claim_id"]: row for row in doc["traceability"]}
    claims = {row["id"] for section in doc["sections"] for row in section["claims"]}
    if claims != set(traces):
        raise ValueError("Traceability sidecar claims do not reconcile.")
    def checked(ref):
        path, start, end = ref["path"], ref["start"], ref["end"]
        if (path not in inventory or not 1 <= start <= end <= inventory[path]["line_count"]
                or ref.get("sha256") != inventory[path]["sha256"]):
            raise ValueError("Traceability sidecar has an invalid source span.")
        if any(not start <= loc["start"] <= loc["end"] <= end for loc in ref.get("locations", [])):
            raise ValueError("Traceability sidecar has an invalid direct location.")
        return {key: ref[key] for key in ("id", "path", "start", "end", "sha256", "locations", "evidence_role")
                if key in ref}
    pages = {}
    gaps = []
    for ident in sorted(claims):
        target = destinations.get(ident)
        if target:
            page = target.split("#", 1)[0]
            if page not in assets:
                raise ValueError("Traceability sidecar references a missing published page.")
            if "#" in target and f'id="{target.split("#", 1)[1]}"'.encode() not in assets[page]:
                raise ValueError("Traceability sidecar references a missing published anchor.")
            pages[ident] = target
        else:
            gaps.append({"claim_id": ident, "reason": "No published claim destination."})
    upstream = []
    for row in doc["quality"].get("claim_lineage", []):
        final = row["claim_ids"]
        if any(ident not in claims for ident in final):
            raise ValueError("Traceability sidecar references a missing final claim.")
        source = doc.get("analyst_findings", {}).get(row["upstream_claim_id"])
        if source is None:
            gaps.append({"upstream_claim_id": row["upstream_claim_id"], "reason": "Analyst finding source unavailable."})
        if row["gap"]:
            gaps.append({"upstream_claim_id": row["upstream_claim_id"], "reason": row["gap"]})
        upstream.append({"upstream_claim_id": row["upstream_claim_id"],
                         "agent": source.get("agent") if source else None,
                         "source_spans": [checked(ref) for ref in source.get("source_spans", [])] if source else [],
                         "disposition": row["disposition"], "final_claim_ids": final,
                         "published_pages": [pages[ident] for ident in final if ident in pages], "gap": row["gap"]})
    by_final = defaultdict(list)
    for row in upstream:
        for ident in row["final_claim_ids"]:
            by_final[ident].append(row["upstream_claim_id"])
    final = [{"claim_id": ident, "source_spans": [checked(ref) for ref in traces[ident]["evidence"]],
              "upstream_claim_ids": sorted(by_final[ident]), "published_page": pages.get(ident),
              "gap": None if ident in pages else "No published claim destination."}
             for ident in sorted(claims)]
    analyst_findings = [{"finding_id": ident, "agent": row["agent"],
                         "source_spans": [checked(ref) for ref in row["source_spans"]],
                         "final_claim_ids": sorted({final_id for item in upstream
                                                    if item["upstream_claim_id"] == ident
                                                    for final_id in item["final_claim_ids"]})}
                        for ident, row in sorted(doc.get("analyst_findings", {}).items())]
    source_members = []
    for path in sorted(inventory):
        analyst_ids = sorted(row["finding_id"] for row in analyst_findings
                             if any(ref["path"] == path for ref in row["source_spans"]))
        final_ids = sorted(row["claim_id"] for row in final
                           if any(ref["path"] == path for ref in row["source_spans"]))
        direct_ids = sorted(ident for ident in final_ids if any(
            ref["path"] == path and (ref.get("assertion_support") or any(
                loc.get("role") == "direct" for loc in ref.get("locations", [])))
            for ref in traces[ident]["evidence"]))
        gap = None if final_ids else "No retained claim cites this source member."
        if gap:
            gaps.append({"path": path, "reason": gap})
        source_members.append({"path": path, "sha256": inventory[path]["sha256"],
                               "upstream_claim_ids": analyst_ids, "final_claim_ids": final_ids,
                               "direct_final_claim_ids": direct_ids,
                               "contextual_final_claim_ids": sorted(set(final_ids) - set(direct_ids)),
                               "published_pages": sorted({pages[ident] for ident in final_ids if ident in pages}),
                               "gap": gap})
    return {"schema": "source-document-traceability/v1", "analyst_findings": analyst_findings,
            "upstream_findings": upstream,
            "final_claims": final, "source_members": source_members, "gaps": gaps}


@contextmanager
def _try_package_lease(path):
    # Keep the sibling marker across replacements so every contender locks the same file.
    with path.with_suffix(".lease").open("a+b") as stream, ExitStack() as stack:
        try:
            stack.enter_context(lease(stream))
        except (PermissionError, BlockingIOError):
            yield False
        else:
            yield True


def cleanup_package_work(active_run_ids=()):
    """Remove retained renderer work for runs that are no longer active."""
    root = (PACKAGE_ROOT or ROOT) / ".runtime" / "package-work"
    if not root.exists():
        return
    active = set(active_run_ids)
    for path in root.iterdir():
        match = re.fullmatch(r"run-([A-Za-z0-9_-]+)-revision-\d+", path.name)
        if not match or match.group(1) in active:
            continue
        with _try_package_lease(path) as acquired:
            if not acquired or path.is_symlink() or getattr(path, "is_junction", lambda: False)():
                continue
            if path.is_dir():
                shutil.rmtree(path)
            else:
                path.unlink(missing_ok=True)


@contextmanager
def _package_workdir(run_id=None, revision=None):
    """Keep renderer inputs and outputs under a run-scoped workspace directory."""
    root = (PACKAGE_ROOT or ROOT) / ".runtime" / "package-work"
    root.mkdir(parents=True, exist_ok=True)
    token = re.sub(r"[^A-Za-z0-9_-]", "_", str(run_id or "unassigned"))[:80]
    version = int(revision or 0)
    path = root / f"run-{token}-revision-{version}"
    with _try_package_lease(path) as acquired:
        if not acquired:
            raise RuntimeError(f"Renderer workspace is already in use: {path.name}")
        if path.exists():
            if path.is_dir() and not path.is_symlink():
                shutil.rmtree(path)
            else:
                path.unlink()
        path.mkdir()
        yield path


def assemble(project, discovery, author, review, sources=None, snapshot=None, *, provenance=None, analysis=None, previous=None):
    provenance = provenance or {}
    original = snapshot or sources
    files = {row["path"]: dict(row) for row in discovery["inventory"]}
    facts = {fact["id"]: fact for fact in discovery["facts"]}
    issues = redact_record(review["issues"])
    blocked = {issue["claim_id"]: issue["reason"] for issue in issues if issue["severity"].lower() == "blocking"}
    verdicts = verdicts_for(review)
    if review.get("repaired_claims") or review.get("added_claims"):
        repairs = review.get("repaired_claims", {})
        author = {**author, "claims": [*(repairs.get(c["id"], c) for c in author["claims"]),
                                        *review.get("added_claims", [])]}
    repaired_callers = []
    historical_repairs = []
    if sources is not None:
        from .source_evidence import normalize_caller_evidence
        author, repaired_callers = normalize_caller_evidence(author, discovery, sources)
        if previous is not None:
            from .semantic_recovery import repair_historical_mappings
            repaired_claims, historical_repairs = repair_historical_mappings(author["claims"], previous, sources)
            author = {**author, "claims": repaired_claims}
    checked_lines = {}
    reviewed_sources = defaultdict(set)
    claims = []
    rejected = []
    observations = []
    from .source_evidence import declaration_support, scoped_security_observation
    seen_assertions = {}
    seen_semantics = {}
    merged = {}
    identities = {}
    eligible_ids = set()
    merge_targets = set()

    def distinct_id(ident, claim):
        # Keep legacy IDs unless the same ID would cover different material content.
        key = claim_identity({**claim, "evidence": []})
        if identities.setdefault(ident, key) != key:
            return stable_id(ident.rsplit("-", 1)[0], ident, key)
        return ident

    gaps = list(dict.fromkeys(map(redact_text, discovery["gaps"] + author["gaps"] + review["gaps"])))
    for entry in author["claims"]:
        ident = entry["id"]
        verdict = verdicts.get(ident)
        for key in entry["evidence"]:
            if key not in facts and sources is not None and (span := sources.resolve(key)):
                facts[key] = span
        refs = [facts.get(key) for key in entry["evidence"]]
        for ref in refs:
            if ref and ref["path"] in files and entry["section"] != "inventory":
                reviewed_sources[ref["path"]].add("authored")
                if verdict:
                    reviewed_sources[ref["path"]].add("reviewed")
                if ident in review.get("repaired_claims", {}) or ident.startswith("recovered-"):
                    reviewed_sources[ref["path"]].add("repair reviewed")
        reason = blocked.get(ident)
        if verdict and verdict["status"] in {"unsupported", "contradictory"}:
            reason = redact_text(verdict["reason"]) or verdict["status"]
        if sources is not None and "verdicts" in review and not verdict and entry["section"] in {
                "overview", "architecture", "programs", "rules", "structures", "database", "dependencies", "interfaces",
                "batch", "security", "screens"}:
            reason = reason or "missing explicit review verdict"
        if verdict and verdict["status"] == "qualified" and entry.get("certainty") == "observed":
            reason = reason or "qualification required before presenting this claim as observed"
        if not refs or any(not f or f["path"] not in files or
                           not 1 <= f["start"] <= f["end"] <= files[f["path"]]["line_count"] for f in refs):
            reason = reason or "invalid source citation"
        valid_refs = []
        for ref in refs:
            if not ref or ref["path"] not in files:
                continue
            path = ref["path"]
            if original is not None and path in original.paths and path not in checked_lines:
                checked_lines[path] = len(original.lines(path))
            if original is not None and (path not in checked_lines or ref["end"] > checked_lines[path]):
                # Inventory metadata may cite a non-source export file.
                if entry["section"] != "inventory":
                    reason = reason or "source lines unavailable in the verified snapshot"
                continue
            valid_refs.append({"path": path, "line": ref["start"], "end": ref["end"], "id": ref["id"]})
        if reason:
            rejected.append({"claim_id": ident, "reason": reason, "evidence": valid_refs, "section": entry["section"]})
            continue
        clean = {**entry, "text": redact_text(entry["text"])}
        for key in ("heading", "feature", "detail"):
            if clean.get(key):
                clean[key] = redact_record(clean[key])
        detail = clean.get("detail") or {}
        if valid_refs and scoped_security_observation(clean):
            clean["section"] = "security"
            clean["detail"]["kind"] = "technical processing"
            observations.append({"original": ident, "status": "reclassified scoped observation",
                                 "replacements": [ident], "scope": "inferred security observation with contextual citations"})
        clean["stable_id"] = stable_id("claim", entry["section"], clean["text"], *sorted(set(entry["evidence"])))
        clean["semantic_id"] = stable_id("assertion", clean["section"], " ".join(clean["text"].casefold().split()),
                                         encode(detail.get("branches", [])).decode())
        # Compare before redaction so masking a value cannot create a false duplicate.
        normalized = claim_identity(entry)
        locations = detail.get("evidence_locations", [])
        valid_locations = [loc for loc in locations if any(loc["evidence_id"] == ref["id"] and
                           ref["line"] <= loc["start"] <= loc["end"] <= ref["end"] for ref in valid_refs)]
        direct_places = tuple(sorted({(loc["evidence_id"], loc["start"], loc["end"])
                                      for loc in valid_locations if loc["role"] == "direct"}))
        structured_content = {key: value for key, value in (entry.get("detail") or {}).items() if value and key not in {
            "domain", "capability_type", "evidence_locations", "equivalent_feature_labels", "related_unit_headings"}}
        branches = structured_content.get("branches")
        semantic_decision = (clean["section"], clean.get("certainty"), direct_places, encode(structured_content)) if (
            direct_places and branches and all(branch.get("outcome") for branch in branches)
            and verdict and verdict["status"] == "supported") else None
        eligible = (clean.get("certainty") != "unresolved" and (not verdict or verdict["status"] == "supported")
                    and (not locations or len(valid_locations) == len(locations) and
                         any(loc["role"] in {"direct", "declaration"} for loc in valid_locations)))
        # Offline exact copies have deterministic fact checks only. Source-level
        # merges require explicit support for both candidates.
        can_merge = eligible and (sources is None or verdict is not None)
        survivor = seen_assertions.get(normalized) or seen_semantics.get(semantic_decision)
        if can_merge and survivor:
            merged[ident] = survivor
            continue
        if eligible:
            eligible_ids.add(ident)
        if can_merge:
            merge_targets.add(ident)
            seen_assertions[normalized] = ident
            if semantic_decision is not None:
                seen_semantics[semantic_decision] = ident
        for key in ("stable_id", "semantic_id"):
            clean[key] = distinct_id(clean[key], entry)
        clean["semantic_review"] = evidence_status(verdict, ident in blocked)
        clean["review_reason"] = redact_text(verdict["reason"]) if verdict else None
        claims.append(clean)
    traces = [{
        "claim_id": c["id"], "section": c["section"], "evidence": [
            {"id": f["id"], "path": f["path"], "start": f["start"], "end": f["end"],
                "sha256": files[f["path"]]["sha256"], "snapshot_sha256": discovery["archive_sha256"],
                "provenance": "original source span" if f["id"].startswith("S") else "deterministic source fact",
                "verification": ("verified snapshot" if f["path"] in checked_lines else "inventory range"),
                **{k: f[k] for k in ("column", "end_column") if k in f}}
            for f in (facts[key] for key in dict.fromkeys(c["evidence"]))]
    } for c in claims]
    documented = {ref["path"] for row in traces if row["section"] != "inventory" for ref in row["evidence"]}
    analyzed = set()
    analyst_records = {}
    for role in ("A1", "A2"):
        output = (analysis or {}).get(role, {})
        if output.get("metrics", {}).get("validation", {}).get("status") == "FAILED":
            continue
        for item in [*output.get("claims", []), *output.get("dependencies", [])]:
            refs_for_item = []
            for key in item.get("evidence", []):
                fact = facts.get(key) or (sources.resolve(key) if sources is not None else None)
                if fact and fact["path"] in files and 1 <= fact["start"] <= fact["end"] <= files[fact["path"]]["line_count"]:
                    analyzed.add(fact["path"])
                    refs_for_item.append({"id": key, "path": fact["path"], "start": fact["start"],
                                          "end": fact["end"], "sha256": files[fact["path"]]["sha256"]})
            if item.get("id") and refs_for_item:
                analyst_records[item["id"]] = {"agent": role, "source_spans": refs_for_item}
    analyst_findings = set(analyzed)
    comparable = {p for p, i in files.items() if i["kind"] in PROGRAMS | DDS | {"Db2 SQL", "Copybook", "Binder"}
                  and i["line_count"]}
    scoped = set(sources.index()) if sources is not None else comparable
    manifest_rows = discovery.get("repository_manifest", {}).get("inventory", [])
    analysis_scope = ({row["path"] for row in manifest_rows if row.get("entry_type") == "file"
                       and row.get("analysis_eligible") and row.get("primary_agent") in {"A1", "A2"}} & scoped
                      if manifest_rows else scoped)
    edges = discovery["edges"]
    if sources is not None:
        retained = {c["id"] for c in claims}
        reviewed_edges = [edge for edge in author.get("source_edges", []) if edge["claim_id"] in retained]
        edges = reconcile_edges(discovery, reviewed_edges, sources, semantic_review=bool(verdicts))
    if sources is not None:
        matched = {ident for edge in edges for ident in [edge.get("claim_id"), *edge.get("supporting_claims", [])] if ident}
        rejected_sql = {edge["claim_id"] for edge in reviewed_edges
                        if edge["category"] in {"SQL read", "SQL insert", "SQL update", "SQL delete"}
                        and edge["claim_id"] not in matched}
        for trace in traces:
            if trace["claim_id"] in rejected_sql:
                rejected.append({"claim_id": trace["claim_id"], "section": trace["section"],
                                 "reason": "SQL operation or target could not be verified at a cited statement.",
                                 "evidence": [{**ref, "line": ref["start"]} for ref in trace["evidence"]]})
        claims = [row for row in claims if row["id"] not in rejected_sql]
        traces = [row for row in traces if row["claim_id"] not in rejected_sql]
        documented = {ref["path"] for row in traces if row["section"] != "inventory" for ref in row["evidence"]}
    inventory_status(files, scoped, analyzed, documented, edges, original)
    layouts = []
    if original is not None:
        data_claims = related_claims(traces, {"structures", "database", "interfaces", "screens"})
        layout_ids = set()
        for path, row in original.paths.items():
            extractor = declared_layouts if row["kind"] in DDS | {"Db2 SQL"} else language_layouts
            for item in extractor(path, original.lines(path), row["kind"], row["member"]):
                item["id"] = "layout-" + digest(f'{path}:{item["line"]}'.encode())[:24]
                if item["id"] in layout_ids:
                    item["id"] = stable_id("layout", path, item["line"], item["name"])
                layout_ids.add(item["id"])
                item["related_claims"] = sorted(data_claims.get(path, ()))
                layouts.append(item)
        for item in layouts:
            add_display_positions(item)
    claim_lookup = {claim["id"]: claim for claim in claims}
    verified_declarations = set()
    for trace in traces:
        claim = claim_lookup[trace["claim_id"]]
        detail = claim.get("detail") or {}
        validated_locations = []
        for ref in trace["evidence"]:
            ref["locations"] = [location for location in detail.get("evidence_locations", [])
                                if location["evidence_id"] == ref["id"] and
                                ref["start"] <= location["start"] <= location["end"] <= ref["end"]]
            validated_locations.extend(ref["locations"])
            roles = {location["role"] for location in ref["locations"]}
            ref["evidence_role"] = ", ".join(sorted(roles)) if roles else (
                "declaration" if trace["section"] in {"inventory", "structures"} else "cited range")
            if sources is not None and "declaration" in roles and ref["path"] in sources.paths:
                supporting = declaration_support(claim, ref, sources.paths[ref["path"]], sources.lines(ref["path"]))
                if supporting:
                    ref["assertion_support"] = supporting
        if sources is not None and claim["section"] in {"programs", "rules"}:
            unmatched = [loc for loc in detail.get("evidence_locations", []) if loc not in validated_locations]
            declaration_proven = any(ref.get("assertion_support") for ref in trace["evidence"])
            if declaration_proven and not any(loc["role"] == "direct" for loc in validated_locations):
                verified_declarations.add(claim["id"])
            if unmatched:
                claim["evidence_qualification"] = "One or more proposed coordinates fell outside their verified source spans."
                if any(loc["role"] == "direct" for loc in unmatched):
                    claim["semantic_review"] = "qualified"
            elif not any(loc["role"] == "direct" for loc in validated_locations) and not declaration_proven:
                claim["evidence_qualification"] = "The available citations need review against this assertion."
    features = feature_index(claims)
    associations = feature_associations(features, traces, files, claims, edges)
    association_audit = []
    if previous is not None and sources is not None:
        from .semantic_recovery import recover_associations
        association_audit = recover_associations(claims, associations, previous, sources)
    if any(row["name"] == "Functionality unresolved" for row in features):
        gaps.append("Some functional descriptions could not be assigned to a verified business feature.")
    direct_documented = _direct_documented_paths(traces)
    coverage = round(100 * len(direct_documented & scoped) / len(scoped), 1) if scoped else None
    contextual_reach = round(100 * len(documented & scoped) / len(scoped), 1) if scoped else None
    snapshot_rows = discovery.get("repository_manifest", {}).get("source_boundary", {}).get("snapshot_files")
    snapshot_count = provenance.get("snapshot_files")
    if snapshot_count is None and isinstance(snapshot_rows, list):
        snapshot_count = len(snapshot_rows)
    file_count = len(files)
    score = round(100 * len(claims) / len(author["claims"]), 1) if author["claims"] else None
    summary = {"source_files": file_count, "scoped_source_members": len(scoped),
               "members_with_analysis": len(analyst_findings & analysis_scope), "members_documented": len(direct_documented & scoped),
               "coverage_percent": coverage, "coverage_measure": "Browsable snapshot members with retained direct non-inventory evidence.",
               "sections": len(SECTIONS), "claims": len(claims), "verified_citations_percent": None,
               "quality_score": score, "quality_measure": "Percentage of candidate claims retained after evidence checks",
               "review_issues": len(issues), "blocking_findings": len(blocked),
               "unresolved_dependencies": sum(e["resolution"] != "export candidate" for e in edges),
               "source_kinds": discovery["counts"], "engine": MODE, "agent_runtime": AGENT_RUNTIME,
               "analysis_groups": len(discovery.get("analysis_groups", []))}
    summary.update(candidate_claims=len(author["claims"]), rejected_claims=len(rejected),
                   semantic_dispositions=dict(Counter(c["semantic_review"] for c in claims)),
                   inventory_status=dict(Counter(row["analysis_status"] for row in files.values())),
                   duplicate_exports=sum(bool(row["duplicate_of"]) for row in files.values()),
                   unique_content_hashes=len({row["sha256"] for row in files.values()}))
    verified = sum(all(ref["verification"] == "verified snapshot" or
                       row["section"] == "inventory" and original is not None
                       and digest(original.files[ref["path"]]) == ref["sha256"] for ref in row["evidence"])
                   for row in traces)
    summary["verified_citations_percent"] = round(100 * verified / len(traces), 1) if traces else None
    summary["coverage_dimensions"] = {
        "inventory": {"numerator": len(files), "denominator": snapshot_count,
                      "status": "MEASURED" if snapshot_count is not None else "NOT_MEASURED",
                      "scope": "discovered export paths versus recorded snapshot files"},
        "accepted_analysis_findings": {"numerator": len(analyst_findings & analysis_scope),
                                       "denominator": len(analysis_scope),
                                       "status": "MEASURED" if any((analysis or {}).get(role) for role in ("A1", "A2"))
                                       else "NOT_MEASURED",
                                       "scope": "scheduled A1/A2 primary source members with valid finding references"},
        "direct_documentation": {"numerator": len(direct_documented & scoped), "denominator": len(scoped),
                                 "percent": coverage,
                                 "scope": "browsable snapshot members with retained direct non-inventory evidence"},
        "contextual_citation_reach": {"numerator": len(documented & scoped), "denominator": len(scoped),
                                      "percent": contextual_reach,
                                      "scope": "browsable snapshot members cited by retained non-inventory claims"},
        "verified_claim_citations": {"numerator": verified, "denominator": len(traces),
                                     "scope": "retained claims with verified snapshot citations"},
        "independent_semantic_accuracy": {"status": "NOT VALIDATED", "numerator": None,
                                          "denominator": None, "scope": "independently reviewed ground truth"},
    }
    summary["coverage_dimensions"]["source_processing"] = {}
    for role in ("A1", "A2"):
        totals = (analysis or {}).get(role, {}).get("metrics", {}).get("source_processing", {}).get("summary")
        measured = isinstance(totals, dict)
        totals = totals if measured else {}
        summary["coverage_dimensions"]["source_processing"][role] = {
            "status": "MEASURED" if measured else "NOT_MEASURED",
            "numerator": totals.get("files_processed"), "denominator": totals.get("files_eligible"),
            "spans_submitted": totals.get("spans_submitted"), "spans_expected": totals.get("spans_expected"),
            "scope": "files and evidence spans scheduled for this analyst"}
    summary["gates"] = quality_gates(len(author["claims"]), len(claims), verified, files, analysis_scope, analyzed,
                                     {**provenance, "snapshot_files": snapshot_count})
    summary["comparable_scope"] = {"eligible": len(comparable), "analyzed": len(comparable & analyzed),
                                    "documented": len(comparable & documented)}
    summary["relationship_provenance"] = dict(Counter(edge.get("provenance", "deterministic discovery") for edge in edges))
    summary["review_repairs"] = review.get("repair_metrics", {})
    # Resolve against actual survivors after review, replacements and SQL filtering.
    prior = [(analysis or {}).get(role, {}) for role in ("A1", "A2")]
    lineage = reconcile_claims(
        prior, author["claims"], merged=merged, rejected=rejected, survivors=eligible_ids.intersection(claim_lookup),
        merge_targets=merge_targets,
        lineage=author.get("metrics", {}).get("validation", {}).get("claim_lineage", []))
    summary["claim_lineage"] = lineage
    dispositions = Counter(row["disposition"] for row in lineage)
    preserved = dispositions["retained"] + dispositions["merged"]
    summary["a3_preservation"] = {"retained": dispositions["retained"], "merged": dispositions["merged"],
                                  "rejected": dispositions["rejected"], "unresolved": dispositions["unresolved"],
                                  "numerator": preserved, "denominator": len(lineage),
                                  "ratio": round(preserved / len(lineage), 4) if lineage else None,
                                  "scope": "A1/A2 upstream claims, including equivalent claims"}
    summary["merged_claims"] = {key: target for key, target in merged.items() if target in claim_lookup}
    gaps = list(dict.fromkeys([*gaps, *(row["gap"] for row in lineage if row["gap"])]))
    refinement = author.get("metrics", {}).get("material_refinement", {})
    summary["evidence_closure"] = {
        "direct_evidence_repaired": sorted(
            ({*repaired_callers, *historical_repairs, *verified_declarations, *refinement.get("direct_evidence_repaired", [])}) &
            {claim["id"] for claim in claims if claim["semantic_review"] != "qualified"}),
        "claim_replacements": [*refinement.get("claim_replacements", []), *observations],
    }
    summary["semantic_regression"] = {"historical_associations": association_audit,
                                      "independent_semantic_validation": "not validated"}
    summary["omission_recovery"] = review.get("omission_recovery", {})
    summary["rejected_candidate_dispositions"] = {"evidence or review": len(rejected)} if rejected else {}
    summary.update(functional_features=sum(row["name"] != "Functionality unresolved" for row in features),
                   record_layouts=len(layouts), declared_fields=sum(len(record["fields"]) for record in layouts))
    if sources is not None:
        summary["analysis_input"] = "original source"
        summary["analysis_groups"] = len(scoped)
        summary["claims_by_certainty"] = dict(Counter(c["certainty"] for c in claims))
    sections = []
    for section in SECTIONS:
        key = section["id"]
        selected = [c for c in claims if c["section"] == key]
        if key in {"programs", "rules"}:
            incomplete = sum(not (c.get("feature") and c.get("heading")) for c in selected)
            if incomplete:
                gaps.append(f'{incomplete} entries in {section["title"]} lack a verified feature or unit title.')
        derived = (key in {"quality", "traceability", "risks"} or key == "inventory" and file_count > 0
                   or key == "structures" and bool(layouts)
                   or key == "database" and any(row["kind"] in DATABASE_KINDS for row in layouts))
        sections.append({**section, "status": "available" if selected or derived else "insufficient evidence",
                         "evidence_state": "available" if selected or derived else (
                             "not found in supplied source" if key == "screens" and not any(
                                 row["kind"] == "Display file" for row in files.values()) else "insufficient evidence"),
                         "claims": selected, "reason": "" if selected or derived else
                         "The approved export and verified analysis do not establish this subject."})
    doc = {"schema": "1.0", "application": project["name"], "source_sha256": discovery["archive_sha256"],
            "sections": sections, "inventory": list(files.values()), "edges": edges,
            "traceability": traces, "quality": summary, "review_issues": issues, "gaps": gaps,
            "features": features, "feature_associations": associations, "record_layouts": layouts, "provenance": provenance,
            "analyst_findings": analyst_records}
    repository_manifest = (analysis or {}).get("repository_manifest") or discovery.get("repository_manifest")
    if repository_manifest:
        doc["repository_manifest"] = repository_manifest
    if discovery.get("dependency_graph"):
        from .repository_manifest import dependency_graph
        doc["dependency_graph"] = dependency_graph({**discovery, "edges": edges})
        doc["dependency_graph"]["reconciled_dependencies"] = (analysis or {}).get(
            "dependency_graph", {}).get("reconciled_dependencies", {"A1": [], "A2": []})
        before = {(row["source"], row["category"], row["symbol"], site["line"]): row
                  for row in (analysis or {}).get("dependency_graph", {}).get("edges", [])
                  for site in row.get("sites", [{"line": row["line"]}])}
        after = {(row["path"], row["category"], row["target"], row["start"]): row for row in edges}
        doc["dependency_relationship_changes"] = [
            {"source": key[0], "category": key[1], "target": key[2], "line": key[3],
             "analysis_resolution": old.get("resolution"),
             "assembly_resolution": after.get(key, {}).get("resolution", "not retained"),
             "reason": after.get(key, {}).get("resolution_basis") or
                       after.get(key, {}).get("origin_verification") or
                       "source statement or citation was not retained by assembly"}
            for key, old in sorted(before.items())
            if key not in after or old.get("resolution") != after[key].get("resolution")]
    from .calculations import calculation_sites, published_notes
    if original is not None:
        doc["calculation_sites"] = redact_record([
            site for path in original.index()
            for site in calculation_sites(path, original.paths[path]["kind"], original.lines(path))
        ])
    doc["calculation_documentation"] = redact_record(published_notes(author.get("calculation_documentation", [])))
    doc["calculation_gaps"] = redact_record(author.get("calculation_gaps", []))
    if "canonical_operations" in author:
        from .operation_model import reconcile_operation_relationships, supporting_sql_views

        canonical = author["canonical_operations"]
        if original is not None:
            lines = {path: original.lines(path) for path in original.index()}
            canonical = reconcile_operation_relationships(canonical, [*discovery["edges"], *edges], lines)
            canonical["supporting_definitions"] = supporting_sql_views(doc["inventory"], lines, doc["calculation_sites"])
        doc["canonical_operations"] = canonical
    doc["data_access"], doc["field_usage"], doc["screen_formats"] = source_references(doc, original)
    if sources is not None:
        ledger = doc["source_coverage_ledger"] = coverage_ledger(discovery, sources, claims)
        program_status = {row["path"]: row for row in ledger}
        from .material_obligations import material_obligation_report
        material = {role: material_obligation_report(role, (analysis or {}).get(role, {}), discovery,
                                                     repository_manifest)
                    for role in ("A1", "A2")}
        summary["outstanding_material_obligations"] = {
            role: material[role]["outstanding"] for role in ("A1", "A2")}
        summary["outstanding_responsibilities"] = {
            role: [row for row in (analysis or {}).get(role, {}).get("metrics", {}).get("validation", {}).get("obligations", [])
                   if row.get("status") == "UNRESOLVED"]
            for role in ("A1", "A2")}
        doc["member_coverage"] = [{"path": path, "kind": files[path]["kind"], "discovered": True,
                                  "analysis_scheduled": path in analysis_scope, "has_analysis_finding": path in analyst_findings,
                                  "authoring_candidate": "authored" in reviewed_sources[path],
                                  "reviewed": "reviewed" in reviewed_sources[path],
                                  "repair_reviewed": "repair reviewed" in reviewed_sources[path],
                                  "retained": path in direct_documented, "contextually_cited": path in documented,
                                  "completeness": program_status.get(path),
                                  "material_obligations": {role: material[role]["members"].get(path, {
                                      "status": "NOT_MEASURED" if material[role]["status"] == "NOT_MEASURED"
                                      else "not_applicable", "expected": 0, "supported": 0, "unresolved": 0})
                                      for role in ("A1", "A2")},
                                  "independent_validation": "not validated"} for path in sorted(scoped)]
        strict = [c for c in claims if c["section"] in {"programs", "rules"}]
        direct = {row["claim_id"] for row in traces if any(ref.get("assertion_support") or any(
            loc["role"] == "direct" for loc in ref.get("locations", [])) for ref in row["evidence"])}
        len_direct = sum(c["id"] in direct and c["semantic_review"] != "qualified" for c in strict)
        summary["gates"]["program_rule_direct_evidence"] = {
            "status": "NOT APPLICABLE" if not strict else "PASS" if len_direct / len(strict) >= .9 else "FAIL",
            "numerator": len_direct, "denominator": len(strict), "target": .9,
            "method": "Retained findings with direct implementation coordinates or verified declarations for signature assertions."}
        for key, rows in (("program_responsibilities", ledger), ("critical_candidate_responsibilities",
                            [row for row in ledger if row["critical_candidate"]])):
            if key == "critical_candidate_responsibilities":
                covered = sum(row["classification"] == "Complete" and
                              row["material_covered"] == row["material_applicable"] for row in rows)
            else:
                covered = sum(row["classification"] in {"Complete", "Substantially Complete"} for row in rows)
            summary["gates"][key] = {"status": "NOT APPLICABLE" if not rows else "PASS" if covered / len(rows) >= (
                                         1 if key == "critical_candidate_responsibilities" else .9) else "FAIL",
                                     "numerator": covered, "denominator": len(rows),
                                     "target": 1 if key == "critical_candidate_responsibilities" else .9,
                                     "method": "All material responsibilities in critical candidates."
                                     if key == "critical_candidate_responsibilities" else
                                     "Complete and substantially complete programs under functional-block validation."}
        for name, rows, target in (("material_blocks",
                [block for row in ledger for block in row["functional_blocks"] if block["materiality"] in {"critical", "significant"}], .9),
                ("critical_material_blocks", [block for row in ledger for block in row["functional_blocks"]
                                              if block["materiality"] == "critical"], 1)):
            covered = sum(row["covered"] for row in rows)
            summary["gates"][name] = {"status": "NOT APPLICABLE" if not rows else "PASS" if covered / len(rows) >= target else "FAIL",
                                      "numerator": covered, "denominator": len(rows), "target": target,
                                      "method": "Evidence-qualified functional blocks, independent accuracy tracked separately."}
        summary["program_classifications"] = dict(Counter(row["classification"] for row in ledger))
    doc["risk_register"] = risk_register(doc, rejected, provenance)
    doc["risk_groups"] = consolidate_risks(doc["risk_register"], features)
    summary["risk_groups"] = len(doc["risk_groups"])
    doc["rules"] = {}
    by_claim = {row["claim_id"]: row for row in traces}
    for claim in claims:
        if claim["section"] in {"programs", "rules"}:
            direct = [(ref["path"], loc["start"], loc["end"]) for ref in by_claim[claim["id"]]["evidence"]
                      for loc in ref["locations"] if loc["role"] == "direct"]
            detail = claim.get("detail") or {}
            identity = sorted(set(direct)) + (detail.get("branches") or [claim.get("heading")]) if direct else [claim["text"]]
            prefix = "rule" if claim["section"] == "rules" else "functional-block"
            ident = distinct_id(stable_id(prefix, *identity), claim)
            if claim["section"] == "programs":
                claim["functional_block_id"] = ident
                continue
            claim["rule_id"] = ident
            row = doc["rules"].setdefault(ident, {"id": ident, "heading": claim.get("heading"), "claim_ids": [],
                                                  "implementations": [], "classification": (claim.get("detail") or {}).get("kind")})
            row["claim_ids"].append(claim["id"])
            row["implementations"] = sorted(set(row["implementations"]) |
                                            {ref["path"] for ref in by_claim[claim["id"]]["evidence"]})
    model = doc["developer_maintenance"] = developer_index(doc, original)
    if original is not None and doc.get("canonical_operations"):
        from .functional_workflows import build_workflows
        from .workflow_prerequisites import project_preconditions

        doc["functional_workflows"] = build_workflows(doc, original, discovery)
        doc["workflow_narratives"] = {row["id"]: note for row in doc["functional_workflows"]
                                       if (note := author.get("workflow_narratives", {}).get(row["id"]))
                                       and note["graph_sha256"] == digest(encode(row["graph"]))}
        doc["workflow_prerequisites"] = project_preconditions(doc["functional_workflows"], original)
    focus = defaultdict(set)
    for site in model["troubleshooting"]:
        for ident in [*site["rules"], *site["programs"]]:
            focus[ident, site["path"]].add(site["result_line"])
    for trace in traces:
        for ref in trace["evidence"]:
            lines = focus[trace["claim_id"], ref["path"]]
            direct = {loc["start"] for loc in ref["locations"] if loc["role"] == "direct"}
            ref["precise_lines"] = sorted(direct | {line for line in lines if ref["start"] <= line <= ref["end"]})
            if not ref["locations"] and ref["precise_lines"]:
                ref["evidence_role"] = "Direct branch evidence"
    summary["gates"]["documentation_coverage"] = {
        "status": "PASS" if scoped and coverage >= 95 else "FAIL" if scoped else "NOT APPLICABLE",
        "numerator": len(direct_documented & scoped), "denominator": len(scoped), "target": .95,
        "method": "Browsable snapshot members with retained direct non-inventory evidence. Critical program coverage also requires review.",
    }
    summary["gates"]["blocking_findings"] = {
        "status": "FAIL" if blocked else "PASS", "numerator": len(blocked), "denominator": None, "target": 0,
        "method": "Candidate assertions blocked by evidence checks. Independent release-defect triage is separate.",
    }
    return doc


def esc(value):
    return html.escape(str(value), quote=True)


@dataclass(frozen=True)
class Link:
    href: str
    label: str

    def html(self):
        return f'<a href="{esc(self.href)}">{esc(self.label)}</a>'


def table(headers, rows, row_ids=None):
    def render_row(index, row):
        anchor = f' id="{esc(row_ids[index])}"' if row_ids is not None else ""
        cells = "".join(f"<td>{value.html() if isinstance(value, Link) else esc(value)}</td>" for value in row)
        return f"<tr data-search{anchor}>{cells}</tr>\n"

    return ("<table><thead><tr>" + "".join(f"<th>{esc(h)}</th>" for h in headers) +
            "</tr></thead><tbody>" + "".join(render_row(index, row) for index, row in enumerate(rows)) + "</tbody></table>")


def source_asset(path):
    from .module_site import source_key

    return f"{source_key(path)}.html"


CODE_TOKEN = re.compile(r"'(?:[^']|'')*'|\"(?:[^\"]|\"\")*\"|//.*|--.*|\*>.*|"
                        r"\b(?:DCL-[A-Z]+|END-[A-Z]+|IF|ELSE|ENDIF|CALL|PGM|PARM|MONMSG|"
                        r"SELECT|INSERT|UPDATE|DELETE|CREATE|TABLE|JOIN|CHAIN|READE|WRITE|"
                        r"MOVE|PERFORM|COPY|RETURN|EXEC|SQL|COMMIT|ROLLBACK)\b", re.I)


def highlighted(line):
    parts = []
    offset = 0
    for token in CODE_TOKEN.finditer(line):
        parts.append(esc(line[offset:token.start()]))
        css = "syntax-comment" if token[0].startswith(("//", "--", "*>")) else "syntax-token"
        parts.append(f'<span class="{css}">{esc(token[0])}</span>')
        offset = token.end()
    return "".join([*parts, esc(line[offset:])])


def consolidated_graph(edges, section, inventory, layouts=()):
    rows = {row["path"]: row for row in inventory}
    nodes = {}
    connections = {}

    def register(path, layout=None):
        row = rows.get(path, {})
        label = layout["name"] if layout else row.get("member") or Path(path).stem
        library = row.get("library")
        kind = row.get("kind", "")
        if layout:
            identity = "SQL:" + (label if "." in label else path + "/" + label).upper()
        else:
            identity = "/".join((library.upper(), label.upper(), kind)) if library else path
        node = nodes.setdefault(identity, {"path": path, "paths": [], "id": "n" + digest(identity.encode())[:32],
                                           "member": label, "library": library, "kind": kind})
        if path not in node["paths"]:
            node["paths"].append(path)
        if layout:
            node["layout"] = layout["id"]
        return node

    def connect(source_id, target_id, category, ref):
        connection = connections.setdefault((source_id, target_id, category),
                                            {"source": source_id, "target": target_id, "type": category, "evidence": []})
        if ref not in connection["evidence"]:
            connection["evidence"].append(ref)

    for edge in edges:
        category = edge["category"]
        source, target = edge["path"], edge["resolved"]
        if not target or category == "build member":
            continue
        if section == "database" and not (category in {"logical file base", "SQL constraint"}
                                           or rows.get(target, {}).get("kind") in DATABASE_KINDS):
            continue
        if section == "batch" and not (rows.get(source, {}).get("kind") == "CL"
                                       and category in {"program call", "program invocation"}):
            continue
        if section == "architecture" and category not in {
                "program invocation", "program call", "logical file base", "batch", "interface", "copybook"}:
            continue
        if section == "processing" and category not in {"program invocation", "program call", "batch"}:
            continue
        if section == "integration" and category not in {"interface", "logical file base", "SQL read", "SQL insert",
                                                          "SQL update", "SQL delete", "record I/O"}:
            continue
        if section == "screens" and category != "display operation":
            continue
        source_id, target_id = register(source)["id"], register(target)["id"]
        ref = {"path": source, "line": edge["start"], "id": edge.get("claim_id") or edge["id"],
               "certainty": edge.get("certainty"), "resolution": edge["resolution"],
               "source_evidence": edge.get("evidence", [])}
        connect(source_id, target_id, category, ref)
    unresolved = []
    if section == "database":
        known = {}
        for layout in layouts:
            if layout["kind"] == "Db2 SQL":
                node = register(layout["path"], layout)
                names = (layout["name"], layout["name"].split(".")[-1])
            elif layout["kind"] in DATABASE_KINDS:
                node = register(layout["path"])
                names = (node["member"],)
                if node["library"]:
                    names += (node["library"] + "/" + node["member"], node["library"] + "." + node["member"])
            else:
                continue
            for name in names:
                known.setdefault(name.upper(), {})[node["id"]] = node
        for layout in layouts:
            if layout["kind"] not in DATABASE_KINDS:
                continue
            source = register(layout["path"], layout if layout["kind"] == "Db2 SQL" else None)
            for reference in layout["references"]:
                matches = known.get(reference["target"].upper(), {})
                ref = {"path": layout["path"], "line": reference["line"], "id": layout["id"],
                       "certainty": "observed", "resolution": "declared reference"}
                if len(matches) == 1:
                    category = {"SQL view": "view source", "SQL index": "index base"}.get(
                        layout.get("object_kind"), "SQL constraint" if layout["kind"] == "Db2 SQL" else "logical file base")
                    connect(source["id"], next(iter(matches)), category, ref)
                else:
                    unresolved.append({**ref, "target": reference["target"], "matches": len(matches)})
    return {"nodes": list(nodes.values()), "connections": list(connections.values()), "unresolved": unresolved}


def dot_source(graph):
    lines = ['digraph IBM_i {', 'rankdir=LR; graph [bgcolor="transparent",nodesep=.35,ranksep=.65];',
             'node [shape=box,style="rounded,filled",fillcolor="#e8f5fb",color="#4c7894",fontname="Helvetica"];']
    for node in graph["nodes"]:
        label = "/".join(filter(None, (node["library"], node["member"])))
        label += "\n" + node["kind"] if node["kind"] else ""
        target = f', URL={json.dumps(node["url"])}, target="_top"' if node.get("url") else ""
        appearance = "".join(f", {key}={json.dumps(node[key])}" for key in ("shape", "fillcolor") if node.get(key))
        lines.append(f'{node["id"]} [label={json.dumps(label, ensure_ascii=False)}, '
                     f'tooltip={json.dumps(node["path"], ensure_ascii=False)}{target}{appearance}];')
    for edge in graph["connections"]:
        lines.append(f'{edge["source"]} -> {edge["target"]} [label={json.dumps(edge["type"])}];')
    return "\n".join([*lines, "}"])


def component_view(edges, inventory, display_edges):
    groups = {
        "CL": "CL orchestration", "RPG": "RPG processing", "RPGLE": "RPG processing",
        "SQLRPGLE": "RPG processing", "COBOL": "COBOL processing", "Display file": "5250 screens",
        "Printer file": "Reports and spool output", "Physical file": "Db2 data",
        "Logical file": "Db2 data", "Db2 SQL": "Db2 data", "DDS": "Db2 data",
        "Copybook": "Shared definitions", "Binder": "Shared definitions",
    }
    kinds = {row["path"]: groups.get(row["kind"]) for row in inventory}
    categories = {"program call": "Calls", "program invocation": "Calls", "copybook": "Includes",
                  "SQL read": "Reads", "SQL insert": "Writes", "SQL update": "Writes", "SQL delete": "Writes",
                  "display operation": "Displays", "logical file base": "Uses base", "record I/O": "Accesses"}
    connections = set()
    for row in [*edges, *display_edges]:
        source, target = kinds.get(row["path"]), kinds.get(row["resolved"])
        if source and target and source != target and row["category"] in categories:
            connections.add((source, target, categories[row["category"]]))
    nodes = {name: "n" + digest(name.encode())[:16] for name in sorted({k for row in connections for k in row[:2]})}
    return {"nodes": [{"id": ident, "member": name, "path": name, "library": "", "kind": ""}
                      for name, ident in nodes.items()],
            "connections": [{"source": nodes[left], "target": nodes[right], "type": label}
                            for left, right, label in sorted(connections)]}


class AssetLinks(HTMLParser):
    def __init__(self, data):
        super().__init__()
        self.ids = set()
        self.references = []
        self.feed(data.decode())

    def handle_starttag(self, tag, attrs):
        for name, value in attrs:
            if name == "id":
                if value in self.ids:
                    raise ValueError("A documentation page contains a duplicate anchor.")
                self.ids.add(value)
            if name in {"href", "src"} and value:
                self.references.append(value)


def validate_links(assets):
    from posixpath import dirname, join, normpath

    pages = {name: AssetLinks(data) for name, data in assets.items()
             if name.endswith(".html")}
    for name, page in pages.items():
        for reference in page.references:
            url = urlsplit(reference)
            if "navtreedata.js" in assets and url.scheme in {"https", "javascript"} and (
                    url.netloc == "www.doxygen.org" or url.scheme == "javascript"):
                continue
            target = normpath(join(dirname(name), url.path)) if url.path else name
            if (url.scheme or url.netloc or target not in assets
                    or url.fragment and (target not in pages or url.fragment not in pages[target].ids)):
                raise ValueError(f"Broken documentation link in {name}: {reference}")
    return sum(len(page.references) for page in pages.values())


def run_renderer(command, cwd):
    from .progress import report
    report("renderer_started", renderer="Doxygen" if command[-1] == "Doxyfile" else "Graphviz")
    result = subprocess.run(command, cwd=cwd, capture_output=True, timeout=120)
    if result.returncode:
        raise RuntimeError(f"Documentation renderer {Path(command[0]).name} failed (exit {result.returncode}).")



class _BrowsableSources(Mapping):
    """Expose numbered redacted lines without retaining all decoded members."""
    def __init__(self, snapshot):
        self.paths = {path: member for path, member in snapshot.paths.items() if member.get("line_count")} if snapshot else {}

        @lru_cache(maxsize=4)
        def load(path):
            lines = redact_lines(snapshot.lines(path), structural=self.paths[path]["kind"] in PROGRAMS)
            return dict(enumerate(lines, 1))

        self.load = load

    def __iter__(self):
        return iter(self.paths)

    def __len__(self):
        return len(self.paths)

    def __contains__(self, path):
        return path in self.paths

    def __getitem__(self, path):
        if path not in self.paths:
            raise KeyError(path)
        return self.load(path)


class _PackageAssets(MutableMapping):
    """Spool large rendered assets under opaque local names for the lifetime of one package."""
    def __init__(self, root):
        self.root = root
        self.entries = {}

    def __iter__(self):
        return iter(self.entries)

    def __len__(self):
        return len(self.entries)

    def __getitem__(self, name):
        value = self.entries[name]
        return value if isinstance(value, bytes) else value.read_bytes()

    def __delitem__(self, name):
        value = self.entries.pop(name)
        if not isinstance(value, bytes):
            value.unlink()

    def __setitem__(self, name, value):
        from .config import MIN_FREE
        if self.root is not None and len(value) >= 16384:
            if shutil.disk_usage(self.root).free < MIN_FREE + len(value):
                raise ValueError("Insufficient documentation staging space.")
            path = self.root / digest(name.encode())
            path.write_bytes(value)
            self.entries[name] = path
        else:
            self.entries[name] = value


def package(doc, snapshot=None, *, prepare_only=False, approved_dox=None, output=None):
    from tempfile import TemporaryDirectory
    from contextlib import nullcontext
    scope = (TemporaryDirectory(dir=output.parent if output is not None else None, prefix="assets-")
             if prepare_only or output is not None else nullcontext())
    with scope as root:
        return _package(doc, snapshot, prepare_only, approved_dox, output, _PackageAssets(Path(root) if root else None))


def _package(doc, snapshot, prepare_only, approved_dox, output, assets):
    from .module_site import BusinessSite, file_key, render_doxygen

    members, runbook, _ = build_reference(doc, snapshot)
    from .dsi import build_dsi, structure_graph
    dsi = build_dsi(doc, members, snapshot) if snapshot is not None else {
        "data_structure_catalog": {"schema": "dsi-01/v1", "structures": []},
        "interface_catalog": {"schema": "dsi-01/v1", "interfaces": []},
        "field_lineage": {"schema": "dsi-01/v1", "mappings": []},
        "data_relationship_validation": {"schema": "dsi-01/v1", "status": "NOT VALIDATED", "issues": [],
                                         "relationships": [], "counts": {}}}
    doc.update(dsi)
    doc["quality"]["dsi_01"] = dsi["data_relationship_validation"]
    sources = _BrowsableSources(snapshot)
    for trace in doc["traceability"]:
        for ref in trace["evidence"]:
            lines = sources.get(ref["path"], {})
            ref["excerpt"] = "\n".join(lines[number] for number in range(ref["start"], ref["end"] + 1)
                                       if number in lines)[:1200] or None
    interface_findings = compare_signatures(members, snapshot)
    doc["maintenance"] = {"index": "technical_reference.html", "interfaces": "technical_reference.html#routines",
                          "operations": "maintenance_guidance.html", "members": list(members.values()),
                          "runbook": runbook, "interface_findings": interface_findings,
                          "troubleshooting": "maintenance_guidance.html#outcomes"}
    doc["quality"]["maintenance"] = {"objects": len(members), "symbols": sum(len(row["symbols"]) for row in members.values()),
                                     "contracts": sum(len(row["contracts"]) for row in members.values()),
                                     "operations": len(runbook)}
    doc["relationship_views"] = {}
    model = doc.get("developer_maintenance") or developer_index(doc, snapshot)
    provenance = doc.get("provenance", {})
    with _package_workdir(provenance.get("run_id"), provenance.get("revision")) as temp:
        dot = shutil.which(os.getenv("GRAPHVIZ_DOT", "dot"))
        doxygen = shutil.which(os.getenv("DOXYGEN_PATH", "doxygen"))
        if not doxygen:
            raise RuntimeError("Doxygen is required to generate the business-module documentation.")
        if MODE == "azure" and not dot:
            raise RuntimeError("Graphviz is required in the Azure processing image.")
        graph_names = set()
        er = model["database"]
        if er["entities"]:
            logical = {"nodes": [{"id": row["id"].replace("-", "_"), "member": row["label"], "library": None,
                                  "path": row["path"], "kind": row["format"],
                                  "url": f'{file_key(row["path"])}.html' if row["path"] in members else None}
                                 for row in er["entities"]],
                       "connections": [{**row, "source": row["source"].replace("-", "_"),
                                        "target": row["target"].replace("-", "_")} for row in er["relationships"]]}
            assets["logical-data.dot"] = dot_source(logical).encode()
            if dot:
                (temp / "logical-data.dot").write_bytes(assets["logical-data.dot"])
                run_renderer([dot, "-Tsvg", "logical-data.dot", "-o", "logical-data.svg"], temp)
                assets["logical-data.svg"] = (temp / "logical-data.svg").read_bytes()
                graph_names.add("logical-data")
        screen_edges = [{"path": row["program"], "resolved": row["target_path"], "target": row["target"],
                         "start": row["line"], "category": "display operation", "resolution": "export candidate",
                         "id": f'{row["program"]}:{row["line"]}'}
                        for row in doc.get("data_access", []) if row["operation"] == "display" and row["target_path"]]
        boundaries = component_view(doc["edges"], doc["inventory"], screen_edges)
        if boundaries["connections"]:
            assets["component-boundaries.dot"] = dot_source(boundaries).encode()
            if dot:
                (temp / "component-boundaries.dot").write_bytes(assets["component-boundaries.dot"])
                run_renderer([dot, "-Tsvg", "component-boundaries.dot", "-o", "component-boundaries.svg"], temp)
                assets["component-boundaries.svg"] = (temp / "component-boundaries.svg").read_bytes()
                graph_names.add("component-boundaries")
        for section in ("architecture", "processing", "database", "integration", "batch", "screens"):
            graph = consolidated_graph(screen_edges if section == "screens" else doc["edges"],
                                       section, doc["inventory"], doc["record_layouts"])
            node_ids = {node["id"] for node in graph["nodes"]}
            if len(node_ids) != len(graph["nodes"]) or any(
                    edge["source"] not in node_ids or edge["target"] not in node_ids or not edge["evidence"]
                    for edge in graph["connections"]):
                raise ValueError("Relationship graph does not reconcile with its supporting references.")
            doc["relationship_views"][section] = graph
            if not graph["connections"]:
                continue
            for node in graph["nodes"]:
                if node["path"] in members:
                    node["url"] = f'{file_key(node["path"])}.html'
            name = f"{section}.dot"
            assets[name] = dot_source(graph).encode()
            if dot:
                (temp / name).write_bytes(assets[name])
                run_renderer([dot, "-Tsvg", name, "-o", f"{section}.svg"], temp)
                assets[f"{section}.svg"] = (temp / f"{section}.svg").read_bytes()
                graph_names.add(section)
        dsi_graph = structure_graph(doc, dsi)
        for node in dsi_graph["nodes"]:
            node["url"] = f'{file_key(node["path"])}.html' if node["path"] in members else None
        if dsi_graph["connections"]:
            doc["relationship_views"]["data_structures"] = dsi_graph
            assets["data-structures.dot"] = dot_source(dsi_graph).encode()
            if dot:
                (temp / "data-structures.dot").write_bytes(assets["data-structures.dot"])
                run_renderer([dot, "-Tsvg", "data-structures.dot", "-o", "data-structures.svg"], temp)
                assets["data-structures.svg"] = (temp / "data-structures.svg").read_bytes()
                graph_names.add("data-structures")
        if {claim["id"] for section in doc["sections"] for claim in section["claims"]} != {
                trace["claim_id"] for trace in doc["traceability"]}:
            raise ValueError("Documentation claims and traceability records do not reconcile.")
        site = BusinessSite(doc, members, sources, graph_names, bool(dot), snapshot=snapshot)
        site.readiness = doc["quality"].get("repository_completeness", {}).get("publication_readiness")
        dox_review = render_doxygen(site, temp, doxygen, dot, assets,
                                    prepare_only=prepare_only, approved_dox=approved_dox)
        if prepare_only:
            return dox_review
        doc["site"] = "site-model.json"
        page_map = json.loads(assets["doxygen-page-map.json"])
        flow = {"schema": "artifact-flow/v1", "run_id": doc.get("provenance", {}).get("run_id"),
                "revision": doc.get("provenance", {}).get("revision"),
                "source_sha256": doc["source_sha256"],
                "stages": [
                    {"stage": "A1_program_analysis", "artifact": "analysis/A1-data.json"},
                    {"stage": "A2_data_integration_analysis", "artifact": "analysis/A2-data.json"},
                    {"stage": "A3_documentation", "artifact": "documentation.json"},
                    {"stage": "Doxygen_input", "artifact": "doxygen-input/documentation.dox", "page_map": "doxygen-page-map.json"},
                    {"stage": "Graphviz_diagrams", "artifacts": sorted(name for name in assets if name.endswith((".dot", ".svg")))},
                    {"stage": "Doxygen_HTML", "artifacts": sorted(name for name in assets if name.endswith(".html"))},
                    {"stage": "review_bundle", "artifact": "bundle-manifest.json"},
                ],
                "section_mapping": [{"section": section["title"], "page": page["html"],
                                     "anchors": [item["anchor"] for item in page["sections"]]}
                                    for page in page_map["pages"] for section in page["sections"]],
                "limitations": ["A1/A2 references are logical phase artifact names; storage-specific keys are in the execution trace."]}
        assets["artifact-flow.json"] = encode(flow)
        doc["quality"]["renderers"] = {"html": "Business-module Doxygen reference", "doxygen": True,
                                        "graphviz": bool(dot), "diagrams": sorted(graph_names | {
                                            name[:-4] for name in assets if name.endswith(".svg") and
                                            name[:-4] in site.module_diagrams})}
        if "source_coverage_ledger" in doc:
            assets["source-coverage-ledger.json"] = encode(doc["source_coverage_ledger"])
            assets["member-coverage-ledger.json"] = encode(doc["member_coverage"])
        if doc.get("quality", {}).get("repository_completeness"):
            assets["pre-a3-completeness.json"] = encode(doc["quality"]["repository_completeness"])
        if doc.get("repository_manifest"):
            assets["repository-manifest.json"] = encode(doc["repository_manifest"])
        if doc.get("dependency_graph"):
            assets["dependency-graph.json"] = encode(doc["dependency_graph"])
        assets["data-structure-catalog.json"] = encode(doc["data_structure_catalog"])
        assets["interface-catalog.json"] = encode(doc["interface_catalog"])
        assets["field-lineage.json"] = encode(doc["field_lineage"])
        assets["data-relationship-validation.json"] = encode(doc["data_relationship_validation"])
        assets["documentation.schema.json"] = (ROOT / "blueprints/golden/schema.json").read_bytes()
        assets["dependency-reconciliation.json"] = encode({
            "counts": dict(Counter(row["resolution"] for row in doc["edges"])),
            "methods": dict(Counter(row.get("resolution_basis", "existing discovery") for row in doc["edges"])),
            "independent_precision_and_recall": "not validated",
            "unresolved_by_identity": dict(Counter(row.get("target_classification", "structural candidate")
                for row in doc["edges"] if row["resolution"] != "export candidate")),
            "relationships": [{**row, "runtime_verification_required": bool(row.get("resolved"))}
                              for row in doc["edges"]],
            "analysis_to_assembly_changes": doc.get("dependency_relationship_changes", []),
        })
        assets["documentation.json"] = b""
        assets["bundle-manifest.json"] = b""
        doc["quality"]["validated_links"] = validate_links(assets)
        doc["quality"]["site"] = {"pages": len(site.pages), "business_modules": len(site.modules),
                                  "file_references": len(members), "browsable_members": len(sources)}
        doc["quality"]["site"]["contract_statuses"] = dict(Counter(row["status"] for row in site.contracts_assessed))
        journeys = json.loads(assets["maintenance-journeys.json"])["entries"]
        complete_paths = sum(row["structural_path_present"] for row in journeys)
        doc["quality"]["site"]["partial_maintenance_journeys"] = len(journeys) - complete_paths
        doc["quality"]["site"]["complete_maintenance_journeys"] = complete_paths
        doc["quality"].setdefault("gates", {})["internal_links"] = {
            "status": "PASS", "numerator": doc["quality"]["validated_links"],
            "denominator": doc["quality"]["validated_links"], "target": 1,
            "method": "Local asset and anchor validation across Doxygen HTML pages.",
        }
        gates = doc["quality"]["gates"]
        site_model = json.loads(assets["site-model.json"])
        assets["source-document-traceability.json"] = encode(traceability_sidecar(
            doc, site.claim_destinations, assets))
        doc["quality"]["traceability_sidecar"] = "source-document-traceability.json"
        reference_paths = {row["path"] for row in site_model["files"] if row["reference"] in assets}
        browsable_paths = {row["path"] for row in site_model["files"] if row["source"] in assets}
        expected_files = {row["path"] for row in doc["inventory"]}
        expected_browsable = set(sources)
        contracts = [row for row in site.contracts_assessed if row["status"] != "not applicable"]
        for name, covered, total, method in (
            ("file_reference_coverage", len(reference_paths & expected_files), len(expected_files),
             "Generated File References reconciled to the source inventory."),
            ("authorized_source_browsing", len(browsable_paths & expected_browsable), len(expected_browsable),
             "Generated source views reconciled to browsable snapshot members."),
            ("applicable_contracts_assessed", sum(bool(row.get("status") and row.get("validation")) for row in contracts),
             len(contracts), "Applicable and undetermined contract records have an assessment."),
        ):
            gates[name] = {"status": "NOT APPLICABLE" if not total else "PASS" if covered == total else "FAIL",
                           "numerator": covered, "denominator": total, "target": 1, "method": method}
        diagram_targets = json.loads(assets["diagram-links.json"])["verified_links"]
        gates["diagram_navigation"] = {"status": "PASS" if diagram_targets else "NOT APPLICABLE",
                                      "numerator": diagram_targets, "denominator": diagram_targets, "target": 1,
                                      "method": "All rendered Graphviz navigation URLs and anchors passed validation."}
        claims = {row["id"]: row for section in doc["sections"] for row in section["claims"]}
        traces = {row["claim_id"]: row["evidence"] for row in doc["traceability"]}
        critical_blocks = defaultdict(list)
        for row in doc.get("source_coverage_ledger", []):
            critical_blocks[row["path"]].extend(block for block in row["functional_blocks"]
                                                if block["materiality"] == "critical")
        modules = defaultdict(list)
        for module in site.modules:
            for ident in module["claims"]:
                modules[ident].append(module["name"])
        critical_rules, supported_rules, missing_direct = set(), set(), []
        for ident, claim in claims.items():
            if claim["section"] not in {"programs", "rules"}:
                continue
            detail = claim.get("detail") or {}
            refs = traces.get(ident, [])
            direct = [(ref["path"], loc) for ref in refs for loc in ref.get("locations", []) if loc["role"] == "direct"]
            critical = claim["section"] == "rules" and (
                detail.get("kind") == "business policy" or any(
                    loc["start"] <= block["end"] and block["start"] <= loc["end"]
                    for path, loc in direct for block in critical_blocks[path]))
            adequate = (bool(direct) or any(ref.get("assertion_support") for ref in refs)) and claim.get("semantic_review") != "qualified"
            if critical:
                critical_rules.add(ident)
                if adequate:
                    supported_rules.add(ident)
            if not adequate:
                missing_direct.append({"id": ident, "semantic_id": claim.get("semantic_id"),
                    "assertion": claim["text"], "section": claim["section"],
                    "program_candidates": sorted({ref["path"] for ref in refs
                                                  if ref["path"] in site.members and site.members[ref["path"]]["kind"] in PROGRAMS}),
                    "modules": sorted(modules[ident]), "operation_candidate": detail.get("subfunction"),
                    "materiality": "critical" if critical else "undetermined",
                    "evidence": [{key: ref[key] for key in ("id", "path", "start", "end", "verification", "locations") if key in ref}
                                 for ref in refs],
                    "diagnosis": claim.get("evidence_qualification") or
                    "Existing citations have no verified direct implementation location.",
                    "source_sufficiency": "requires semantic review"})
        assets["direct-evidence-gaps.json"] = encode({"findings": missing_direct,
            **doc["quality"].get("evidence_closure", {}), "coverage": gates.get("program_rule_direct_evidence"),
            "independent_semantic_validation": "not validated"})
        assets["semantic-regression.json"] = encode(doc["quality"].get("semantic_regression", {}))
        complete_rules = {row["rule_id"] for row in journeys if row["structural_path_present"]}
        if doc.get("source_coverage_ledger") is not None:
            for name, passed, overall in (
                ("critical_rule_evidence", supported_rules, critical_rules),
                ("critical_rule_maintenance_journeys", complete_rules & critical_rules, critical_rules),
            ):
                gates[name] = {"status": "NOT APPLICABLE" if not overall else "PASS" if passed == overall else "FAIL",
                    "numerator": len(passed), "denominator": len(overall), "target": 1,
                    "unmet_claims": sorted(overall - passed),
                    "method": "Business policy findings and rules tied to directly observed critical functional blocks."}
        blocking_names = {"critical_candidate_responsibilities", "critical_material_blocks", "blocking_findings",
                          "internal_links", "documentation_coverage", "program_rule_direct_evidence",
                          "material_blocks", "program_responsibilities", "critical_rule_evidence",
                          "critical_rule_maintenance_journeys", "inventory_reconciliation",
                          "file_reference_coverage", "authorized_source_browsing", "applicable_contracts_assessed",
                          "diagram_navigation"}
        release_blockers = sorted(name for name in blocking_names if gates.get(name, {}).get("status") == "FAIL")
        if (raw := assets.get("workflow-prerequisite-validation.json")) and doc.get("workflow_narratives"):
            prerequisite_check = json.loads(raw)
            if prerequisite_check["status"] == "FAIL":
                release_blockers.append("workflow_prerequisite_consistency")
        if (raw := assets.get("business-rule-validation.json")) and json.loads(raw)["status"] == "FAIL":
            release_blockers.append("business_rule_catalog_consistency")
        if doc.get("rules") and not complete_paths and "critical_rule_maintenance_journeys" not in release_blockers:
            release_blockers.append("No complete rule-to-source maintenance path")
        release_report = {"readiness": "Not Ready" if release_blockers else "Maintenance Draft - Structurally Complete",
                          "blocking_deficiencies": release_blockers, "complete_structural_journeys": complete_paths,
                          "independent_semantic_validation": "not validated", "sme_approval": "pending",
                          "warnings": ["Native runtime and external bindings require verification."],
                          "assessment_scope": {"readiness": "structural review", "native_runtime": "not validated",
                                               "independent_semantic_validation": "not validated",
                                               "sme_approval": "pending"},
                          "unresolved_evidence": len(missing_direct),
                          "gate_results": {key: gates[key] for key in sorted(blocking_names & gates.keys())},
                          "functional_classifications": doc["quality"].get("program_classifications", {}),
                          "missing_material": [{"path": row["path"], "blocks": row["unresolved_locations"]}
                                               for row in doc.get("source_coverage_ledger", []) if row["unresolved_locations"]],
                          "nonmaterial_location_count": sum(len(row.get("nonmaterial_locations", []))
                              for row in doc.get("source_coverage_ledger", []))}
        doc["quality"]["release_quality"] = release_report
        assets["release-quality.json"] = encode(release_report)
        assets["documentation.json"] = encode(doc)
        assets["bundle-manifest.json"] = encode({"source_sha256": doc["source_sha256"], **doc.get("provenance", {}),
            "files": [{"path": name, "bytes": len(data), "sha256": digest(data)}
                      for name in sorted(assets) if name != "bundle-manifest.json" for data in (assets[name],)]})
    from .config import MIN_FREE
    memory = output if output is not None else io.BytesIO()
    if output is not None and shutil.disk_usage(output.parent).free < MIN_FREE + sum(map(len, assets.values())):
        raise ValueError("Insufficient documentation packaging space.")
    with ZipFile(memory, "w", ZIP_DEFLATED) as archive:
        for name in list(assets):
            data = assets.pop(name)
            with archive.open(name, "w", force_zip64=len(data) >= 2**31) as stream:
                for start in range(0, len(data), 262144):
                    stream.write(data[start:start + 262144])
    return output if output is not None else memory.getvalue()
