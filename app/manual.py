"""Deterministic projections for the maintenance manual and quality gates."""
import json
import os
import re
from bisect import bisect_right
from collections import Counter, defaultdict
from functools import lru_cache

from .catalog import DATABASE_KINDS, blank_sql_literals, declared_build_targets, declared_layouts, mask_sql_comments, sql_items
from .discovery import rpg_access_target
from .store import digest

SECRET = re.compile(r"""(?i)(\b(?:password|passwd|pwd|api[_-]?key|access[_-]?token|client[_-]?secret|accountkey)\s*(?:[:=]|\()\s*)(?:"[^"]*"|'[^']*'|[^\s;,)>]+)""")
AUTH = re.compile(r"(?i)(\bAuthorization\s*[:=]\s*Bearer\s+)\S+")
EMAIL = re.compile(r"(?i)\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b")
FORMATTED_ID = re.compile(r"(?<!\d)\d{3}-\d{2}-\d{4}(?!\d)")
INSERT = re.compile(r"(?i)(\bINSERT\s+INTO\b.*?\bVALUES\s*)\(.*", re.S)
EMBEDDED_INSERT = re.compile(r"\bEXEC\s+SQL\s+INSERT\s+INTO\b", re.I)
SQL_VALUES = re.compile(r"\bVALUES\s*(?=\()", re.I)
SQL_TOKEN = re.compile(r"'(?:[^']|'')*'|\"(?:[^\"]|\"\")*\"|:[A-Za-z_][\w.$#@]*|"
                       r"\d+(?:\.\d+)?(?:E[+-]?\d+)?|[\w@$#]+|[^\w\s]", re.I)
VALUE_WORDS = {"CAST", "COALESCE", "DECIMAL", "DATE", "TIME", "TIMESTAMP", "NULL", "DEFAULT",
               "CURRENT", "USER", "WITH", "ZONE", "SUBSTR", "SUBSTRING", "TRIM", "CHAR", "VARCHAR",
               "INTEGER", "SMALLINT", "BIGINT", "GRAPHIC", "UPPER", "LOWER", "ROUND", "REPLACE"}
ENV_SECRET = re.compile(r"(?i)(\bENVVAR\(\s*['\"]?(?:password|passwd|pwd|api[_-]?key|access[_-]?token|client[_-]?secret)['\"]?\s*\).*?\bVALUE\s*\(\s*)(?:'[^']*'|\"[^\"]*\"|[^)]+)")
FILE_USE = re.compile(r"^\s*DCL-F\s+([\w@$#]+)", re.I)
SCREEN_KEY = re.compile(r"\b(CA|CF)(\d\d)\s*\(([^)]*)\)", re.I)
SELECT = re.compile(r"\bSELECT\s+(.+?)\s+INTO\s+(.+?)\s+FROM\s+", re.I | re.S)
SQL_FIELD = re.compile(r"(?:(\w+)\.)?(\w+)")
SQL_CLAUSES = {"where", "join", "on", "group", "order", "having", "fetch", "for", "with",
               "inner", "left", "right", "outer", "cross", "union"}
SQL_FROM = re.compile(r"\b(?:FROM|JOIN)\s+((?:[\w@$#]+[./])?[\w@$#]+)(?:\s+(?:AS\s+)?"
                      rf"(?!(?:{'|'.join(sorted(SQL_CLAUSES))})\b)([\w@$#]+))?", re.I)
CRUD = {"CHAIN": "read", "READ": "read", "READE": "read", "READPE": "read", "READP": "read",
        "SETLL": "position", "SETGT": "position",
        "WRITE": "create", "UPDATE": "update", "DELETE": "delete", "EXFMT": "display", "READC": "display",
        "SQL read": "read", "SQL insert": "create", "SQL update": "update", "SQL delete": "delete"}
SQL_TARGETS = {
    "SQL read": r"\b(?:FROM|JOIN)\s+",
    "SQL insert": r"\b(?:INSERT|MERGE)\s+INTO\s+",
    "SQL update": r"\bUPDATE\s+",
    "SQL delete": r"\bDELETE\s+FROM\s+",
}
SQL_OBJECT = r'(?:"[^"]+"|[\w@$#]+)(?:\s*[./]\s*(?:"[^"]+"|[\w@$#]+))?'
EXPORTED_PROCEDURE = re.compile(r"^\s*EXPORT\s+SYMBOL\(\s*'([\w$#@.-]+)'", re.I)
EXTERNAL_PROTOTYPE = re.compile(r"^\s*DCL-PR\s+[\w$#@]+\b[^;]*?\bEXTPROC\(\s*'([\w$#@.-]+)'", re.I)


def normalized_target(target):
    return re.sub(r'[\s"]+', "", target).upper().replace("/", ".")


