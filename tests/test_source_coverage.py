from contextlib import contextmanager
from io import BytesIO
from zipfile import ZipFile

from app.agent_validation import completeness_gate, validate_agent_output
from app.discovery import discover
from app.repository_manifest import build_manifest, with_processing
from app.source_coverage import source_processing_report
from app.source_evidence import SourceEvidence


class Sources:
    paths = {"A.RPGLE": {"kind": "RPGLE", "line_count": 8},
             "B.PF": {"kind": "DDS", "line_count": 4}}

    def index(self):
        return list(self.paths)

    def spans(self, path):
        return [{"id": f"{path}:1", "start": 1, "end": self.paths[path]["line_count"]}]

    def resolve(self, evidence_id):
        for path in self.paths:
            if evidence_id == f"{path}:1":
                return {"path": path}
        return None


def test_agent_file_and_span_ledger_distinguishes_role_skips_and_completed_batches():
    result = {"claims": [{"evidence": ["A.RPGLE:1"]}], "dependencies": []}
    events = [{"status": "completed", "input": {"evidence_refs": [
        {"id": "A.RPGLE:1", "path": "A.RPGLE", "start": 1, "end": 8}]}}]

    report = source_processing_report("A1", Sources(), result, events)

    assert report["summary"]["files_processed"] == 1
    assert report["summary"]["files_skipped"] == 1
    assert report["summary"]["span_submission_percent"] == 100
    assert report["summary"]["spans_skipped"] == 1
    assert report["files"][1]["status"] == "skipped_by_role"


def test_agent_file_ledger_reports_missing_evidence_spans_as_incomplete():
    report = source_processing_report("A2", Sources(), {"claims": [], "dependencies": []}, [])

    assert report["summary"]["files_failed"] == 2
    assert report["summary"]["spans_missing"] == 2
    assert report["summary"]["complete"] is False
    assert all("batches" in row and "path" in row for row in report["files"])
    assert all(row["status"] == "incomplete" for row in report["files"])


def test_cross_role_required_spans_remain_incomplete_without_batches():
    with manifest_sources({"rule.sql": "CREATE PROCEDURE R() LANGUAGE SQL BEGIN END;\n",
                           "program.rpgle": "**free\nexec sql merge into ledger using :payload;\n"}) as (discovery, sources):
        a1 = source_processing_report("A1", sources, {}, [])
        a2 = source_processing_report("A2", sources, {}, [])
    for report in (a1, a2):
        assert report["summary"]["files_eligible"] == 2
        assert report["summary"]["spans_missing"] == report["summary"]["spans_expected"]
        assert report["summary"]["complete"] is False
        assert {row["status"] for row in report["files"]} == {"incomplete"}


def test_a2_ledger_records_each_submitted_file_and_batch():
    events = [{"batch": "1", "status": "completed", "input": {"evidence_refs": [
        {"id": "A.RPGLE:1", "path": "A.RPGLE", "start": 1, "end": 8}]}}]
    report = source_processing_report("A2", Sources(), {"claims": [], "dependencies": []}, events)

    assert report["summary"]["files_total"] == 2
    assert [row["path"] for row in report["files"]] == ["A.RPGLE", "B.PF"]
    assert report["files"][0]["batches"] == ["1"]
    assert report["files"][0]["status"] == "processed"
    assert report["files"][1]["status"] == "incomplete"


def test_failed_batch_is_not_counted_as_processed_span():
    event = {"batch": "1", "status": "failed", "input": {"evidence_refs": [
        {"id": "A.RPGLE:1", "path": "A.RPGLE", "start": 1, "end": 8}]}}

    report = source_processing_report("A2", Sources(), {"claims": [], "dependencies": []}, [event])

    assert report["summary"]["spans_submitted"] == 0
    assert report["summary"]["spans_failed"] == 1
    assert report["summary"]["complete"] is False
    assert report["files"][0]["status"] == "failed"
    assert report["files"][0]["evidence_span_status"] == [
        {"evidence_id": "A.RPGLE:1", "status": "FAILED"}]


