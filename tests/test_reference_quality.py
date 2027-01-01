"""Negative controls for exact, independent reference comparison."""

from copy import deepcopy

from scripts.reference_quality import REFERENCE, baseline_discovery, compare, load_reference


def observations(reference):
    return deepcopy(reference["dependencies"]), deepcopy(reference["assertions"])


def test_reference_quality_detects_missing_dependency():
    reference = load_reference()
    dependencies, assertions = observations(reference)
    dependencies = [row for row in dependencies if row["id"] != "D003"]
    report = compare(reference, dependencies, assertions)
    assert report["dependency"]["false_negatives"] == 1
    assert report["dependency"]["missing_ids"] == ["D003"]


def test_reference_quality_detects_invented_relationship():
    reference = load_reference()
    dependencies, assertions = observations(reference)
    dependencies.append({**dependencies[0], "id": "INVENTED", "target": "UNKNOWN"})
    report = compare(reference, dependencies, assertions)
    assert report["dependency"]["false_positives"] == 1
    assert report["dependency"]["false_negatives"] == 0


def test_reference_quality_detects_incorrect_target():
    reference = load_reference()
    dependencies, assertions = observations(reference)
    dependencies[2]["resolved"] = "QRPGLESRC/RELEASE.RPGLE"
    report = compare(reference, dependencies, assertions)
    assert report["dependency"]["false_positives"] == 1
    assert report["dependency"]["missing_ids"] == ["D003"]


def test_reference_quality_detects_incorrect_coordinates():
    reference = load_reference()
    dependencies, assertions = observations(reference)
    dependencies[2]["start"] = dependencies[2]["end"] = 5
    report = compare(reference, dependencies, assertions)
    assert report["dependency"]["false_positives"] == 1
    assert report["dependency"]["missing_ids"] == ["D003"]


def test_reference_quality_detects_dropped_same_span_business_outcome():
    reference = load_reference()
    dependencies, assertions = observations(reference)
    assertions = [row for row in assertions if row["id"] != "B002"]
    report = compare(reference, dependencies, assertions)
    assert report["material_assertions"]["matched_ids"][:1] == ["B001"]
    assert report["material_assertions"]["missing_ids"] == ["B002"]
    assert report["material_assertions"]["recall"] == 4 / 5


def test_reference_quality_counts_duplicate_sites_individually():
    reference = load_reference()
    expected = deepcopy(reference)
    expected["dependencies"].append({**expected["dependencies"][2], "id": "D026"})
    dependencies, assertions = observations(reference)
    report = compare(expected, dependencies, assertions)
    assert report["dependency"]["missing_ids"] == ["D026"]


def test_reference_quality_keeps_unreviewed_assertions_unscored():
    reference = load_reference()
    dependencies, _ = observations(reference)
    report = compare(reference, dependencies)
    assert report["material_assertions"] is None
    assert report["certified"] is False


def test_cl_reference_preserves_original_ids_and_exact_continuation_ranges():
    reference = load_reference()
    by_id = {row["id"]: row for row in reference["dependencies"]}
    assert all(f"D{number:03}" in by_id for number in range(1, 12))
    assert (by_id["D004"]["category"], by_id["D004"]["target"]) == ("record I/O", "STOCK")
    assert [(by_id[ident]["start"], by_id[ident]["end"]) for ident in ("D012", "D013")] == [(2, 3), (4, 5)]
    assert by_id["D016"]["file"] == "STOCK"
    assert by_id["D022"]["resolved"] == ""
    assert [by_id[ident]["resolved"] for ident in ("D023", "D024", "D025")] == ["", "", ""]


def test_reference_quality_distinguishes_override_source_operands():
    reference = load_reference()
    dependencies, assertions = observations(reference)
    row = next(item for item in dependencies if item["id"] == "D016")
    row["file"] = "OTHER"
    report = compare(reference, dependencies, assertions)
    assert report["dependency"]["missing_ids"] == ["D016"]
    assert report["dependency"]["false_positives"] == 1


def test_native_dependency_reference_keeps_original_and_expanded_baselines_separate():
    original = load_reference(REFERENCE)
    expanded = load_reference(REFERENCE.with_name("reference-expanded.json"))
    assert [row["id"] for row in expanded["dependencies"][:25]] == [row["id"] for row in original["dependencies"]]
    assert expanded["assertions"] == original["assertions"]
    assert len(expanded["dependencies"]) == 45
    for reference, scoped, expected in ((original, True, 25), (expanded, False, 45)):
        quality = baseline_discovery(reference, reference_sources_only=scoped)["dependency"]
        assert (quality["true_positives"], quality["false_positives"], quality["false_negatives"]) == (expected, 0, 0)


def test_expanded_reference_detects_missing_repeated_mutation_and_wrong_join_operand():
    reference = load_reference(REFERENCE.with_name("reference-expanded.json"))
    dependencies, assertions = observations(reference)
    dependencies = [row for row in dependencies if row["id"] != "D037"]
    next(row for row in dependencies if row["id"] == "D028")["target"] = "LIBA/CUSTOMER"
    result = compare(reference, dependencies, assertions)["dependency"]
    assert (result["false_negatives"], result["false_positives"]) == (2, 1)
    assert result["missing_ids"] == ["D028", "D037"]
