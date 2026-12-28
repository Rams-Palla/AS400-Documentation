import pytest

from app.benchmark import compare_documents


def doc(source, *, claims, evidence, rules=(), edges=(), sections=None):
    claims = list(claims)
    return {"source_sha256": source,
            "inventory": [{"path": "A.RPGLE"}, {"path": "B.PF"}],
            "sections": sections if sections is not None else [
                {"id": "rules", "claims": claims}, {"id": "database", "claims": []}],
            "traceability": [{"claim_id": claim["id"], "evidence": evidence} for claim in claims],
            "edges": list(edges)}


def test_same_source_benchmark_reports_file_rule_dependency_and_section_gaps():
    reference = doc("same", claims=[{"id": "r1", "semantic_id": "rule:status"}],
                    evidence=[{"path": "A.RPGLE"}], edges=[{"source": "A.RPGLE", "target": "B.PF", "category": "read"}])
    candidate = doc("same", claims=[], evidence=[], edges=[], sections=[{"id": "database", "claims": []}])

    report = compare_documents(candidate, reference)

    assert report["metrics"]["source_file_coverage_percent"] == 0
    assert report["metrics"]["business_rule_reference_recall_percent"] == 0
    assert report["metrics"]["dependency_reference_recall_percent"] == 0
    assert report["gaps"]["uncovered_reference_files"] == ["A.RPGLE", "B.PF"]
    assert report["gaps"]["missing_sections"] == ["rules"]
    assert "does not establish factual correctness" in report["limitations"][0]


def test_benchmark_rejects_a_different_source_snapshot():
    with pytest.raises(ValueError, match="same non-empty source_sha256"):
        compare_documents(doc("one", claims=[], evidence=[]), doc("two", claims=[], evidence=[]))