def test_successful_retry_completes_a_span_after_a_failed_attempt():
    failed = {"batch": "1", "status": "failed", "input": {"evidence_refs": [
        {"id": "A.RPGLE:1", "path": "A.RPGLE", "start": 1, "end": 8}]}}
    completed = {"batch": "1a", "status": "completed", "input": {"evidence_refs": [
        {"id": "A.RPGLE:1", "path": "A.RPGLE", "start": 1, "end": 8}]}}
    data_file = {"batch": "2", "status": "completed", "input": {"evidence_refs": [
        {"id": "B.PF:1", "path": "B.PF", "start": 1, "end": 4}]}}

    report = source_processing_report("A2", Sources(), {"claims": [], "dependencies": []},
                                      [failed, completed, data_file])

    assert report["summary"]["spans_submitted"] == 2
    assert report["summary"]["spans_failed"] == 0
    assert report["summary"]["complete"] is True


@contextmanager
def manifest_sources(members):
    raw = BytesIO()
    with ZipFile(raw, "w") as archive:
        for path, content in members.items():
            archive.writestr(path, content)
    archive = raw.getvalue()
    discovery = discover(archive)
    discovery["repository_manifest"] = build_manifest(discovery, archive)
    sources = SourceEvidence(archive, discovery)
    try:
        yield discovery, sources
    finally:
        sources.files.close()


def batch(path, label, status, *spans):
    return {"agent": "A1", "scope": path, "batch": label, "status": status,
            "input": {"evidence_refs": [{key: span[key] for key in ("id", "path", "start", "end")}
                                        for span in spans]}}


def role_output(report, obligations=()):
    return {"claims": [], "gaps": [],
            "metrics": {"source_processing": report,
                        "validation": {"status": "PASSED", "obligations": list(obligations)}}}


def test_manifest_denominator_keeps_zero_span_members_and_explicit_role_dispositions():
    with manifest_sources({"empty.rpgle": b"", "blank.rpgle": "  \n\t\n", "bad_ccsid9999.rpgle": "return;",
                           "control.rpgle": b"\x01return;", "binary.rpgle": b"\x00",
                           "source_members.csv": "path\n"}) as (discovery, sources):
        a1 = source_processing_report("A1", sources, {}, [])
        a2 = source_processing_report("A2", sources, {}, [])

    rows = {row["path"]: row for row in a1["files"]}
    assert {path: row["status"] for path, row in rows.items()} == {
        "empty.rpgle": "empty", "blank.rpgle": "blank", "bad_ccsid9999.rpgle": "unsupported_ccsid",
        "control.rpgle": "evidence_projection_rejected", "binary.rpgle": "decode_failed",
        "source_members.csv": "excluded",
    }
    assert rows["control.rpgle"]["line_count"] == 1
    assert a1["summary"]["files_total"] == a2["summary"]["files_total"] == 6
    assert a1["summary"]["files_eligible"] == a1["summary"]["files_failed"] == 5
    assert a1["summary"]["spans_expected"] == 0
    assert a1["summary"]["complete"] is False
    assert a2["summary"]["complete"] is True
    assert {row["status"] for row in a2["files"]} == {"skipped_by_role", "excluded"}
    assert {row["path"] for row in rows.values()} == set(
        discovery["repository_manifest"]["source_boundary"]["snapshot_files"])


def test_required_zero_span_file_cannot_pass_with_a_completed_ledger_row():
    with manifest_sources({"empty.rpgle": b""}) as (discovery, sources):
        report = source_processing_report("A1", sources, {}, [])
    row, = report["files"]
    row["status"] = "processed"
    report["summary"]["complete"] = True
    analysis = {"A1": role_output(report), "A2": role_output({"summary": {"complete": True}, "files": []})}

    manifest = with_processing(discovery["repository_manifest"], analysis)
    entry, = manifest["inventory"]
    assert entry["processing_status"] == "empty"
    assert entry["evidence_processing"]["A1"] == "empty"
    assert entry["semantic_analysis"]["A1"] == "PENDING"
    validation = validate_agent_output("A1", analysis["A1"], discovery)
    assert validation["evidence_processing"] is False
    gate = completeness_gate(discovery, analysis, manifest)
    assert gate["status"] == "INCOMPLETE"
    assert gate["evidence_processing"]["A1"]["complete"] is False
    assert gate["outstanding_processing_files"] == [{"agent": "A1", "path": "empty.rpgle", "status": "empty"}]


