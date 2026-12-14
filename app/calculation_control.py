"""Source control facts for validating calculation narratives."""
import re
from collections import Counter

from .catalog import mask_sql_comments
from .developer import result_sites
from .maintenance import code_lines

TOKENS = re.compile(r"""'(?:[^']|'')*'|"(?:[^"]|"")*"|[\w$#@]+|<>|<=|>=|[^\s]""")
RPG_PARTS = re.compile(r"(?:'(?:[^']|'')*'|[^';])+")
STATUS = re.compile(r"^(?:EVAL\s+)?([\w@$#]+)\s*=\s*'([A-Z][\w-]+)'$", re.I)


def tokens(text):
    return tuple(word if word.startswith(("'", '"')) else word.upper() for word in TOKENS.findall(text))


def _sql_words(sql):
    """Yield top-level SQL words, respecting CASE and nested queries."""
    depth = cases = 0
    for match in TOKENS.finditer(sql):
        word = match[0].upper()
        if word == "(":
            depth += 1
        elif word == ")":
            depth -= 1
        elif word == "CASE":
            cases += 1
        elif word == "END" and cases:
            cases -= 1
        elif depth == cases == 0:
            yield word, match.start(), match.end()


def boolean_shape(predicate):
    """Describe Boolean precedence without interpreting SQL operands or subqueries."""
    predicate = predicate.strip()
    if predicate.startswith("(") and predicate.endswith(")") and not list(_sql_words(predicate)):
        return boolean_shape(predicate[1:-1])
    splits = {"OR": [], "AND": []}
    between = False
    for word, start, end in _sql_words(predicate):
        if word == "BETWEEN":
            between = True
        elif word == "AND" and between:
            between = False
        elif word in splits:
            splits[word].append((start, end))
    for operator, positions in splits.items():
        if positions:
            start, parts = 0, []
            for left, right in positions:
                parts.append(boolean_shape(predicate[start:left]))
                start = right
            parts.append(boolean_shape(predicate[start:]))
            return {"operator": operator, "operands": parts}
    if match := re.match(r"NOT\b\s*", predicate, re.I):
        return {"operator": "NOT", "operands": [boolean_shape(predicate[match.end():])]}
    return {"condition": predicate}


def _sql_predicates(lines, selected):
    sql = mask_sql_comments("\n".join(lines))
    statements = []
    start = 0
    ends = [left for word, left, _ in _sql_words(sql) if word == ";"]
    for end in [*ends, len(sql)]:
        text = sql[start:end]
        first = sql.count("\n", 0, start) + 1
        last = sql.count("\n", 0, end) + 1
        start = end + 1
        if not any(first <= line <= last for line in selected):
            continue
        words = list(_sql_words(text))
        if not words or words[0][0] != "SELECT":
            continue
        for index, (word, left, right) in enumerate(words):
            if word != "WHERE":
                continue
            boundary = next((pos for token, pos, _ in words[index + 1:] if token in
                             {"GROUP", "ORDER", "HAVING", "FETCH", "UNION", "INTERSECT", "EXCEPT", "LIMIT"}), len(text))
            predicate = text[right:boundary].strip()
            if predicate:
                statements.append({"line": first + text.count("\n", 0, left),
                                   "end": first + text.count("\n", 0, right + len(text[right:boundary].rstrip())),
                                   "predicate": predicate, "boolean": boolean_shape(predicate)})
            if any(token in {"UNION", "INTERSECT", "EXCEPT"} for token, _, _ in words[index + 1:]):
                return []
            break
    return statements


def _rpg_decisions(lines, kind, selected):
    rows, stack = [], []
    result_variables = {row["parameter"].upper() for row in result_sites("", lines, kind)}
    for line, text in code_lines(lines, kind):
        for chunk in RPG_PARTS.findall(text):
            statement = chunk.strip()
            if match := re.match(r"^(IF|ELSEIF)\s+(.+)$|^(ELSE)$", statement, re.I):
                operation = (match[1] or match[3]).upper()
                alternative = None
                if operation != "IF":
                    if not stack:
                        return []
                    previous = stack.pop()
                    previous["end"] = line
                    alternative = previous["line"]
                row = {"line": line, "condition": match[2] or "", "alternative_to": alternative,
                       "parents": [item["line"] for item in stack], "result": None, "disposition": "branch",
                       "statements": []}
                rows.append(row)
                stack.append(row)
            elif statement.upper() == "ENDIF" and stack:
                stack.pop()["end"] = line
            elif statement and stack:
                row = stack[-1]
                row["statements"].append({"line": line, "statement": statement})
                if (status := STATUS.fullmatch(statement)) and status[1].upper() in result_variables:
                    row["result"] = status[2]
                    row["disposition"] = "assign"
                if re.match(r"^RETURN\b", statement, re.I):
                    row["disposition"] = "return"
    selected_rows = [row for row in rows if row["line"] in selected]
    result = [row for row in rows if row in selected_rows or any(
        selected_row["line"] in row["parents"] for selected_row in selected_rows)]
    if not result or any("end" not in row for row in result):
        return []
    if len({row["line"] for row in result}) != len(result):
        # A single source line can contain several decisions. A line-only claim
        # cannot name them independently.
        return []
    return result


