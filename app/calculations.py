"""Discover calculation candidates and verify their authored source references."""
import ast
import operator
import re
from decimal import Decimal, DecimalException, localcontext

from .catalog import declared_layouts, sql_items
from .discovery import DDS
from .maintenance import code_lines
from .store import digest

RPG = {"RPG", "RPGLE", "SQLRPGLE"}
MATERIAL_FIELDS = ("purpose", "formula", "preconditions", "steps", "outputs", "precision_rounding")
ARITHMETIC = re.compile(r"[\w)]\s*[-+*/]\s*[:\w(]", re.I)
CONVERSION = re.compile(r"%(?:DEC|DECH|INT|INTH|UNS|UNSH|FLOAT)\(", re.I)
NUMERIC_FUNCTION = re.compile(r"%(?:ABS|REM|DIV)\([^()]*\)", re.I)
SIMPLE_LIMIT = re.compile(r"^([\w@$#]+)\s*(?:>=|<=|>|<)\s*([\w@$#]+(?:\.\d+)?)$", re.I)
AGGREGATE = re.compile(r"\b(?:SUM|AVG|MIN|MAX)\s*\(", re.I)
COMPARISON = re.compile(r"^\s*(?:IF|ELSEIF|WHEN)\s+(.+?)(?:<>|>=|<=|>|<|=)(.+)$", re.I)
ASSIGNMENT = re.compile(r"^\s*(?:EVAL(?:\([A-Z]+\))?\s+)?([\w@$#.]+)\s*(\+=|-=|\*=|/=|=)\s*(.+)$", re.I)
COBOL_ARITHMETIC = re.compile(r"^\s*(?:COMPUTE|ADD|SUBTRACT|MULTIPLY|DIVIDE)\s+(.+)", re.I)
FIXED_ARITHMETIC = re.compile(r"\b(?:ADD|SUB|MULT|DIV|Z-ADD|Z-SUB|EVAL(?:\([A-Z]+\))?)\s+\S", re.I)
SQL = re.compile(r"\bEXEC\s+SQL\b", re.I)
SQL_BOUNDARY = re.compile(r"\b(?:INTO|FROM|WHERE)\b", re.I)
SQL_STATEMENT = re.compile(r"\b(?:SELECT\s+|SET\s+)(.+)", re.I)
LITERAL = re.compile(r"'(?:[^']|'')*'")
RPG_NUMERIC = re.compile(r"\b([\w@$#]+)\s+(PACKED|ZONED)\s*\(\s*(\d+)\s*(?::\s*(\d+))?\s*\)", re.I)
COBOL_NUMERIC = re.compile(r"\b[0-9]{2}\s+([\w-]+)\s+PIC(?:TURE)?\s+(?:IS\s+)?(S?(?:9(?:\(\d+\))?)+(?:V(?:9(?:\(\d+\))?)+)?)"
                           r"(?:\s+(?:USAGE\s+(?:IS\s+)?)?(COMP-3|PACKED-DECIMAL|DISPLAY))?(?=[\s.]|$)", re.I)


def normalized(text):
    return re.sub(r"\s+", "", text).casefold().rstrip(";.")


def counter_update(variable, operator_token, expression):
    rhs = normalized(expression)
    return (operator_token in {"+=", "-="} and rhs == "1"
            or operator_token == "=" and rhs in {f"{variable.casefold()}+1", f"{variable.casefold()}-1"})


