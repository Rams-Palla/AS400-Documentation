from app.source_coverage import source_processing_report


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


def test_a2_ledger_records_each_submitted_file_and_batch():
    events = [{"batch": "1", "status": "completed", "input": {"evidence_refs": [
        {"id": "A.RPGLE:1", "path": "A.RPGLE", "start": 1, "end": 8}]}}]
    report = source_processing_report("A2", Sources(), {"claims": [], "dependencies": []}, events)

    assert report["summary"]["files_total"] == 2
    assert [row["path"] for row in report["files"]] == ["A.RPGLE", "B.PF"]
    assert report["files"][0]["batches"] == ["1"]
    assert report["files"][0]["status"] == "processed"
    assert report["files"][1]["status"] == "incomplete"