def redact_text(value):
    value = SECRET.sub(r"\1[redacted]", value)
    value = AUTH.sub(r"\1[redacted]", value)
    value = ENV_SECRET.sub(r"\1[redacted]", value)
    return INSERT.sub(r"\1([data payload redacted])", redact_identifiers(protect_literals(value)))


@lru_cache(maxsize=8)
def protected_literals(setting):
    if not setting:
        return None
    try:
        values = json.loads(setting)
    except (ValueError, TypeError) as exc:
        raise ValueError("IBMI_PROTECTED_LITERALS must be a JSON array of strings.") from exc
    if (not isinstance(values, list) or len(values) > 128 or any(
            not isinstance(value, str) or not 1 <= len(value) <= 256 or "\n" in value or "\r" in value for value in values)):
        raise ValueError("IBMI_PROTECTED_LITERALS must contain up to 128 single-line strings.")
    if not values:
        return None
    alternatives = "|".join(re.escape(value) for value in sorted(set(values), key=len, reverse=True))
    return re.compile(rf"(?<![\w$#@])(?:{alternatives})(?![\w$#@])")


def protect_literals(value):
    pattern = protected_literals(os.getenv("IBMI_PROTECTED_LITERALS", ""))
    return pattern.sub("[protected literal redacted]", value) if pattern else value


def redact_identifiers(value):
    return FORMATTED_ID.sub("[identifier redacted]", EMAIL.sub("[email redacted]", value))


def projected_values(text, *, structural):
    """Retain parameterized SQL structure while masking literals without approved shapes."""
    without_literals = re.sub(r"'(?:[^']|'')*'|\"(?:[^\"]|\"\")*\"", "", text)
    if not structural or "'" in without_literals or '"' in without_literals or not re.search(
            r"(?<!:):[A-Za-z_]", without_literals):
        return re.sub(r"[^\r\n]+", "[data payload redacted]", text)

    def project(match):
        value = match[0]
        if value.startswith(":") or value.upper() in VALUE_WORDS or value in "(),+-*/%":
            return value
        if re.fullmatch(r"'(?:[A-Z]|0{4,12})'|[0-9]{1,3}", value):
            return value
        if value[0:1] in {"'", '"'}:
            return "[text literal redacted]"
        if value.isdecimal():
            return "[numeric literal redacted]"
        return "[expression token redacted]"

    return SQL_TOKEN.sub(project, text)


def redact_lines(lines, *, structural=False):
    """Project SQL and unrelated secrets without changing original line coordinates."""
    policy = os.getenv("IBMI_SQL_EVIDENCE_POLICY", "structured")
    if policy not in {"structured", "conservative"}:
        raise ValueError("IBMI_SQL_EVIDENCE_POLICY must be structured or conservative.")
    structural = structural and policy == "structured"
    original = "\n".join(lines)
    # A quoted semicolon does not terminate a VALUES statement.
    pattern = re.compile(r"\bINSERT\s+INTO\b(?:'(?:[^']|'')*(?:'|\Z)|[^;'])*(?=;|\Z)", re.I)

    def project(match):
        contents = match[0]
        values = SQL_VALUES.search(contents)
        if values is None:
            return contents
        start = original.rfind("\n", 0, match.start()) + 1
        embedded = structural and EMBEDDED_INSERT.search(original[start:match.start()] + "INSERT INTO") is not None
        return contents[:values.end()] + projected_values(contents[values.end():], structural=embedded)

    source = pattern.sub(project, original)
    for line in source.split("\n") if lines else ():
        line = SECRET.sub(r"\1[redacted]", line)
        line = AUTH.sub(r"\1[redacted]", line)
        yield redact_identifiers(protect_literals(ENV_SECRET.sub(r"\1[redacted]", line)))


def redact_record(value):
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, list):
        return [redact_record(item) for item in value]
    if isinstance(value, dict):
        return {key: redact_record(item) for key, item in value.items()}
    return value


def stable_id(prefix, *parts):
    return prefix + "-" + digest("\x00".join(str(part).strip().casefold() for part in parts).encode())[:24]


def verdicts_for(review):
    priority = {"supported": 0, "qualified": 1, "unsupported": 2, "contradictory": 3}
    verdicts = {}
    for entry in review.get("verdicts", []):
        previous = verdicts.get(entry["claim_id"])
        if previous is None or priority[entry["status"]] > priority[previous["status"]]:
            verdicts[entry["claim_id"]] = entry
    return verdicts


def evidence_status(verdict, flags):
    if flags:
        return "blocking issue"
    return verdict["status"] if verdict else "not validated"