def calculation_sites(path, kind, lines):
    """Index IBM i numeric syntax. Business meaning remains an authoring decision."""
    if kind not in RPG | {"COBOL", "Db2 SQL", "CL"}:
        return []
    entries = list(code_lines(lines, kind))
    decimal_variables = {name for name, _ in declared_numeric(lines, kind)} if kind in RPG else set()
    sites = []
    for index, (number, code) in enumerate(entries):
        original = lines[number - 1]
        expressions = []
        statement_lines = [(number, code)]
        if kind == "COBOL":
            if match := COBOL_ARITHMETIC.match(code):
                expression = match[1].rstrip(".")
                if not re.match(r"^(?:ADD|SUBTRACT)\s+1\s+(?:TO|FROM)\s+[\w-]+\.?$", code, re.I):
                    expressions.append(("COBOL arithmetic", expression.split("=", 1)[-1].strip()))
        elif kind in RPG and original[5:6].upper() == "C" and (
                not original[:5].strip() or original[:5].strip().isdigit()):
            if match := FIXED_ARITHMETIC.search(code):
                expressions.append(("fixed-format RPG arithmetic", code[match.start():]))
        elif kind == "Db2 SQL" or SQL.search(code):
            if kind == "Db2 SQL" and not SQL_STATEMENT.search(code):
                continue
            sql = code
            if ";" not in code:
                continuation = []
                for continuation_line, part in entries[index + 1:index + 8]:
                    statement_lines.append((continuation_line, part))
                    continuation.append(part)
                    if ";" in part:
                        break
                sql = " ".join([code, *continuation])
            for statement in re.finditer(r"\b(?:SELECT\s+|SET\s+)", sql, re.I):
                selected = SQL_BOUNDARY.split(sql[statement.end():], maxsplit=1)[0].strip().rstrip(";")
                for item, _ in sql_items(f"({selected})", 1):
                    expression = re.split(r"\s+AS\s+", item, maxsplit=1, flags=re.I)[0].strip()
                    if re.search(r"\bUPDATE\b", sql[:statement.start()], re.I):
                        target, _, expression = expression.partition("=")
                        if counter_update(target.strip(), "=", expression):
                            continue
                        expression = expression.strip()
                    if AGGREGATE.search(expression) and not re.fullmatch(
                            r"(?:COALESCE\()?MAX\([^)]*\)(?:,0\))?\+1", normalized(expression).upper()):
                        expressions.append(("SQL aggregate", expression))
                    elif ARITHMETIC.search(LITERAL.sub("", expression)) and not re.search(r"\bMAX\s*\(", expression, re.I):
                        expressions.append(("SQL arithmetic", expression))
        elif kind in RPG:
            for part in re.split(r";(?=(?:[^']*'[^']*')*[^']*$)", code):
                if condition := COMPARISON.match(part):
                    predicate = re.sub(r"^\s*(?:IF|ELSEIF|WHEN)\s+", "", part, flags=re.I).strip()
                    for match in NUMERIC_FUNCTION.finditer(predicate):
                        expressions.append(("RPG arithmetic guard", match[0]))
                    if limit := SIMPLE_LIMIT.fullmatch(predicate):
                        left, right = limit.groups()
                        if left.casefold() in decimal_variables and (
                            right.casefold() in decimal_variables
                            or re.fullmatch(r"\d+(?:\.\d+)?", right) and Decimal(right) > 1
                        ):
                            expressions.append(("RPG numeric limit", predicate))
                    for expression in condition.groups():
                        if ARITHMETIC.search(LITERAL.sub("", expression)):
                            expressions.append(("RPG arithmetic guard", expression.strip()))
                elif assignment := ASSIGNMENT.match(part):
                    name, token, expression = assignment.groups()
                    if counter_update(name, token, expression):
                        continue
                    # Once a statement contains a quoted string and concatenation, the
                    # numeric operation belongs to another statement or conversion.
                    if CONVERSION.search(expression):
                        expressions.append(("RPG numeric conversion", expression.strip()))
                    elif not LITERAL.search(expression) and (token != "=" or ARITHMETIC.search(expression)):
                        expressions.append(("RPG arithmetic", expression.strip() if token == "=" else part.strip()))
        for category, expression in dict.fromkeys(expressions):
            anchor = next((line for line, statement in statement_lines if normalized(expression) in normalized(statement)), number)
            sites.append({"id": "calculation-" + digest(f"{path}/{anchor}/{normalized(expression)}".encode())[:24],
                          "path": path, "line": anchor, "category": category, "expression": expression})
    return list({site["id"]: site for site in sites}.values())


def declared_numeric(lines, kind):
    """Return precision and scale only for declarations the export establishes."""
    def cobol_digits(picture):
        return sum(int(match[1] or 1) for match in re.finditer(r"9(?:\((\d+)\))?", picture))

    for line, text in code_lines(lines, kind):
        if kind in RPG | {"Copybook"}:
            for name, datatype, precision, scale in RPG_NUMERIC.findall(text):
                yield name.casefold(), {"line": line, "type": datatype.upper(),
                                        "precision": int(precision), "scale": int(scale or 0)}
        if kind in {"COBOL", "Copybook"}:
            for name, picture, storage in COBOL_NUMERIC.findall(text):
                picture = picture.upper()
                whole, _, fractional = picture.partition("V")
                scale = cobol_digits(fractional)
                yield name.casefold(), {"line": line, "type": f'PIC {picture}{f" {storage.upper()}" if storage else ""}',
                                        "precision": cobol_digits(whole) + scale, "scale": scale,
                                        "signed": picture.startswith("S")}


def verified_sites(sites, expressions, locations):
    expected = {normalized(expression) for expression in expressions}
    matches = [site for site in sites if normalized(site["expression"]) in expected
               and any(first <= site["line"] <= last for first, last in locations)]
    return matches if expected and expected == {normalized(site["expression"]) for site in matches} else []


