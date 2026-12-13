"""Compare published source structure with an evaluator-only IBM i reference ZIP."""

import argparse
import csv
import io
import json
from pathlib import Path
from zipfile import ZipFile

from app.catalog import DDS_TYPES


def read_csv(archive, name):
    matches = [path for path in archive.namelist() if path.rsplit("/", 1)[-1] == name]
    if len(matches) != 1:
        raise ValueError(f"Expected one independent {name} table")
    return list(csv.DictReader(io.StringIO(archive.read(matches[0]).decode("utf-8-sig"))))


def compare(bundle, answer):
    with ZipFile(bundle) as artifact, ZipFile(answer) as reference:
        document = json.loads(artifact.read("documentation.json"))
        expected_calls = {(row["caller"].upper(), row["callee"].upper())
                          for row in read_csv(reference, "program_calls.csv")}
        fields = read_csv(reference, "field_inventory.csv")
    names = {row["path"]: row["member"].upper() for row in document["inventory"]}
    calls = {(names[row["path"]], names[row["resolved"]]) for row in document["edges"]
             if row["category"] in {"program call", "program invocation"}
             and row["path"] in names and row.get("resolved") in names}
    measured_objects = {member for pair in expected_calls for member in pair}
    in_scope = {pair for pair in calls if set(pair) <= measured_objects}
    matched = in_scope & expected_calls
    types = {label: code for code, label in DDS_TYPES.items()}
    authored = {}
    for layout in document["record_layouts"]:
        if layout["kind"] != "Physical file":
            continue
        for field in layout["fields"]:
            key = (names[layout["path"]], field["name"].upper())
            definition = (types.get(field["type"], field["type"]), str(field.get("length") or field.get("size") or ""),
                          str(field.get("scale") or 0))
            authored.setdefault(key, set()).add(definition)
    mismatches = []
    exact = 0
    for field in fields:
        key = (field["object"].upper(), field["field"].upper())
        expected = (field["dds_type"], field["length"], field["scale"] or "0")
        actual = authored.get(key, set())
        if actual == {expected}:
            exact += 1
        else:
            mismatches.append({"object": key[0], "field": key[1], "expected": expected, "actual": sorted(actual)})
    return {
        "source_sha256": document["source_sha256"],
        "program_calls": {
            "scope": "Distinct resolved direct calls between members listed in the independent reference",
            "precision": len(matched) / len(in_scope) if in_scope else None,
            "recall": len(matched) / len(expected_calls) if expected_calls else None,
            "matched": len(matched), "predicted": len(in_scope), "expected": len(expected_calls),
            "missing": sorted(expected_calls - in_scope), "additional_in_scope": sorted(in_scope - expected_calls),
            "outside_reference_scope": sorted(calls - in_scope),
        },
        "field_declarations": {
            "comparison": "Exact DDS type, width and scale for independently listed physical-file fields.",
            "accuracy": exact / len(fields) if fields else None, "matched": exact, "expected": len(fields),
            "mismatches": mismatches,
        },
        "business_rule_semantic_accuracy": "not validated",
        "program_semantic_accuracy": "not validated",
        "native_runtime": "not validated",
    }


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("bundle", type=Path)
    cli.add_argument("answer_key", type=Path)
    cli.add_argument("--output", type=Path, required=True)
    args = cli.parse_args()
    result = compare(args.bundle, args.answer_key)
    args.output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
