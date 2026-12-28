"""Run bounded calculation regression cases from source-derived controls."""
import operator
import re
from decimal import Decimal
from pathlib import PurePosixPath

from app.calculation_control import boolean_shape, narrative_conflicts, source_control, validate_control
from app.calculations import calculation_sites


def _operand(text, values):
    text = text.strip()
    if text in values:
        return values[text]
    if text.upper() == "*BLANKS":
        return ""
    if text.startswith("'") and text.endswith("'"):
        return text[1:-1].replace("''", "'")
    if match := re.fullmatch(r"%abs\((\w+)\)", text, re.I):
        return abs(_operand(match[1], values))
    if re.fullmatch(r"-?\d+(?:\.\d+)?", text):
        return Decimal(text)
    if text.startswith("(") and text[1:].lstrip().upper().startswith("SELECT"):
        # The independently supplied total represents the correlated subquery.
        return values["issued_total"]
    if "+" in text:
        return sum(_operand(part, values) for part in text.split("+"))
    raise ValueError(f"Unsupported fixture operand {text!r}.")


def _predicate(tree, values):
    operation = tree.get("operator")
    if operation:
        terms = (_predicate(item, values) for item in tree["operands"])
        return all(terms) if operation == "AND" else any(terms) if operation == "OR" else not next(terms)
    match = re.fullmatch(r"(.+?)(<>|>=|<=|>|<|=)(.+)", tree["condition"], re.S)
    left, comparison, right = match.groups()
    compare = {"<>": operator.ne, ">=": operator.ge, "<=": operator.le,
               ">": operator.gt, "<": operator.lt, "=": operator.eq}
    return compare[comparison](_operand(left, values), _operand(right, values))


def outcome(control, case):
    """Exercise fixture inputs with prior non-calculation prerequisites satisfied."""
    values = {name: Decimal(str(value)) if isinstance(value, (int, float)) else value
              for name, value in case["values"].items()}
    if control["predicates"]:
        predicate, = control["predicates"]
        return _predicate(predicate["boolean"], values)
    guards = {row["line"]: row for row in control["guards"]}
    updates = {int(line): value for line, value in case.get("updates", {}).items()}
    result, active = case.get("initial", "continue"), {}
    for line in sorted(guards.keys() | updates.keys()):
        if line in updates:
            parents = [row["line"] for row in guards.values()
                       if any(statement["line"] == line for statement in row["statements"])]
            if not parents:
                raise ValueError("Fixture update is outside the captured decision.")
            if all(active.get(parent, True) for parent in parents):
                values.update(updates[line])
            continue
        row = guards[line]
        active[line] = all(active.get(parent, True) for parent in row["parents"]) and (
            not row["condition"] or _predicate(boolean_shape(row["condition"]), values))
        if active[line] and row["result"]:
            result = row["result"]
        if active[line] and row["disposition"] == "return":
            break
    return result


def assess_accuracy(archive, scenarios, document):
    results = []
    for fixture in scenarios:
        path, = [name for name in archive.namelist() if PurePosixPath(name).name == fixture["member"]]
        kind = next(row["kind"] for row in document["inventory"] if row["path"] == path)
        lines = archive.read(path).decode("utf-8-sig").splitlines()
        sites = [site for site in calculation_sites(path, kind, lines)
                 if not fixture["lines"] or site["line"] in fixture["lines"]]
        control = source_control(lines, kind, sites)
        if "expected_guards" in fixture:
            source_matches = [[row[key] for key in ("line", "result", "disposition")]
                              for row in control["guards"]] == fixture["expected_guards"]
        else:
            source_matches = any(row["line"] == fixture["predicate_line"] and all(
                term in row["predicate"] for term in fixture["predicate_terms"]) for row in control["predicates"])
        ids = {site["id"] for site in sites}
        notes = [row for row in document["calculation_documentation"] if ids.intersection(row["sites"])]
        prose = " ".join(item for row in notes for item in [row["text"], row["detail"]["formula"],
                         *row["detail"]["steps"], *row["detail"]["outputs"]])
        forbidden_prose = [pattern for pattern in fixture.get("forbidden_prose", []) if re.search(pattern, prose, re.I)]
        missing_prose = [pattern for pattern in fixture.get("required_prose", []) if not re.search(pattern, prose, re.I)]
        published_matches = bool(notes) and all(
            row.get("source_control") == control
            and not validate_control(control, row["detail"]["calculation"].get("control") or {},
                                     [(loc["start"], loc["end"]) for loc in row["locations"]
                                      if loc["path"] == path and loc["role"] == "direct"])
            and not narrative_conflicts(control, row["detail"]) for row in notes) and not (forbidden_prose or missing_prose)
        cases = []
        for case in fixture["cases"]:
            result = outcome(control, case)
            cases.append({"name": case["name"], "expected": case["outcome"], "observed": result,
                          "passed": result == case["outcome"]})
        results.append({"member": path, "source_matches": source_matches, "published_matches": published_matches,
                        "forbidden_prose_found": forbidden_prose, "required_prose_missing": missing_prose, "cases": cases})
    return results


def scan_remaining(archive, document):
    """Check unchanged narratives for the same explicit contradiction patterns."""
    kinds = {row["path"]: row["kind"] for row in document["inventory"]}
    scanned, conflicts = 0, []
    for note in document["calculation_documentation"]:
        if note.get("source_control"):
            continue
        path = note["path"]
        lines = archive.read(path).decode("utf-8-sig").splitlines()
        sites = [site for site in calculation_sites(path, kinds[path], lines) if site["id"] in note["sites"]]
        control = source_control(lines, kinds[path], sites)
        scanned += 1
        if problems := narrative_conflicts(control, note["detail"]):
            conflicts.append({"member": path, "note": note["id"], "conflicts": problems})
    return {"notes_screened": scanned, "conflicts": conflicts}
