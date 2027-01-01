"""Check analyst dependency sites against cited source and deterministic bindings."""
import re

from .discovery import rpg_access_target
from .catalog import blank_sql_literals, mask_sql_comments


def identity(value):
    return re.sub(r'\s+', '', value).strip('"\'').upper().replace('/', '.')


def declared_build_outputs(sources):
    """Index literal IBM i compile intentions; never claim an installed binding."""
    outputs = {}
    command = re.compile(r"\b(?:CRTSQLRPGI|CRTBNDRPG|CRTBNDCL)\b", re.I)
    operand = re.compile(r"\b(OBJ|PGM|SRCFILE|SRCMBR)\s*\(\s*([\w@$#./-]+)\s*\)", re.I)
    for path in sources.paths:
        if not path.upper().endswith((".CLLE", ".CLP")):
            continue
        for number, line in enumerate(sources.lines(path), 1):
            if not command.search(line) or line.lstrip().startswith(("/*", "//", "--", "*")):
                continue
            fields = {key.upper(): value for key, value in operand.findall(line)}
            target = fields.get("OBJ") or fields.get("PGM")
            if not target or not fields.get("SRCFILE") or not fields.get("SRCMBR"):
                continue
            outputs.setdefault(identity(target), []).append({
                "output": target, "source_file": fields["SRCFILE"],
                "source_member": fields["SRCMBR"], "build_member": path,
                "build_line": number, "status": "declared_intent_only"})
    return outputs


def statement_targets(category, statement):
    """Recognize only the dependency statement forms already used by discovery."""
    patterns = {
        "program call": r"\b(?:CALL\s+PGM\s*\(|CALLP\s+|CALL\s+)([\w@$#./&-]+)",
        "copybook": r"(?:/\s*(?:COPY|INCLUDE)|\bCOPY)\s+([\w@$#./-]+)",
        "file declaration": r"\bDCL-F\s+([\w@$#./-]+)",
        "logical file base": r"\b(?:PFILE|JFILE)\s*\(\s*([\w@$#./-]+)",
        "SQL read": r"\b(?:FROM|JOIN)\s+([\w@$#./\"]+)",
        "SQL insert": r"\b(?:INSERT|MERGE)\s+INTO\s+([\w@$#./\"]+)",
        "SQL update": r"\bUPDATE\s+([\w@$#./\"]+)",
        "SQL delete": r"\bDELETE\s+FROM\s+([\w@$#./\"]+)",
        "SQL constraint": r"\bREFERENCES\s+([\w@$#./\"]+)",
    }
    if statement.lstrip().startswith(("/*", "//", "--")):
        return []
    if category.startswith("SQL "):
        statement = blank_sql_literals(mask_sql_comments(statement))
    else:
        statement = re.sub(r"'(?:[^']|'')*'|\"(?:[^\"]|\"\")*\"", " ", statement)
    if category == "record I/O":
        access = rpg_access_target(statement)
        return [access[1]] if access else []
    pattern = patterns.get(category)
    return [match[1] for match in re.finditer(pattern, statement, re.I)] if pattern else []


def binding_matches(sources, target, path):
    if path not in sources.paths:
        return False
    member = sources.paths[path]
    named = identity(target)
    aliases = {identity(path), identity(member["member"]),
               identity(path.rsplit('/', 1)[-1].rsplit('.', 1)[0])}
    if member.get("library"):
        aliases.add(identity(member["library"] + "." + member["member"]))
    if named not in aliases:
        return False
    return sum(named in {identity(p), identity(m["member"]),
                         identity(p.rsplit('/', 1)[-1].rsplit('.', 1)[0]),
                         identity((m.get("library") or "") + "." + m["member"])}
               for p, m in sources.paths.items()) == 1


def statement_sites(sources, span, candidate, static):
    """Return statement sites wholly inside this citation, or an in-span unsupported site."""
    target = identity(candidate["target"])
    declared = candidate.get("start")
    lines = range(max(1, span["start"]), min(span["end"], len(sources.lines(span["path"]))) + 1)
    if declared is not None:
        if declared not in lines:
            return []
        lines = [declared]
    checked = []
    for line in lines:
        rows = [row for row in static if row["start"] == line and identity(row["target"]) == target]
        if rows:
            contained = [row for row in rows if line <= row.get("end", line) <= span["end"]]
            if not contained:
                checked.append((line, line, "unsupported"))
                continue
            if candidate.get("target_path") and any(
                    row.get("resolved") != candidate["target_path"] and not
                    (not row.get("resolved") and binding_matches(
                        sources, candidate["target"], candidate["target_path"])) for row in contained):
                checked.append((line, max(row.get("end", line) for row in contained), "unsupported"))
            else:
                checked.append((line, max(row.get("end", line) for row in contained), "cited deterministic statement"))
            continue
        statement = sources.lines(span["path"])[line - 1]
        # A literal target assignment is source-backed, but does not prove a call.
        executable = target in {identity(value) for value in statement_targets(candidate["category"], statement)}
        assignment = (re.fullmatch(r"\s*[\w@$#]+\s*=\s*(['\"])([\w@$#./-]+)\1\s*;\s*", statement)
                      if candidate["category"] == "program call" else None)
        if not executable and not (assignment and identity(assignment[2]) == target):
            continue
        if candidate.get("target_path") and not binding_matches(sources, candidate["target"], candidate["target_path"]):
            basis = "unsupported"
        elif executable:
            basis = "cited source statement and target identity"
        elif candidate.get("target_path"):
            basis = "cited target assignment and export identity"
        else:
            basis = "cited unresolved target assignment"
        checked.append((line, line, basis))
    if checked:
        return checked
    return [(declared, declared, "unsupported")] if declared is not None else []
