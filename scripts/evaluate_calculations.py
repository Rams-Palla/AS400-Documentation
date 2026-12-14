"""Compare calculation coverage and check source-backed published scenarios."""
import argparse
from html import unescape
import json
from pathlib import Path, PurePosixPath
from zipfile import ZipFile

from app.calculations import normalized, verified_example
from app.store import digest
from scripts.calculation_scenarios import assess_accuracy, scan_remaining


def compare(baseline, revised, source, scenarios, accuracy=()):
    with ZipFile(baseline) as old, ZipFile(revised) as new, ZipFile(source) as original:
        def read(archive, asset):
            return json.loads(archive.read(asset))

        manifest = read(new, "bundle-manifest.json")
        if digest(source.read_bytes()) != manifest["source_sha256"] or new.testzip() is not None:
            raise ValueError("The calculation bundle must match the source and pass ZIP verification.")
        for asset in manifest["files"]:
            if digest(new.read(asset["path"])) != asset["sha256"]:
                raise ValueError(f'Bundle manifest verification failed for {asset["path"]}.')
        report = read(new, "calculation-contracts.json")
        baseline_doc = read(old, "documentation.json")
        revised_doc = read(new, "documentation.json")
        notes = {row["id"]: row for row in revised_doc["calculation_documentation"]}
        pages = {row["name"]: row["page"] for row in read(new, "site-model.json")["modules"]}
        old_contracts = {row["id"]: row for row in read(old, "output-contract-completeness.json")["contracts"]
                         if row["topic"] == "calculations"}
        cases = []
        for scenario in scenarios:
            candidates = [name for name in original.namelist() if PurePosixPath(name).name == scenario["member"]]
            if len(candidates) != 1:
                raise ValueError(f'Expected one source member for {scenario["member"]}.')
            path, = candidates
            lines = original.read(path).decode("utf-8-sig").splitlines()
            applicable = [row for row in report["modules"] if row["component"].split(". ", 1)[-1] == scenario["module"]]
            module_notes = {ident for row in applicable for ident in row["calculation_notes"]}
            selected = [site for site in report["sites"] if site["path"] == path]
            ordered = [line for line, _ in scenario["ordered_source"]]
            source_checks = ordered == sorted(set(ordered)) and all(
                fragment.casefold() in lines[line - 1].casefold() for line, fragment in scenario["ordered_source"])
            expected = {(line, normalized(expression)) for line, expression in scenario["sites"]}
            matched = [row for row in selected if (row["line"], normalized(row["expression"])) in expected
                       and row["status"] == "evidence qualified" and module_notes.intersection(row["documentation"])]
            documented = {(row["line"], normalized(row["expression"])) for row in matched}
            examples = [notes[ident]["detail"]["calculation"] for ident in module_notes if notes[ident]["path"] == path
                        and notes[ident]["detail"]["calculation"].get("example")]
            rendered = unescape(new.read(pages[scenario["module"]]).decode("utf-8"))
            anchors = all(
                f'id="{row["source"].partition("#")[2]}"'.encode() in new.read(row["source"].partition("#")[0])
                and f'id="{row["reference"].partition("#")[2]}"'.encode() in new.read(row["reference"].partition("#")[0])
                and f'href="{row["source"]}"' in rendered
                for row in matched)
            cases.append({"member": path, "module": scenario["module"], "ordered_source_checked": source_checks,
                          "documented": expected == documented, "links_verified": bool(matched) and anchors,
                          "expressions_rendered": bool(matched) and all(
                              lines[row["line"] - 1].strip().casefold() in rendered.casefold() for row in matched),
                          "example_verified": bool(examples) and all(
                              verified_example(note["example"], note["expressions"]) for note in examples),
                          "missing_sites": sorted(expected - documented)})
        old_gates = read(old, "release-quality.json")["gate_results"]
        new_gates = read(new, "release-quality.json")["gate_results"]
        regressions = [name for name, row in old_gates.items() if row["status"] == "PASS"
                       and new_gates.get(name, {}).get("status") != "PASS"]
        preserved = baseline_doc["sections"] == revised_doc["sections"] and baseline_doc["traceability"] == revised_doc["traceability"]
        scoped_sites = {site for note in notes.values() if note.get("source_control") for site in note["sites"]}
        remaining_preserved = all(notes.get(note["id"]) == note for note in baseline_doc["calculation_documentation"]
                                  if not scoped_sites.intersection(note["sites"]))
        return {"baseline": baseline.name, "revised": revised.name, "cases": cases,
                "semantic_scenarios": assess_accuracy(original, accuracy, revised_doc),
                "remaining_calculations": scan_remaining(original, revised_doc) if accuracy else None,
                "unrelated_calculation_notes_preserved": remaining_preserved,
                "previous_claims_and_traceability_preserved": preserved,
                "modules": [{"before": old_contracts.get(row["id"], {}).get("status"), **row} for row in report["modules"]],
                "uncovered": [row for row in report["sites"] if row["status"] != "evidence qualified"],
                "release_gate_regressions": regressions, "release_gates": new_gates}


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    for name in ("baseline", "revised", "source", "scenarios", "output"):
        cli.add_argument(name, type=Path)
    cli.add_argument("--accuracy", type=Path)
    args = cli.parse_args()
    accuracy = json.loads(args.accuracy.read_text(encoding="utf-8")) if args.accuracy else []
    result = compare(args.baseline, args.revised, args.source, json.loads(args.scenarios.read_text(encoding="utf-8")), accuracy)
    args.output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    if result["release_gate_regressions"] or not result["previous_claims_and_traceability_preserved"] or not all(
            case["ordered_source_checked"] and case["documented"] and case["links_verified"]
            and case["expressions_rendered"] and case["example_verified"]
            for case in result["cases"]):
        raise SystemExit("One or more calculation acceptance checks failed.")
    if accuracy and (result["remaining_calculations"]["conflicts"] or not result["unrelated_calculation_notes_preserved"]
                     or result["uncovered"] or not all(
                         row["source_matches"] and row["published_matches"] and all(case["passed"] for case in row["cases"])
                         for row in result["semantic_scenarios"])):
        raise SystemExit("One or more calculation semantic checks failed.")


if __name__ == "__main__":
    main()