def published_notes(notes):
    """Suppress incomplete duplicates once qualified notes cover their source sites."""
    covered = {site for note in notes if not note["missing_detail"] for site in note["sites"]}
    return [note for note in notes if not note["missing_detail"] or set(note["sites"]) - covered]


def verify_note(row, sources, sites_by_path, legacy=()):
    detail = row.get("detail") or {}
    structured = detail.get("calculation") or {}
    if row.get("certainty") != "observed" or not structured.get("expressions"):
        return None
    locations = []
    for loc in detail.get("evidence_locations", []):
        ref = sources.resolve(loc["evidence_id"])
        if loc["evidence_id"] not in row["evidence"] or not ref or not (
                ref["start"] <= loc["start"] <= loc["end"] <= ref["end"]):
            continue
        locations.append({"path": ref["path"], **loc})
    direct = {loc["path"] for loc in locations if loc["role"] == "direct"}
    expressions = {normalized(re.sub(r"\s+\((?:implemented at|source:|evidence:)\s+[^()]+\)\s*$", "", expression, flags=re.I))
                   for expression in structured["expressions"]}
    matches = {}
    for path in direct:
        lines = sources.lines(path)
        spans = [loc for loc in locations if loc["path"] == path and loc["role"] == "direct"]
        matches[path] = []
        for site in sites_by_path.get(path, []):
            technical = normalized(site["expression"])
            for loc in spans:
                ref = sources.resolve(loc["evidence_id"])
                if not ref["start"] <= site["line"] <= ref["end"]:
                    continue
                fragment = normalized(" ".join(lines[ref["start"] - 1:ref["end"]]))
                if any(technical in expression and expression in fragment for expression in expressions):
                    matches[path].append(site)
                    if not loc["start"] <= site["line"] <= loc["end"]:
                        locations.append({**loc, "start": site["line"], "end": site["line"]})
                    break
    implementing = [(path, sites) for path, sites in matches.items() if sites]
    if len(implementing) != 1:
        return None
    path, sites = implementing[0]
    checked = list(dict.fromkeys(site["expression"] for site in sites))
    example = verified_example(structured.get("example"), checked)
    if not example and structured.get("example"):
        for expression in checked:
            if example := illustrative_intermediate(structured["example"], expression):
                break
    formula = detail.get("formula")
    if not formula and structured.get("inputs"):
        operands = {item["variable"].lstrip(":").casefold(): item["meaning"] for item in structured["inputs"]}
        formulas = []
        for expression in checked:
            absolute = re.fullmatch(r"%abs\(\s*(\w+)\s*\)", expression, re.I)
            if absolute and absolute[1].casefold() in operands:
                formulas.append(f'Absolute value of {operands[absolute[1].casefold()]}.')
                continue
            aggregate = re.fullmatch(r"(?:COALESCE\((?=\w))?(SUM|AVG|MIN|MAX)\(\s*([\w.]+)\s*\)(?:,\s*0\))?",
                                     expression, re.I)
            if aggregate:
                operations = {"SUM": "Sum", "AVG": "Average", "MIN": "Take the minimum of", "MAX": "Take the maximum of"}
                operand = operands.get(aggregate[2].casefold(), aggregate[2])
                fallback = " Use zero when the aggregate is null." if expression.upper().startswith("COALESCE") else ""
                formulas.append(f"{operations[aggregate[1].upper()]} {operand} over the rows selected by the query.{fallback}")
                continue
            token = r"[a-zA-Z_][\w]*(?:\.[a-zA-Z_][\w]*)?" if sources.paths[path]["kind"] != "COBOL" else r"[a-zA-Z_][\w-]*"
            names = re.findall(token, expression)
            if names and ARITHMETIC.search(expression) and all(name.casefold() in operands for name in names):
                formulas.append(re.sub(token, lambda match: f'({operands[match[0].casefold()]})', expression))
        formula = "; ".join(formulas)
    if not formula:
        for claim in legacy:
            old = claim.get("detail") or {}
            old_text = [old.get("formula") or "", *old.get("steps", [])]
            if old.get("formula") and any(normalized(site["expression"]) in normalized(text)
                                           for site in sites for text in old_text):
                formula = old["formula"]
                break
    declarations = {}
    for source_path in dict.fromkeys([path, *(loc["path"] for loc in locations if loc["role"] == "declaration")]):
        kind = sources.paths[source_path]["kind"]
        lines = sources.lines(source_path)
        for name, declaration in declared_numeric(lines, kind):
            declarations.setdefault(name, {"path": source_path, **declaration})
        if kind in DDS | {"Db2 SQL"}:
            for layout in declared_layouts(source_path, lines, kind, sources.paths[source_path]["member"]):
                for field in layout["fields"]:
                    if field.get("scale") is not None and (precision := field.get("length") or field.get("size")):
                        declarations.setdefault(field["name"].casefold(), {"path": source_path, "line": field["line"],
                                                "type": field["type"], "precision": precision, "scale": field["scale"]})
    numeric = {item["variable"]: declarations[name] for item in structured["inputs"]
               if (name := item["variable"].lstrip(":").rsplit(".", 1)[-1].casefold()) in declarations}
    precision = detail.get("precision_rounding")
    if not precision and numeric:
        precision = "The linked declarations establish field precision and scale. Intermediate rounding and assignment conversions require source review."
    material = {**detail, "formula": formula, "precision_rounding": precision}
    missing = [name for name in MATERIAL_FIELDS if not material.get(name)]
    if not structured.get("inputs"):
        missing.append("calculation inputs and data sources")
    if not detail.get("branches") and any(site["category"] in {"RPG arithmetic guard", "RPG numeric limit"} for site in sites):
        missing.append("comparison outcomes")
    title = row.get("heading") or detail.get("subfunction") or detail.get("purpose")
    return {"id": "calculation-note-" + digest(f'{path}/{title}/{sites[0]["line"]}'.encode())[:24],
            "path": path, "title": title, "feature": row.get("feature"),
            "text": row["text"], "detail": {**material, "calculation": {**structured, "expressions": checked, "example": example}},
            "sites": [site["id"] for site in sites], "locations": locations, "missing_detail": missing,
            "numeric_declarations": numeric,
            "example_status": "arithmetic verified" if example else
            "invalid example omitted" if structured.get("example") else "not supplied"}


