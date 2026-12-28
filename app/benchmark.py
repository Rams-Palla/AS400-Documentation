"""Deterministic comparison of two documentation bundles over the same source snapshot."""
import json
import re
from pathlib import Path
from zipfile import ZipFile


def load_document(path):
    path = Path(path)
    if path.suffix.lower() == ".zip":
        with ZipFile(path) as archive:
            return json.loads(archive.read("documentation.json"))
    return json.loads(path.read_text(encoding="utf-8"))


def _key(value):
    return re.sub(r"[^a-z0-9]+", " ", str(value or "").lower()).strip()


def _claims(doc, section=None):
    return [claim for item in doc.get("sections", []) if section is None or item.get("id") == section
            for claim in item.get("claims", [])]


def _rule_key(claim):
    return _key(claim.get("semantic_id") or claim.get("text"))


def _dependency_key(edge):
    return (_key(edge.get("source_path") or edge.get("source") or edge.get("path")),
            _key(edge.get("category") or edge.get("type")),
            _key(edge.get("target_path") or edge.get("resolved") or edge.get("target")))


def compare_documents(candidate, reference):
    """Compare coverage and evidence shapes; this is not semantic correctness certification."""
    candidate_hash = candidate.get("source_sha256")
    reference_hash = reference.get("source_sha256")
    if not candidate_hash or candidate_hash != reference_hash:
        raise ValueError("Candidate and reference must carry the same non-empty source_sha256.")

    def documented_paths(doc):
        return {evidence.get("path") for row in doc.get("traceability", [])
                for evidence in row.get("evidence", []) if evidence.get("path")}

    candidate_paths, reference_paths = documented_paths(candidate), documented_paths(reference)
    inventory = {row.get("path") for row in reference.get("inventory", []) if row.get("path")}
    candidate_claims, reference_claims = _claims(candidate), _claims(reference)
    candidate_text = {_key(row.get("text")) for row in candidate_claims if _key(row.get("text"))}
    reference_text = {_key(row.get("text")) for row in reference_claims if _key(row.get("text"))}
    candidate_traceable = sum(bool(next((row for row in candidate.get("traceability", [])
                                        if row.get("claim_id") == claim.get("id")), {}).get("evidence"))
                              for claim in candidate_claims)
    rules_candidate = {_rule_key(row) for row in _claims(candidate, "rules") if _rule_key(row)}
    rules_reference = {_rule_key(row) for row in _claims(reference, "rules") if _rule_key(row)}
    dependencies_candidate = {_dependency_key(row) for row in candidate.get("edges", []) if _dependency_key(row)[2]}
    dependencies_reference = {_dependency_key(row) for row in reference.get("edges", []) if _dependency_key(row)[2]}
    sections_candidate = {row.get("id") for row in candidate.get("sections", []) if row.get("id")}
    sections_reference = {row.get("id") for row in reference.get("sections", []) if row.get("id")}

    def recall(found, expected):
        return round(100 * len(found & expected) / len(expected), 1) if expected else 100.0

    return {"schema": "documentation-benchmark/v1", "source_sha256": candidate_hash,
            "reference_source_sha256": reference_hash,
            "metrics": {
                "source_file_coverage_percent": recall(candidate_paths, inventory),
                "evidence_traceability_percent": round(100 * candidate_traceable / len(candidate_claims), 1) if candidate_claims else 100.0,
                "section_presence_recall_percent": recall(sections_candidate, sections_reference),
                "reference_claim_text_recall_percent": recall(candidate_text, reference_text),
                "business_rule_reference_recall_percent": recall(rules_candidate, rules_reference),
                "dependency_reference_recall_percent": recall(dependencies_candidate, dependencies_reference),
                "candidate_claims": len(candidate_claims), "reference_claims": len(reference_claims),
                "candidate_evidence_files": len(candidate_paths), "reference_evidence_files": len(reference_paths),
                "candidate_dependencies": len(dependencies_candidate), "reference_dependencies": len(dependencies_reference),
            },
            "gaps": {
                "uncovered_reference_files": sorted(inventory - candidate_paths),
                "missing_sections": sorted(sections_reference - sections_candidate),
                "missing_reference_rules": sorted(rules_reference - rules_candidate),
                "missing_reference_dependencies": [list(row) for row in sorted(dependencies_reference - dependencies_candidate)],
            },
            "limitations": ["Reference overlap measures coverage only; it does not establish factual correctness.",
                            "No automated accuracy score is reported; source-backed semantic accuracy needs independent review.",
                            "Business-rule matching uses semantic_id when available, otherwise normalized claim text.",
                            "Dependency matching uses normalized source, relation category, and target fields."]}


def compare_files(candidate, reference):
    return compare_documents(load_document(candidate), load_document(reference))
