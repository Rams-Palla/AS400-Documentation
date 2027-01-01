"""Deterministic file and evidence-span processing ledgers for source analysis."""
from collections import defaultdict

from .repository_manifest import PROCESSED_FILES, PROCESSED_SPANS, assigned, processing_required
from .source_evidence import SPAN_COORDINATES

SPAN_IDENTITY = ("id", "sha256", *SPAN_COORDINATES)


def _processing_files(agent, sources):
    manifest = getattr(sources, "repository_manifest", {})
    if "inventory" in manifest:
        return (row for row in manifest["inventory"] if row.get("entry_type") == "file")
    # Legacy callers may construct an evidence view before a manifest exists.
    return ({"path": path, "source_type": row["kind"], "line_count": row["line_count"],
             "sha256": row.get("sha256"), "processing_roles": [agent] if assigned(sources, path, agent) else [],
             "source_evidence_status": sources.source_status(path) if hasattr(sources, "source_status") else "available",
             "evidence_spans": sources.spans(path)} for path, row in sources.paths.items())


def _span_attempts(agent, path, expected, live, file_events):
    valid = []
    for event, ref in file_events:
        span = expected.get(ref.get("id"))
        actual = live.get(ref.get("id"))
        if (span is None or actual is None or event.get("agent", agent) != agent
                or event.get("scope", path[:500]) != path[:500]
                or any(actual.get(key) != span[key] for key in SPAN_IDENTITY if key in span)
                or any(ref.get(key) != actual[key] for key in ("start", "end"))
                or any(ref[key] != actual.get(key) for key in ("sha256", "column", "end_column") if key in ref)):
            continue
        valid.append((event, ref["id"]))
    return valid


def source_processing_report(agent, sources, result, execution_events):
    """Account for accepted files and verify each required span against analyst batch outcomes."""
    events_by_path = defaultdict(list)
    for event in execution_events:
        for ref in event.get("input", {}).get("evidence_refs", []):
            events_by_path[ref.get("path")].append((event, ref))

    cited = defaultdict(set)
    claim_count = defaultdict(int)
    records = [*result.get("claims", []), *result.get("dependencies", [])]
    for row in records:
        for evidence_id in row.get("evidence", []):
            ref = sources.resolve(evidence_id)
            if ref:
                cited[ref["path"]].add(evidence_id)
                claim_count[ref["path"]] += 1

    files = []
    totals = {"files_total": 0, "files_eligible": 0, "files_processed": 0,
              "files_skipped": 0, "files_failed": 0, "spans_expected": 0,
              "spans_submitted": 0, "spans_missing": 0, "spans_skipped": 0,
              "spans_failed": 0,
              "lines_in_evidence_spans": 0}
    for row in _processing_files(agent, sources):
        path = row["path"]
        expected = {span["id"]: span for span in row.get("evidence_spans", [])}
        required = processing_required(row, agent)
        excluded = row.get("disposition") == "EXCLUDED"
        source_status = row.get("source_evidence_status", "available")
        live = {}
        projection_matches = False
        if required and source_status == "available" and path in sources.paths:
            live = {span["id"]: span for span in sources.spans(path)}
            projection_matches = (live.keys() == expected.keys()
                                  and sources.paths[path].get("sha256") == row.get("sha256"))
        attempts = _span_attempts(agent, path, expected, live, events_by_path[path]) if projection_matches else []
        outcomes = defaultdict(set)
        for event, evidence_id in attempts:
            outcomes[evidence_id].add(event.get("status"))

        span_status = {}
        for evidence_id in expected:
            statuses = outcomes[evidence_id]
            span_status[evidence_id] = ("EXCLUDED" if excluded else
                                        "SKIPPED_BY_ROLE" if not required else
                                        "PROCESSED" if "completed" in statuses else
                                        "PROCESSED_FROM_CACHE" if "response_cache_hit" in statuses else
                                        "FAILED" if statuses & {"failed", "unresolved"} else "MISSING")
        submitted = {key for key, status in span_status.items() if status in PROCESSED_SPANS}
        missing = {key for key, status in span_status.items() if status == "MISSING"}
        failed_spans = {key for key, status in span_status.items() if status == "FAILED"}
        reason = row.get("exclusion_reason")
        if excluded:
            status = "excluded"
        elif not required:
            status, reason = "skipped_by_role", "No scheduled responsibility for this role. Cross-file retrieval remains available."
        elif source_status != "available":
            status = source_status
        elif not expected and not live:
            status, reason = "no_extractable_evidence_spans", "Required member has no expected evidence spans."
        elif failed_spans and not (submitted or missing):
            status, reason = "failed", "Expected evidence spans failed without a successful retry."
        elif not projection_matches or missing or failed_spans:
            status, reason = "incomplete", "Expected evidence spans lack verified batch completion."
        else:
            status = ("processed_from_response_cache" if all(span_status[key] == "PROCESSED_FROM_CACHE" for key in submitted)
                      else "processed")

        submitted_refs = sorted((live[key] for key in submitted), key=lambda span: (span["start"], span["end"], span.get("column", 0)))
        ranges = [{"evidence_id": ref["id"], **{key: ref[key] for key in SPAN_COORDINATES if key in ref}}
                  for ref in submitted_refs]
        lines = {line for ref in submitted_refs for line in range(ref["start"], ref["end"] + 1)}
        entry = {"path": path, "kind": row["source_type"], "line_count": row["line_count"],
                 "sha256": row.get("sha256"), "processing_required": required, "source_evidence_status": source_status,
                 "evidence_spans_expected": len(expected), "evidence_spans_submitted": len(submitted),
                 "evidence_spans_missing": len(missing), "lines_in_submitted_spans": len(lines),
                 "evidence_span_status": [{"evidence_id": key, "status": span_status[key]} for key in sorted(expected)],
                 "batches": sorted({event["batch"] for event, _ in attempts if event.get("batch") is not None}),
                 "submitted_ranges": ranges, "cited_evidence_spans": len(cited[path]),
                 "finding_references": claim_count[path], "status": status}
        if reason:
            entry["reason"] = reason
        files.append(entry)
        totals["files_total"] += 1
        if required:
            totals["files_eligible"] += 1
            totals["files_processed"] += status in PROCESSED_FILES
            totals["files_failed"] += status not in PROCESSED_FILES
            totals["spans_expected"] += len(expected)
            totals["spans_submitted"] += len(submitted)
            totals["spans_missing"] += len(missing)
            totals["spans_failed"] += len(failed_spans)
        else:
            totals["files_skipped"] += 1
            totals["spans_skipped"] += len(expected)
        totals["lines_in_evidence_spans"] += len(lines)
    totals["file_processing_percent"] = round(100 * totals["files_processed"] / totals["files_eligible"], 1) if totals["files_eligible"] else None
    totals["span_submission_percent"] = round(100 * totals["spans_submitted"] / totals["spans_expected"], 1) if totals["spans_expected"] else None
    totals["complete"] = totals["files_failed"] == 0 and totals["spans_missing"] == 0 and totals["spans_failed"] == 0
    totals["measure"] = "Verified required source evidence spans, with separate accounting for accepted files without usable evidence."
    return {"agent": agent, "summary": totals, "files": files}