def source_control(lines, kind, sites):
    """Project only controls related to the indexed calculation sites."""
    if kind == "Db2 SQL":
        return {"guards": [], "predicates": _sql_predicates(lines, {site["line"] for site in sites})}
    selected = {site["line"] for site in sites if site["category"] in {"RPG arithmetic guard", "RPG numeric limit"}}
    guards = _rpg_decisions(lines, kind, selected) if selected and kind in {"SQLRPGLE", "RPGLE", "RPG"} else []
    return {"guards": guards, "predicates": []}


def validate_control(source, authored, cited):
    """Validate the authored structured claim against cited source controls."""
    if not source["guards"] and not source["predicates"]:
        return ["no supported source control was established"]
    errors = []
    fields = ("line", "condition", "result", "disposition")
    supplied = [tuple(tokens(row[key]) if key == "condition" else row.get(key) for key in fields)
                for row in authored.get("guards", [])]
    expected = [tuple(tokens(row[key]) if key == "condition" else row.get(key) for key in fields)
                for row in source["guards"]]
    if supplied != expected:
        errors.append("guard order, condition, result or termination differs from source")
    supplied_sql = [(row["line"], tokens(row["predicate"])) for row in authored.get("predicates", [])]
    expected_sql = [(row["line"], tokens(row["predicate"])) for row in source["predicates"]]
    if supplied_sql != expected_sql:
        errors.append("complete SQL predicate differs from source")
    evidence_lines = {line for start, end in cited for line in range(start, end + 1)}
    required = {row["line"] for row in source["guards"]}
    required.update(item["line"] for row in source["guards"] for item in row["statements"])
    required.update(line for row in source["predicates"] for line in range(row["line"], row["end"] + 1))
    if not required <= evidence_lines:
        errors.append("direct citations do not cover the control statements")
    return errors


def narrative_conflicts(source, detail):
    """Flag explicit contradictions in authored steps and outcomes within the checked scope."""
    errors = []
    counts = Counter(row["result"].upper() for row in source["guards"] if row["result"])
    positions = {row["result"].upper(): index for index, row in enumerate(source["guards"])
                 if row["result"] and counts[row["result"].upper()] == 1}
    if positions:
        codes = re.compile(r"\b(?:" + "|".join(map(re.escape, positions)) + r")\b", re.I)
        mentions = list(dict.fromkeys(match[0].upper() for step in detail.get("steps", [])
                                      for match in codes.finditer(step)))
        order = [positions[code] for code in mentions]
        if order != sorted(order):
            errors.append("authored calculation steps contradict source result order")
    for branch in detail.get("branches", []):
        for guard in source["guards"]:
            if tokens(branch["condition"]) != tokens(guard["condition"]):
                continue
            if guard["disposition"] == "branch" and re.match(r"\s*(?:return|reject|set\b[^.]*\bto\b)\b",
                                                              branch["action"], re.I):
                errors.append("an intermediate guard is described as a final result")
    if any(row["disposition"] == "branch" for row in source["guards"]) and any(
        re.search(r"\b(?:set to|sets?|returns?)\b.{0,80}\bwhen escalation (?:is )?required\b", output, re.I)
        for output in detail.get("outputs", [])
    ):
        errors.append("escalation itself is described as assigning a final result")
    if any(row["disposition"] == "branch" for row in source["guards"]) and any(
        re.search(r"\b(?:success(?:ful)?\s+(?:authorization\s+)?(?:only\s+)?without escalation|"
                  r"(?:OK|success)\b.{0,50}\bonly (?:if|when)\b.{0,40}\bno escalation)\b", output, re.I)
        for output in detail.get("outputs", [])
    ):
        errors.append("success is described as requiring the validation branch to be skipped")
    if any(row["boolean"].get("operator") == "OR" for row in source["predicates"]):
        if any(re.search(r"\bif\b.{0,60}\b(?:prior|preceding|previous) operands?\b.{0,35}\bfalse\b.{0,25}\bevaluate\b",
                         branch["action"], re.I) for branch in detail.get("branches", [])):
            errors.append("SQL operand evaluation is described as depending on the order of OR operands")
        for branch in detail.get("branches", []):
            condition = branch["condition"]
            effect = " ".join([branch["action"], branch.get("outcome") or ""])
            if (re.search(r"\b(?:matches?|equal|no mismatch|otherwise)\b", condition, re.I)
                    and re.search(r"\b(?:no row|excluded|not returned)\b", effect, re.I)
                    and not re.search(r"\b(?:all|both|none|every|other|entire|complete)\b", condition, re.I)):
                errors.append("an individual comparison is described as determining SQL exclusion")
    return list(dict.fromkeys(errors))