def verified_example(example, expressions):
    """Verify a bounded numerical example without executing model-supplied code."""
    if not example or normalized(example["expression"]) not in {normalized(item) for item in expressions}:
        return None
    expression = example["expression"].strip().rstrip(";")
    bindings = example["values"]
    if not 0 < len(bindings) <= 12 or len(expression) > 100:
        return None
    try:
        with localcontext() as context:
            context.prec = 38
            expression = re.sub(r"%abs\(", "_absolute(", expression, flags=re.I)
            values = {}
            for index, binding in enumerate(bindings):
                name, value = binding["variable"], binding["value"]
                if not re.fullmatch(r"[A-Za-z_][\w-]*", name) or not re.fullmatch(r"-?\d{1,18}(?:\.\d{1,12})?", value):
                    return None
                alias = f"_operand_{index}"
                expression, found = re.subn(rf"(?<![\w-]){re.escape(name)}(?![\w-])", alias, expression, flags=re.I)
                if not found:
                    # Free-form RPG commonly omits whitespace around minus.
                    if "-" not in name and name.isidentifier():
                        expression, found = re.subn(rf"\b{re.escape(name)}\b", alias, expression, flags=re.I)
                if not found:
                    return None
                values[alias] = Decimal(value)
            operations = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv}

            def evaluate(node):
                if isinstance(node, ast.BinOp) and type(node.op) in operations:
                    return operations[type(node.op)](evaluate(node.left), evaluate(node.right))
                if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
                    value = evaluate(node.operand)
                    return -value if isinstance(node.op, ast.USub) else value
                if isinstance(node, ast.Name) and node.id in values:
                    return values[node.id]
                if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                        and node.func.id == "_absolute" and len(node.args) == 1 and not node.keywords):
                    return abs(evaluate(node.args[0]))
                if isinstance(node, ast.Constant) and type(node.value) in {int, float}:
                    token = ast.get_source_segment(expression, node)
                    if token and re.fullmatch(r"\d{1,18}(?:\.\d{1,12})?", token):
                        return Decimal(token)
                raise ValueError("An example must use numeric operands and arithmetic operators.")

            result = example["result"]
            computed = evaluate(ast.parse(expression, mode="eval").body)
            if result is None and computed.is_finite():
                return {**example, "result": format(computed, "f")}
            if re.fullmatch(r"-?\d{1,24}(?:\.\d{1,12})?", result) and computed == Decimal(result):
                return example
    except (DecimalException, RecursionError, SyntaxError, ValueError):
        pass
    return None


def illustrative_intermediate(example, expression):
    """Use the author's hypothetical values to compute an exact source expression."""
    if not re.fullmatch(r"[\w\s.+*/-]+", expression) or not ARITHMETIC.search(expression):
        return None
    names = set(re.findall(r"[a-zA-Z_][\w]*", expression.casefold()))
    values = [item for item in example["values"] if item["variable"].casefold() in names]
    if len(values) != len(names):
        return None
    return verified_example({"expression": expression, "values": values, "result": None}, [expression])
