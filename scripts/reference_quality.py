"""Independent, deterministic comparison of curated source findings and observations.

The reference is data, not a scanner snapshot. Semantic observations must be
independently reviewed propositions; this module does not infer them from prose.
"""

import argparse
from collections import defaultdict, deque
from io import BytesIO
import json
from pathlib import Path
from zipfile import ZipFile


ROOT = Path(__file__).resolve().parents[1]
REFERENCE = ROOT / "tests/fixtures/ibmi_reference/reference.json"
DEPENDENCY_FIELDS = ("path", "start", "end", "category", "target", "file", "resolution", "resolved")
ASSERTION_FIELDS = ("path", "start", "end", "proposition", "outcome")


def load_reference(path=REFERENCE):
    """Check reference integrity and source coordinates without discovering findings."""
    path = Path(path)
    reference = json.loads(path.read_text(encoding="utf-8"))
    if reference.get("schema") != "independent-source-reference/v1":
        raise ValueError("Unsupported reference schema")
    source_root = ROOT / reference["source_root"]
    seen = set()
    for group in ("dependencies", "assertions"):
        for row in reference[group]:
            if row["id"] in seen:
                raise ValueError(f"Duplicate reference ID: {row['id']}")
            seen.add(row["id"])
            source = (source_root / row["path"]).resolve()
            if not source.is_relative_to(source_root.resolve()) or not source.is_file():
                raise ValueError(f"Missing or invalid source path for {row['id']}")
            lines = source.read_text(encoding="utf-8").splitlines()
            if not 1 <= row["start"] <= row["end"] <= len(lines):
                raise ValueError(f"Invalid source coordinates for {row['id']}")
            if not row.get("roles") or any(role not in {"A1", "A2", "A3"} for role in row["roles"]):
                raise ValueError(f"Invalid analyst roles for {row['id']}")
    return reference


def _key(row, fields):
    return tuple(row.get(field, row.get("start") if field == "end" else None) for field in fields)


def _score(expected, observed, fields):
    """One-to-one multiset matching retains repeated sites and same-span outcomes."""
    available = defaultdict(deque)
    for index, row in enumerate(observed):
        available[_key(row, fields)].append(index)
    matched = []
    missing = []
    used = set()
    for row in expected:
        slots = available[_key(row, fields)]
        if slots:
            index = slots.popleft()
            used.add(index)
            matched.append(row["id"])
        else:
            missing.append(row["id"])
    extra = [row for index, row in enumerate(observed) if index not in used]
    tp, fp, fn = len(matched), len(extra), len(missing)
    return {"true_positives": tp, "false_positives": fp, "false_negatives": fn,
            "precision": tp / (tp + fp) if tp + fp else None,
            "recall": tp / (tp + fn) if tp + fn else None,
            "matched_ids": matched, "missing_ids": missing, "extra": extra}


def compare(reference, dependencies, assertions=None):
    """Score dependencies and material assertions separately.

    Pass None for assertions when no independently reviewed narrative exists.
    An empty list means review found no preserved assertions.
    """
    dependency = _score(reference["dependencies"], dependencies, DEPENDENCY_FIELDS)
    semantic = None if assertions is None else _score(reference["assertions"], assertions, ASSERTION_FIELDS)
    return {"dependency": dependency, "material_assertions": semantic,
            "targets": {"dependency_precision": .95, "dependency_recall": .90},
            "certified": False}


def baseline_discovery(reference, *, reference_sources_only=False):
    """Measure the current deterministic scanner directly; no agents or pipeline."""
    source_root = ROOT / reference["source_root"]
    referenced = {row[key] for group in ("dependencies", "assertions") for row in reference[group]
                  for key in ("path", "resolved") if row.get(key)}
    archive = BytesIO()
    with ZipFile(archive, "w") as output:
        for source in sorted(source_root.rglob("*")):
            if (source.is_file() and source.name not in {"reference.json", "reference-expanded.json"}
                    and (not reference_sources_only or source.relative_to(source_root).as_posix() in referenced)):
                output.write(source, source.relative_to(source_root).as_posix())
    from app.discovery import discover
    return compare(reference, discover(archive.getvalue())["edges"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reference", type=Path, default=REFERENCE)
    parser.add_argument("--observed", type=Path, help="JSON with dependencies and optional assertions")
    parser.add_argument("--baseline", action="store_true", help="Compare current deterministic discovery")
    parser.add_argument("--reference-sources-only", action="store_true",
                        help="Archive only source paths named by this reference")
    args = parser.parse_args()
    if args.baseline == bool(args.observed):
        parser.error("Choose exactly one of --baseline or --observed")
    reference = load_reference(args.reference)
    if args.baseline:
        report = baseline_discovery(reference, reference_sources_only=args.reference_sources_only)
    else:
        observed = json.loads(args.observed.read_text(encoding="utf-8"))
        report = compare(reference, observed["dependencies"], observed.get("assertions"))
    print(json.dumps(report, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