def reconcile_edges(discovery, reviewed, snapshot, *, semantic_review=True):
    """Prefer checked declaration edges at the same call site; keep distinct reviewed findings."""
    facts = {row["id"]: row for row in discovery["facts"]}
    base = {}
    candidates = defaultdict(list)
    checked = {}
    sql_sites = {}
    source_lines = {}
    build_statements = {}
    identities = defaultdict(set)
    record_formats = defaultdict(set)
    declared_files = defaultdict(set)
    data_kinds = DATABASE_KINDS | {"Display file", "Printer file"}
    program_kinds = {"RPG", "RPGLE", "SQLRPGLE", "COBOL", "CL"}
    for path, member in snapshot.paths.items():
        name = member["member"].upper()
        identities[name].add(path)
        identities[path.replace("\\", "/").casefold()].add(path)
        if member.get("library"):
            identities[f'{member["library"].upper()}.{name}'].add(path)
        if member["kind"] in data_kinds:
            for layout in declared_layouts(path, snapshot.lines(path), member["kind"], name):
                if layout["name"]:
                    token = normalized_target(layout["name"])
                    record_formats[token].add(path)
                    if member["kind"] == "Db2 SQL":
                        identities[token].add(path)
                        identities[token.split(".")[-1]].add(path)
    for declaration in declared_build_targets(snapshot):
        if target := declaration["source_path"]:
            build_statements[declaration["path"], declaration["line"], declaration["member"]] = target
            if declaration["library"]:
                identities[f'{declaration["library"]}.{declaration["object"]}'].add(target)
            identities[declaration["object"]].add(target)

    def resolve_target(row):
        target = row["target"]
        category = row["category"]
        if category == "SQL call":
            return  # Discovery binds only source-declared SQL procedures.
        kinds = (program_kinds if category in {"program call", "program invocation", "program prototype"}
                 else data_kinds if category in {"file declaration", "record I/O", "record write",
                                               "record update", "record delete",
                                               "printer write", "display write", "logical file base",
                                               "SQL read", "SQL insert", "SQL update", "SQL delete", "SQL constraint",
                                               "SQL view base", "SQL index base"}
                 else None)
        exact = target.replace("\\", "/").casefold()
        key = normalized_target(target)
        matches = identities.get(exact, set()) | identities.get(key, set())
        basis = "exact exported member or declared build identity"
        if category in {"record I/O", "record write", "record update", "record delete",
                        "printer write", "display write"}:
            matches = (matches & declared_files[row["path"]]) | (
                record_formats.get(key, set()) & declared_files[row["path"]])
            basis = "file or DDS record format in a declared file"
        if kinds:
            matches = {path for path in matches if snapshot.paths[path]["kind"] in kinds}
            if category in {"record update", "record delete"}:
                matches = {path for path in matches if snapshot.paths[path]["kind"] not in {"Printer file", "Display file"}}
        else:
            return
        row["candidate_targets"] = sorted(matches)
        if row.get("claim_id") and row["resolved"] not in matches:
            row.update(resolved="", resolution="unresolved", resolution_basis="agent target is unconfirmed")
        if row["resolved"]:
            return
        if len(matches) == 1:
            row.update(resolved=next(iter(matches)), resolution="export candidate", resolution_basis=basis)
        elif matches:
            row["resolution"] = "ambiguous"
        elif not re.fullmatch(r"[\w@$#]+(?:[./][\w@$#]+)?", target.strip()):
            row["resolution_basis"] = "target is not a single source object identity"

    def operation_lines(path, category, target):
        if path not in sql_sites:
            source = blank_sql_literals(mask_sql_comments("\n".join(source_lines[path])))
            starts = [0, *(m.end() for m in re.finditer("\n", source))]
            sites = defaultdict(set)
            for operation, pattern in SQL_TARGETS.items():
                for match in re.finditer(pattern + f"({SQL_OBJECT})", source, re.I):
                    if operation == "SQL update" and not re.match(r"\s+SET\b", source[match.end():], re.I):
                        continue
                    if operation == "SQL read" and re.search(r"\bDELETE\s*$", source[max(0, match.start()-35):match.start()], re.I):
                        continue
                    sites[operation, normalized_target(match[1])].add(bisect_right(starts, match.start()))
            sql_sites[path] = sites
        return sql_sites[path].get((category, normalized_target(target)), ())

    def signature(edge):
        category = "program" if edge["category"] in {"program call", "program invocation"} else edge["category"]
        return edge["path"], category, edge.get("resolved") or normalized_target(edge["target"])

    for edge in discovery["edges"]:
        if edge["category"] != "file declaration":
            continue
        declaration = dict(edge)
        resolve_target(declaration)
        if declaration["resolved"]:
            declared_files[declaration["path"]].add(declaration["resolved"])

    for edge in discovery["edges"]:
        path = edge["path"]
        fact = facts.get(edge["id"])
        if not fact or path not in snapshot.paths:
            continue
        if path not in checked:
            source_lines[path] = snapshot.lines(path)
            checked[path] = len(source_lines[path])
        if fact["path"] != path or fact["start"] != edge["start"] or not 1 <= edge["start"] <= checked[path]:
            continue
        if edge["category"] in SQL_TARGETS and edge["start"] not in operation_lines(path, edge["category"], edge["target"]):
            continue
        row = {**edge, "provenance": "deterministic declaration", "evidence": [edge["id"]]}
        if row["category"] == "build member" and (candidate := build_statements.get(
                (path, row["start"], normalized_target(row["target"])))):
            row.update(resolved=candidate, resolution="export candidate", resolution_basis="build command source file and object type")
        if row["category"] in {"record I/O", "record write", "record update", "record delete",
                               "printer write", "display write"} and snapshot.paths[path]["kind"] in {"RPG", "RPGLE", "SQLRPGLE"}:
            statement = source_lines[path][row["start"] - 1]
            if access := rpg_access_target(statement):
                operation, target = access
                if target != row["target"]:
                    row.update(target=target, resolved="", resolution="unresolved", original_target=row["target"],
                               resolution_basis="RPG record operand position")
        if edge["category"] == "program call" and re.match(r"\s*DCL-PR\b", source_lines[path][edge["start"] - 1], re.I):
            row["category"] = "program prototype"
        resolve_target(row)
        base[edge["id"]] = row
        candidates[signature(row)].append(row)
    extras = []
    statement_patterns = {
        "copybook": r"/\s*(?:COPY|INCLUDE)\b|\bCOPY\b",
        "logical file base": r"\b(?:PFILE|JFILE)\s*\(",
        "file declaration": r"\b(?:DCL-F|CRTPF|CRTLF|CRTDSPF|CRTPRTF)\b",
        "program call": r"\b(?:CALL|CALLP|SBMJOB)\b",
        "program prototype": r"\b(?:EXTPGM|DCL-PR)\b",
    }
    for edge in reviewed:
        path = edge["path"]
        if path not in source_lines:
            if path not in snapshot.paths:
                continue
            source_lines[path] = snapshot.lines(path)
        spans = [snapshot.resolve(key) for key in edge.get("evidence", [])]
        if edge.get("origin_verification") == "unsupported" or edge.get("resolution") == "unsupported binding":
            extras.append({**edge, "resolved": "", "resolution": "unsupported binding",
                           "resolution_basis": edge.get("resolution_basis", "analyst relationship lacks cited statement support"),
                           "provenance": "rejected agent binding"})
            continue
        if edge["category"] in SQL_TARGETS:
            locations = sorted(line for line in operation_lines(edge["path"], edge["category"], edge["target"])
                               if any(span and span["path"] == edge["path"] and span["start"] <= line <= span["end"]
                                      for span in spans))
            if len(locations) != 1:
                continue
            edge = {**edge, "start": locations[0]}
        if edge["category"] in {"program call", "program invocation"} and 1 <= edge["start"] <= len(source_lines[path]):
            if re.match(r"\s*DCL-PR\b", source_lines[path][edge["start"] - 1], re.I):
                edge = {**edge, "category": "program prototype"}
        edge = {**edge}
        resolve_target(edge)
        matches = [row for row in candidates[signature(edge)]
                   if (row["start"] == edge["start"] if edge.get("origin_verification") else True)
                   and any(span and span["path"] == row["path"] and span["start"] <= row["start"] <= span["end"]
                          for span in spans)]
        if len(matches) == 1:
            row = matches[0]
            if not edge["resolved"] or row["resolved"] == edge["resolved"]:
                row["evidence"] = list(dict.fromkeys([*row["evidence"], *edge.get("evidence", [])]))
                row.setdefault("supporting_claims", []).append(edge["claim_id"])
                continue
        row = {**edge, "provenance": "reviewed agent finding" if semantic_review else "agent finding with checked citations"}
        token = normalized_target(row["target"]).rsplit(".", 1)[-1]
        if row["resolved"]:
            named_member = snapshot.paths[row["resolved"]]["member"].upper()
            tokens = {token, named_member}
            matched, identity_mentions = set(), set()
            for span in spans:
                if not span or span["path"] != path:
                    continue
                for line in range(span["start"], span["end"] + 1):
                    statement = source_lines[path][line - 1]
                    names = set(re.findall(r"[\w@$#]+", statement.upper()))
                    pattern = statement_patterns.get(row["category"])
                    if names.intersection(tokens):
                        identity_mentions.add(line)
                        if not pattern or re.search(pattern, statement, re.I):
                            matched.add(line)
            if row["category"] in SQL_TARGETS:
                matched = {row["start"]}
            if matched:
                for site in sorted(matched):
                    extras.append({**row, "start": site, "origin_verification": "source identity present at cited statement"})
                continue
            if row["category"] == "program call" and len(identity_mentions) == 1:
                row.update(category="program target declaration", start=next(iter(identity_mentions)),
                           resolution="runtime binding unverified",
                           origin_verification="literal source identity; executable invocation not established")
            else:
                row.update(resolved="", resolution="unresolved", origin_verification="target absent from cited source")
        elif not row.get("origin_verification"):
            row["origin_verification"] = "unverified agent relationship"
        if not re.fullmatch(r"[\w@$#-]+(?:[.,/][\w@$#-]+)*", row["target"].strip()):
            row["target_classification"] = "narrative or composite target"
        elif not row["resolved"]:
            row["target_classification"] = "unresolved literal target"
        extras.append(row)
    deduplicated = {}
    for row in [*base.values(), *extras]:
        key = (signature(row), row["start"], row["resolved"])
        current = deduplicated.setdefault(key, row)
        if current is not row:
            current["evidence"] = list(dict.fromkeys([*current["evidence"], *row["evidence"]]))
            claims = [*current.get("supporting_claims", []), *row.get("supporting_claims", [])]
            if row.get("claim_id"):
                claims.append(row["claim_id"])
            if claims:
                current["supporting_claims"] = list(dict.fromkeys(claims))
    return [*deduplicated.values(), *binder_candidates(snapshot)]