def test_manifest_expected_span_stays_missing_when_live_projection_loses_it():
    path = "main.rpgle"
    with manifest_sources({path: "return;"}) as (_, sources):
        original, = sources.spans(path)
        sources.spans = lambda path: ()
        report = source_processing_report("A1", sources, {}, [batch(path, "1", "response_cache_hit", original)])

    assert report["summary"]["spans_expected"] == report["summary"]["spans_missing"] == 1
    assert report["summary"]["complete"] is False
    row, = report["files"]
    assert row["evidence_span_status"] == [{"evidence_id": original["id"], "status": "MISSING"}]
    assert row["status"] == "incomplete"


def test_split_batch_requires_each_expected_span_and_accepts_retry_and_cache():
    path = "main.rpgle"
    with manifest_sources({path: "**free\n" + "x" * 1700 + "\nreturn;\n",
                           "source_members.csv": "path\n"}) as (discovery, sources):
        first, *rest = sources.spans(path)
        manifest = discovery["repository_manifest"]
        parent = batch(path, "1", "split_for_retry", first, *rest)
        live = batch(path, "1a", "completed", first)
        failed = batch(path, "1b", "failed", *rest)
        supplemental = batch("other.rpgle", "2", "completed", *rest)
        wrong_coords = batch(path, "1br", "response_cache_hit", {**rest[0], "end": 99}, *rest[1:])
        wrong_hash = batch(path, "1c", "response_cache_hit", rest[0])
        wrong_hash["input"]["evidence_refs"][0]["sha256"] = "stale"
        partial = source_processing_report("A1", sources, {},
                                           [parent, live, failed, supplemental, wrong_coords, wrong_hash])
        retry = batch(path, "1br", "response_cache_hit", *rest)
        complete = source_processing_report("A1", sources, {}, [parent, live, failed, retry])
        cached = source_processing_report("A1", sources, {}, [batch(path, "1", "response_cache_hit", first, *rest)])
        a2_event = {**batch(path, "2", "response_cache_hit", first, *rest), "agent": "A2"}
        a2_complete = source_processing_report("A2", sources, {}, [a2_event])

    assert partial["summary"]["complete"] is False
    assert partial["summary"]["spans_failed"] == 1
    assert partial["files"][0]["status"] == "incomplete"
    partial["files"][0]["status"] = "processed"
    assert with_processing(manifest, {"A1": role_output(partial)})["inventory"][0]["semantic_analysis"]["A1"] == "PENDING"

    assert complete["summary"]["complete"] is True
    record = complete["files"][0]
    assert record["status"] == "processed"
    assert record["sha256"] == first["sha256"]
    assert record["submitted_ranges"][1]["column"] == rest[0]["column"]
    assert cached["files"][0]["status"] == "processed_from_response_cache"
    assert a2_complete["files"][0]["status"] == "processed_from_response_cache"
    obligations = [{"path": path, "required": duty, "status": "CITED_UNVERIFIED"}
                   for duty in manifest["inventory"][0]["responsibilities"]["A1"]]
    analyses = {"A1": role_output(complete, obligations), "A2": role_output(a2_complete)}
    entry = with_processing(manifest, analyses)["inventory"][0]
    assert entry["processing_status"] == "processed"
    assert entry["semantic_analysis"]["A1"] == "PROCESSED_WITHOUT_CITATION"
    assert entry["evidence_processing"]["A2"] == "processed_from_response_cache"
    assert completeness_gate(discovery, analyses)["status"] == "COMPLETE"

    record["submitted_ranges"][1]["column"] += 1
    gate = completeness_gate(discovery, analyses)
    assert gate["status"] == "INCOMPLETE"
    assert gate["outstanding_spans"] == [("A1", rest[0]["id"])]
