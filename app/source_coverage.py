"""Deterministic file and evidence-span processing ledgers for source analysis."""
from collections import defaultdict

from .repository_manifest import assigned


def source_processing_report(agent, sources, result, execution_events):
    """Reconcile each eligible source member with the spans submitted to an analyst."""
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
    for path in sources.index():
        row = sources.paths[path]
        spans = sources.spans(path)
        expected = {span["id"] for span in spans}
        skipped = not assigned(sources, path, agent)
        file_events = events_by_path.get(path, [])
        outcomes = defaultdict(list)
        references = {}
        for event, ref in file_events:
            references[ref["id"]] = ref
            outcomes[ref["id"]].append(event.get("status"))
        success_statuses = {"completed", "response_cache_hit"}
        span_status = {}
        for evidence_id in expected:
            attempts = outcomes.get(evidence_id, [])
            span_status[evidence_id] = ("SKIPPED_BY_ROLE" if skipped else
                                        "PROCESSED_FROM_CACHE" if "response_cache_hit" in attempts else
                                        "PROCESSED" if any(status in success_statuses for status in attempts) else
                                        "FAILED" if any(status in {"failed", "unresolved"} for status in attempts) else
                                        "MISSING")
        submitted = {key for key, status in span_status.items() if status in {"PROCESSED", "PROCESSED_FROM_CACHE"}}
        missing = {key for key, status in span_status.items() if status == "MISSING"}
        failed_spans = {key for key, status in span_status.items() if status == "FAILED"}
        submitted_refs = {key: references[key] for key in submitted}
        if skipped:
            status, reason = "skipped_by_role", "No scheduled responsibility for this role. Cross-file retrieval remains available."
        elif not spans:
            status, reason = "no_extractable_evidence_spans", "The decoded member contains no eligible evidence spans."
        elif failed_spans or missing:
            status, reason = "incomplete", "One or more expected source evidence spans lack a completed batch."
        else:
            cache_only = file_events and all(event.get("status") == "response_cache_hit" for event, _ in file_events)
            status = "processed_from_response_cache" if cache_only else "processed"
            reason = None

        ranges = [{"evidence_id": ref["id"], "start": ref["start"], "end": ref["end"]}
                  for ref in sorted(submitted_refs.values(), key=lambda item: (item["start"], item["end"]))]
        lines = set()
        for ref in submitted_refs.values():
            lines.update(range(ref["start"], ref["end"] + 1))
        entry = {"path": path, "kind": row["kind"], "line_count": row["line_count"],
                 "evidence_spans_expected": len(expected), "evidence_spans_submitted": len(submitted),
                 "evidence_spans_missing": len(missing), "lines_in_submitted_spans": len(lines),
                 "evidence_span_status": [{"evidence_id": key, "status": span_status[key]}
                                          for key in sorted(expected)],
                 "batches": sorted({event.get("batch") for event, _ in file_events if event.get("batch") is not None}),
                 "submitted_ranges": ranges, "cited_evidence_spans": len(cited[path]),
                 "finding_references": claim_count[path], "status": status}
        if reason:
            entry["reason"] = reason
        files.append(entry)
        totals["files_total"] += 1
        if skipped:
            totals["spans_skipped"] += len(expected)
        else:
            totals["spans_expected"] += len(expected)
            totals["spans_submitted"] += len(submitted)
            totals["spans_missing"] += len(missing)
            totals["spans_failed"] += len(failed_spans)
        totals["lines_in_evidence_spans"] += len(lines)
        if skipped or not spans:
            totals["files_skipped"] += 1
        else:
            totals["files_eligible"] += 1
            if status == "incomplete":
                totals["files_failed"] += 1
            else:
                totals["files_processed"] += 1
    totals["file_processing_percent"] = round(100 * totals["files_processed"] / totals["files_eligible"], 1) if totals["files_eligible"] else 0
    totals["span_submission_percent"] = round(100 * totals["spans_submitted"] / totals["spans_expected"], 1) if totals["spans_expected"] else 100
    totals["complete"] = totals["files_failed"] == 0 and totals["spans_missing"] == 0 and totals["spans_failed"] == 0
    totals["measure"] = "Submitted decoded evidence spans; blank lines and non-evidence text are not counted as model input."
    return {"agent": agent, "summary": totals, "files": files}