def binder_candidates(snapshot):
    """Index exported binder symbols without inferring actual service-program deployment."""
    symbols = defaultdict(list)
    for path, member in snapshot.paths.items():
        if member["kind"] == "Binder":
            for number, row in enumerate(snapshot.lines(path), 1):
                if export := EXPORTED_PROCEDURE.match(row):
                    symbols[export[1]].append({"path": path, "line": number})
    for path, member in snapshot.paths.items():
        if member["kind"] not in {"RPGLE", "SQLRPGLE", "Copybook"}:
            continue
        for number, row in enumerate(snapshot.lines(path), 1):
            prototype = EXTERNAL_PROTOTYPE.match(row)
            if not prototype:
                continue
            matching = symbols[prototype[1]]
            targets = {row["path"] for row in matching}
            resolution = "runtime binding unverified" if len(targets) == 1 else "ambiguous" if targets else "unresolved"
            ref = snapshot.read(path, number)
            yield {"id": stable_id("binding", path, number, prototype[1]), "path": path, "start": number,
                   "category": "external procedure prototype", "target": prototype[1], "resolution": resolution,
                   "resolved": next(iter(targets)) if len(targets) == 1 else "", "provenance": "source declaration",
                   **({"declaration": matching[0]} if len(targets) == 1 else {}),
                   "evidence": [ref["id"]] if "id" in ref else []}


def sql_projection(path, lines, database):
    """Resolve bare or qualified fields projected directly into RPG host variables."""
    statement = []
    start_line = 1
    for line, text in enumerate(lines, 1):
        clean = re.sub(r"'(?:[^']|'')*'|//.*|--.*", " ", text)
        if re.search(r"\bEXEC\s+SQL\s+SELECT\b", clean, re.I):
            statement, start_line = [clean], line
        elif statement:
            statement.append(clean)
        if not statement or ";" not in clean:
            continue
        sql = "\n".join(statement).split(";", 1)[0]
        statement = []
        if len(re.findall(r"\bSELECT\b", sql, re.I)) != 1 or " UNION " in sql.upper():
            continue
        selected = SELECT.search(sql)
        if not selected:
            continue
        bindings, named = [], {}
        for match in SQL_FROM.finditer(sql, selected.start(2)):
            target = match[1].replace("/", ".").upper()
            choices = database.get(target, ())
            if len(choices) != 1:
                break
            layout = choices[0]
            alias = match[2]
            aliases = [target.split(".")[-1]]
            if alias and alias.casefold() not in SQL_CLAUSES:
                aliases.append(alias.upper())
            for name in aliases:
                named.setdefault(name, []).append(layout)
            bindings.append(layout)
        else:
            projection = selected[1].split(",")
            destinations = selected[2].split(",")
            if len(projection) != len(destinations):
                continue
            end_lines = [match.start() for match in re.finditer("\n", sql)]
            offset = selected.start(1)
            for expression, destination in zip(projection, destinations, strict=True):
                field = SQL_FIELD.fullmatch(expression.strip())
                host = re.fullmatch(r":([\w@$#]+)", destination.strip())
                location = offset + len(expression) - len(expression.lstrip())
                offset += len(expression) + 1
                if not (field and host):
                    continue
                candidates = named.get(field[1].upper(), []) if field[1] else bindings
                definitions = [(entry, column) for entry in candidates for column in entry["fields"]
                               if column["name"].upper() == field[2].upper()]
                if len(definitions) != 1:
                    continue
                layout, column = definitions[0]
                yield {"program": path, "line": start_line + bisect_right(end_lines, location),
                       "field": column["name"], "layout": layout["id"], "origin": layout["path"],
                       "declaration_line": column["line"], "flow": "SQL projection into host variable",
                       "destination": host[1].upper()}


def sql_write_bindings(path, lines, database):
    """Associate host bindings with named or provably positional exported columns."""
    source = mask_sql_comments("\n".join(lines))
    pattern = re.compile(rf"\bINSERT\s+INTO\s+({SQL_OBJECT})\s*(?:\(([^;()]+)\)\s*)?VALUES\s*\(", re.I)
    masked = blank_sql_literals(source)
    for match in pattern.finditer(masked):
        candidates = database.get(normalized_target(match[1]), ())
        if len(candidates) != 1:
            continue
        layout = candidates[0]
        declared = {normalized_target(field["name"]): field for field in layout["fields"]}
        names = [normalized_target(name) for name in match[2].split(",")] if match[2] else list(declared)
        values = list(sql_items(source, match.end()))
        if len(values) != len(names) or not all(name in declared for name in names):
            continue
        if re.match(r"\s*,", source[values[-1][1] + len(values[-1][0]) + 1:]) if values else False:
            continue
        for name, (expression, offset) in zip(names, values, strict=True):
            variables = list(dict.fromkeys(re.findall(r":([\w@$#]+)", blank_sql_literals(expression), re.I)))
            if not variables:
                continue
            field = declared[name]
            yield {"program": path, "line": source.count("\n", 0, offset) + 1,
                   "field": name, "layout": layout["id"], "origin": layout["path"],
                   "declaration_line": field["line"], "flow": "SQL bind to stored column",
                   "destination": f'{layout["name"]}.{name}', "input_variables": [item.upper() for item in variables],
                   "basis": "explicit columns" if match[2] else "exported record order; runtime schema unverified"}


def sql_update_bindings(path, lines, database):
    """Link simple source-visible Db2 UPDATE assignments to exported columns."""
    source = mask_sql_comments("\n".join(lines))
    masked = blank_sql_literals(source)
    update = re.compile(rf"\bUPDATE\s+({SQL_OBJECT})\s+SET\b", re.I)
    for statement in update.finditer(masked):
        candidates = database.get(normalized_target(statement[1]), ())
        if len(candidates) != 1:
            continue
        layout = candidates[0]
        columns = {normalized_target(column["name"]): column for column in layout["fields"]}
        offset = statement.end()
        end = masked.find(";", offset)
        end = len(masked) if end < 0 else end
        conditions = re.search(r"\b(?:WHERE|ORDER\s+BY|FETCH\s+FIRST)\b", masked[offset:end], re.I)
        if conditions:
            end = offset + conditions.start()
        for item, start in sql_items(source[:end] + ")", offset):
            assignment = re.fullmatch(rf"\s*({SQL_OBJECT})\s*=\s*(.+)", item, re.S)
            if not assignment:
                continue
            name = normalized_target(assignment[1]).split(".")[-1]
            if name not in columns:
                continue
            variables = list(dict.fromkeys(re.findall(r":([\w@$#]+)", blank_sql_literals(assignment[2]), re.I)))
            yield {"program": path, "line": source.count("\n", 0, start) + 1, "field": name,
                   "layout": layout["id"], "origin": layout["path"], "declaration_line": columns[name]["line"],
                   "flow": "SQL update assignment", "destination": f'{layout["name"]}.{name}',
                   "input_variables": [value.upper() for value in variables],
                   "basis": "explicit SQL SET assignment; runtime data effects unverified"}


def source_references(doc, snapshot):
    """Resolve only named file/record targets and keep exact call-site line numbers."""
    if snapshot is None:
        return [], [], []
    paths = {row["path"]: row for row in doc["inventory"]}
    layouts = defaultdict(list)
    database = defaultdict(list)
    for layout in doc["record_layouts"]:
        layouts[layout["path"]].append(layout)
        if layout["kind"] in DATABASE_KINDS:
            member = paths[layout["path"]]
            simple = layout["name"] if layout["kind"] == "Db2 SQL" else member["member"]
            keys = {simple.upper(), simple.upper().split(".")[-1]}
            if member["library"] and "." not in simple:
                keys.add(f'{member["library"]}.{simple}'.upper())
            for key in keys:
                database[key].append(layout)
    access, fields, screens = [], [], []
    for path, row in paths.items():
        if path not in snapshot.paths:
            continue
        lines = snapshot.lines(path)
        if row["kind"] == "SQLRPGLE":
            fields.extend(sql_projection(path, lines, database))
            fields.extend(sql_write_bindings(path, lines, database))
            fields.extend(sql_update_bindings(path, lines, database))
        if row["kind"] == "Display file":
            keys = [{"command": key + number, "indicator": body.split()[0] if body.split() else None, "line": line}
                    for line, text in enumerate(lines, 1) if text[6:7] != "*"
                    for key, number, body in SCREEN_KEY.findall(text)]
            for layout in layouts[path]:
                screens.append({"path": path, "line": layout["line"], "format": layout["name"], "layout": layout["id"],
                                "keys": keys, "subfile": any(re.search(r"\bSFL(?:CTL)?\(", text) for text in lines)})
        if row["kind"] not in {"RPGLE", "SQLRPGLE", "RPG"}:
            continue
        declared = {item[1].upper() for text in lines if (item := FILE_USE.match(text))}
        candidates = [item for item in paths.values() if item["member"].upper() in declared
                      and item["kind"] in DATABASE_KINDS | {"Display file", "Printer file"}]
        by_token = defaultdict(set)
        for candidate in candidates:
            by_token[candidate["member"].upper()].add(candidate["path"])
            for layout in layouts[candidate["path"]]:
                by_token[layout["name"].upper()].add(candidate["path"])
        for line, text in enumerate(lines, 1):
            if operation := rpg_access_target(text):
                op, target = operation
                found = by_token[target]
                target_path = next(iter(found)) if len(found) == 1 else None
                printing = op == "WRITE" and target_path and paths[target_path]["kind"] == "Printer file"
                access.append({"program": path, "target": target, "target_path": target_path,
                               "operation": "print" if printing else CRUD[op], "statement": op,
                               "line": line, "certainty": "declared syntax"})
            # Qualified field references avoid conflating unrelated unqualified names.
            statement = re.sub(r"'(?:[^']|'')*'|//.*", " ", text)
            for parent, field in re.findall(r"\b([A-Z_][\w]*)\.([A-Z_][\w]*)\b", statement, re.I):
                definitions = [(layout, column) for target in by_token[parent.upper()] for layout in layouts[target]
                               for column in layout["fields"] if column["name"].upper() == field.upper()]
                if len(definitions) == 1:
                    layout, column = definitions[0]
                    fields.append({"program": path, "line": line, "field": field.upper(), "layout": layout["id"],
                                   "origin": layout["path"], "declaration_line": column["line"],
                                   "flow": "qualified reference", "destination": None})
    for edge in doc["edges"]:
        if edge["category"].startswith("SQL") and edge["category"] in CRUD:
            access.append({"program": edge["path"], "target": edge["target"], "target_path": edge["resolved"] or None,
                           "operation": CRUD[edge["category"]], "statement": edge["category"], "line": edge["start"],
                           "certainty": edge.get("certainty", "source candidate")})
    return access, fields, screens


def inventory_status(files, eligible, analyzed, documented, edges, original):
    incoming, outgoing = Counter(), Counter()
    for edge in edges:
        outgoing[edge["path"]] += 1
        if edge["resolved"]:
            incoming[edge["resolved"]] += 1
    for path, row in files.items():
        status = ("documented" if path in documented else "analyzed" if path in analyzed else
                  "eligible without retained analysis" if path in eligible else
                  "unsupported or undecodable" if original and path in original.paths else "excluded from semantic scope")
        metadata = original.metadata.get(path.casefold(), {}) if original else {}
        row.update(analysis_status=status, canonical_member_id=stable_id("member", path),
                   incoming_dependencies=incoming[path], outgoing_dependencies=outgoing[path],
                   object_name=metadata.get("object_name") or None, object_type=metadata.get("object_type") or None,
                   business_owner=metadata.get("business_owner") or None)


def risk_register(doc, rejected, provenance):
    entries = {}
    revision = provenance.get("revision")

    def add(category, severity, component, reason, impact, action, owner, evidence=None):
        key = stable_id("risk", category, component, reason)
        entry = entries.setdefault(key, {"id": key, "category": category, "severity": severity, "component": component,
                        "reason": reason, "impact": impact, "action": action, "owner_role": owner, "status": "open",
                        "revision": revision, "evidence": [], "occurrences": 0})
        entry["occurrences"] += 1
        for ref in evidence or []:
            if ref not in entry["evidence"]:
                entry["evidence"].append(ref)

    for edge in doc["edges"]:
        if edge["resolution"] != "export candidate":
            add("dependency", "high", edge["path"], f'{edge["category"]}: {edge["target"]} ({edge["resolution"]})',
                "Call chain or impact may be incomplete.", "Obtain the target member or binding evidence.",
                "IBM i application owner", [{"path": edge["path"], "line": edge["start"]}])
    for item in rejected:
        add("validation", "high" if item["reason"] != "missing explicit review verdict" else "medium",
            item["claim_id"], item["reason"], "The finding is excluded from the maintenance manual.",
            "Review the cited implementation and regenerate the affected section.", "Technical reviewer", item["evidence"])
    for text in doc["gaps"]:
        add("source or review gap", "medium", None, text, "Documentation scope is incomplete.",
            "Identify the missing member, runtime evidence, or SME decision.", "Documentation SME")
    for category, component, reason, action in [
        ("scheduling", "batch", "Production scheduling, restart and reprocessing safety require operational evidence.",
         "Obtain the scheduler definition, job logs and approved recovery runbook."),
        ("runtime configuration", "security", "Effective authorities and configuration cannot be established from an export.",
         "Confirm with object authority, job descriptions and environment configuration records."),
    ]:
        add(category, "medium", component, reason, "Production behavior remains unverified.", action, "IBM i operations")
    return list(entries.values())


def consolidate_risks(rows, features):
    by_claim = {ident: feature["name"] for feature in features
                for ident in [*feature["rules"], *feature["units"]]}
    severity_order = {"critical": 0, "blocking": 0, "high": 1, "medium": 2, "low": 3}
    groups = {}
    for row in rows:
        reason = row["reason"].casefold()
        cause = next((title for title, pattern in (
            ("Redacted or inaccessible evidence", r"redact|sensitive|omitt"),
            ("Unknown object binding", r"ambigu|unresolved|binding"),
            ("Missing or imprecise citation", r"citat|span|line range|evidence ident"),
            ("Unsupported or incomplete interpretation", r"unsupported|contradict|qualified|verdict|cannot confirm"),
            ("Coverage or scope gap", r"missing|no source|incomplete|not found"),
        ) if re.search(pattern, reason)), row["category"])
        key = (row["category"], cause, row["impact"], row["action"])
        group = groups.setdefault(key, {"category": row["category"], "cause": cause, "impact": row["impact"],
            "action": row["action"], "severity": row["severity"], "details": [], "components": set(),
            "functions": set(), "owner_roles": set(), "evidence": [], "status": "open"})
        if severity_order.get(row["severity"], 4) < severity_order.get(group["severity"], 4):
            group["severity"] = row["severity"]
        group["details"].append(row["id"])
        group["owner_roles"].add(row["owner_role"])
        if row["component"]:
            group["components"].add(row["component"])
            if row["component"] in by_claim:
                group["functions"].add(by_claim[row["component"]])
        group["components"].update(ref["path"] for ref in row["evidence"])
        group["evidence"].extend(ref for ref in row["evidence"] if ref not in group["evidence"])
    return [{**group, **{key: sorted(group[key]) for key in ("components", "functions", "owner_roles")}}
            for group in sorted(groups.values(), key=lambda row: (
                severity_order.get(row["severity"], 4), -len(row["details"]), row["cause"]))]


def quality_gates(candidate_count, retained, verified, inventory, eligible, analyzed, grading):
    def gate(num, den, target, method):
        return {"status": ("PASS" if num / den >= target else "FAIL") if den else "NOT APPLICABLE",
                "numerator": num, "denominator": den, "target": target, "method": method}

    results = {
        "inventory_reconciliation": gate(len(inventory), grading.get("snapshot_files") or 0, 1,
                                          "Unique export paths compared with the recorded snapshot manifest."),
        "eligible_source_analysis": gate(len(analyzed & eligible), len(eligible), .95,
                                         "Eligible members cited by an A1 or A2 finding, or present as an analyzed dependency origin."),
        "citation_coverage": gate(verified, retained, 1, "Retained claims with a verified snapshot path, hash and source range."),
        "candidate_retention": {"status": "NOT APPLICABLE", "numerator": retained, "denominator": candidate_count,
                                "method": "Informational retention ratio. It has no accuracy threshold."},
    }
    for name, target, reference in (
        ("rule_semantic_accuracy", .95, "SME-reviewed rule sample"),
        ("program_semantic_accuracy", .95, "SME-reviewed program sample"),
        ("dependency_precision", .95, "Curated dependency reference"),
        ("dependency_recall", .90, "Curated dependency reference"),
        ("field_declaration_accuracy", .99, "Independent field declaration reference"),
        ("critical_rule_omissions", 0, "Agreed critical business scenarios"),
        ("critical_sme_findings_resolved", 1, "Revision-specific SME findings"),
        ("critical_program_coverage", 1, "Agreed critical program register"),
        ("business_navigation_correctness", 1, "Independent source-checked function-to-code scenarios"),
        ("maintenance_scenarios", 1, "Independent maintenance walkthrough"),
        ("sme_approval", 1, "Revision-specific IBM i maintenance acceptance"),
        ("release_blocking_findings", 0, "Independent triage of actual maintenance-release blockers"),
    ):
        results[name] = {"status": "NOT VALIDATED", "numerator": None, "denominator": None, "target": target,
                         "method": "Requires an independent reference set.", "reference_set": reference}
    return results
