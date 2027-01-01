import csv
import io
import json
import re
import stat
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from fnmatch import fnmatchcase
from pathlib import PurePosixPath
from zipfile import BadZipFile, ZipFile

from .config import MAX_ARCHIVE, MAX_EXPANDED, ROOT
from .store import digest, data_size
from pathlib import Path
from .config import MAX_FILES, MAX_MEMBER
from collections.abc import Mapping

KINDS = {
    "rpg": "RPG", "rpg400": "RPG", "rpgle": "RPGLE", "sqlrpgle": "SQLRPGLE",
    "cl": "CL", "clle": "CL", "clp": "CL", "cbl": "COBOL", "cblle": "COBOL", "cob": "COBOL",
    "cpy": "Copybook", "rpgleinc": "Copybook", "rpginc": "Copybook",
    "pf": "Physical file", "lf": "Logical file", "dds": "DDS", "dspf": "Display file",
    "prtf": "Printer file", "sql": "Db2 SQL", "bnd": "Binder", "bndsrc": "Binder",
    "csv": "Data fixture", "md": "Operational notes", "sh": "Operational script",
    "txt": "Text", "dat": "Interface sample",
}
PROGRAMS = {"RPG", "RPGLE", "SQLRPGLE", "CL", "COBOL"}
DDS = {"Physical file", "Logical file", "Display file", "Printer file", "DDS"}
EXPORT_METADATA = {"source_members.csv", "manifest.csv", "source_manifest.csv"}
SOURCE_BOUNDARY_FILE = ".as400-source-boundary.json"
NAME = r"[\w@$#-]+"
QUAL = NAME + r"(?:[/.]" + NAME + r")?"
PATTERNS = [
    ("dynamic call", r"\bCALL\s+PGM\(\s*(&[\w@$#]+)"),
    ("batch submission", rf"\bSBMJOB\s+CMD\(\s*CALL\s+PGM\(({QUAL})"),
    ("interface stream", r"""\b(?:FROMSTMF|TOSTMF)\(\s*['"]([^'"]+)"""),
    ("SQL call", rf"\bCALL\s+({QUAL})\s*\("),
    ("program call", rf"\b(?:CALL(?:P)?\s+(?:PGM\(\s*)?['\"]?|EXTPGM\s*\(\s*['\"]?)({QUAL})"),
    ("copybook", rf"(?:/\s*(?:COPY|INCLUDE)\s+|\bCOPY\s+)[\"']?({QUAL}(?:,{NAME})?)"),
    ("file declaration", rf"\bDCL-F\s+({NAME})"),
    ("SQL read", rf"\b(?:FROM|JOIN)\s+({QUAL})"),
    ("SQL insert", rf"\bINSERT\s+INTO\s+({QUAL})"),
    ("SQL update", rf"\bUPDATE\s+({QUAL})\s+SET"),
    ("SQL delete", rf"\bDELETE\s+FROM\s+({QUAL})"),
    ("SQL definition", rf"\bCREATE\s+(?:OR\s+REPLACE\s+)?(?:TABLE|VIEW|INDEX)\s+({QUAL})"),
    ("SQL constraint", rf"\bREFERENCES\s+({QUAL})"),
    ("build member", rf"\b(?:SRCMBR|MODULE)\(\s*({QUAL})"),
]
PATTERNS = [(kind, re.compile(regex, re.I)) for kind, regex in PATTERNS]
CL_AUXILIARY = {kind: regex for kind, regex in PATTERNS if kind in {"interface stream", "build member"}}
V21 = json.loads((ROOT / "blueprints/ibmi/patterns.json").read_text(encoding="utf-8"))["patterns"]
SIGNALS = {
    "logic": r"(?:^|;)\s*(?:IF|ELSEIF|WHEN|SELECT\s*;|EVALUATE|ON-ERROR|MONITOR|RETURN|EXEC\s+SQL\s+(?:COMMIT|ROLLBACK))\b",
    "batch": r"\b(?:SBMJOB|ADDJOBSCDE|OVRDBF|DLYJOB|CPYFRMIMPF|CPYTOIMPF|RUNSQLSTM)\b",
    "interface": r"\b(?:LINKAGE SECTION|PROCEDURE DIVISION USING|DCL-PI|DCL-PR|PIC\s|EXPORT\s+SYMBOL)\b",
    "configuration": r"\b(?:CHGCURLIB|ADDLIBLE|USRPRF|AUT\b|GRTOBJAUT|OPTION\(|ACTGRP\(|AUTHORITY|COMMIT\()",
    "screen": r"\b(?:EXFMT|READC|CF\d\d|CA\d\d|DSPSIZ)\b",
}
SIGNALS = {k: re.compile(v, re.I) for k, v in SIGNALS.items()}
CODECS = {"37": "cp037", "037": "cp037", "500": "cp500", "1140": "cp1140",
          "1208": "utf-8", "819": "latin-1", "1252": "cp1252"}


class Members(Mapping):
    """Read one validated member on demand from an immutable snapshot."""
    def __init__(self, data, paths):
        self.archive = ZipFile(data if isinstance(data, Path) else io.BytesIO(data))
        self.paths = paths

    def __iter__(self):
        return iter(self.paths)

    def __len__(self):
        return len(self.paths)

    def __getitem__(self, name):
        if name not in self.paths:
            raise KeyError(name)
        return self.archive.read(name)

    def close(self):
        self.archive.close()


def unpack(data, *, validate_only=False, lazy=False):
    if data_size(data) > MAX_ARCHIVE:
        raise ValueError("ZIP exceeds the upload limit.")
    try:
        with ZipFile(data if isinstance(data, Path) else io.BytesIO(data)) as archive:
            infos = archive.infolist()
            if sum(not i.is_dir() for i in infos) > MAX_FILES or len(infos) > MAX_FILES * 2 or sum(i.file_size for i in infos) > MAX_EXPANDED:
                raise ValueError("ZIP exceeds member or expanded-size limits.")
            result = {}
            seen = set()
            for info in infos:
                path = info.orig_filename
                parts = path.rstrip("/").split("/")
                if (not path or len(path) > 400 or "\\" in path or ":" in path
                        or any(p in {"", ".", ".."} or p.endswith((".", " ")) for p in parts)
                        or any(ord(c) < 32 for c in path) or info.flag_bits & 1
                        or stat.S_ISLNK(info.external_attr >> 16)):
                    raise ValueError("ZIP contains an unsafe path, link or encrypted member.")
                if info.is_dir():
                    continue
                if info.file_size > MAX_MEMBER:
                    raise ValueError(f"Member {path} exceeds SOURCE_MAX_MEMBER_BYTES ({MAX_MEMBER}).")
                if path.casefold() in seen:
                    raise ValueError("ZIP contains duplicate member paths.")
                seen.add(path.casefold())
                if validate_only:
                    with archive.open(info) as stream:
                        while stream.read(262144):
                            pass
                result[path] = None if validate_only or lazy else archive.read(info)
            if not result:
                raise ValueError("ZIP has no files.")
            return Members(data, result) if lazy else result
    except (BadZipFile, NotImplementedError, OSError) as exc:
        raise ValueError("Invalid or unsupported ZIP file.") from exc


def export_metadata(files):
    """Read member declarations and retain provenance for ambiguous rows."""
    result = {}
    declarations = defaultdict(list)
    conflicts = set()
    complete_inventories = {}
    invalid_rows = []
    for path in files:
        if PurePosixPath(path).name.lower() not in EXPORT_METADATA:
            continue
        data = files[path]
        root = path.rpartition("/")[0]
        if root.rsplit("/", 1)[-1].casefold() == "operations":
            root = root.rpartition("/")[0]
        reader = csv.DictReader(io.StringIO(data.decode("utf-8-sig", errors="replace")))
        rows = []
        for row in reader:
            clean = {str(k).strip().lower(): (v or "").strip() for k, v in row.items() if k and isinstance(v, str)}
            rel = clean.get("path")
            location = {"file": path, "line": reader.line_num, "path": rel}
            if not rel or any(part in {"", ".", ".."} for part in rel.split("/")) or "\\" in rel or ":" in rel:
                if "path" in clean or clean.get("inventory_scope") == "complete":
                    invalid_rows.append(location)
                rows.append(("", clean.get("inventory_scope")))
                continue
            full_path = f"{root}/{rel}" if root else rel
            key = full_path.casefold()
            rows.append((key, clean.get("inventory_scope")))
            declarations[key].append({**location, "path": full_path})
            if key in result:
                previous = result[key]
                fields = (previous.keys() | clean.keys()) - {"path", "inventory_scope"}
                if declarations[key][0]["path"] != full_path or any(previous.get(field, "") != clean.get(field, "")
                                                                    for field in fields):
                    conflicts.add(key)
            else:
                result[key] = clean
        if not root and rows and all(key and scope == "complete" for key, scope in rows):
            complete_inventories[path] = {key for key, _ in rows}
    duplicates = [{"path": key, "rows": rows, "conflicting": key in conflicts}
                  for key, rows in sorted(declarations.items()) if len(rows) > 1]
    for key in conflicts:
        del result[key]
    return result, declarations, duplicates, complete_inventories, invalid_rows


def manifest(files):
    return export_metadata(files)[0]


def valid_root_exclusions(patterns):
    return isinstance(patterns, list) and all(
        isinstance(pattern, str) and pattern and "/" not in pattern and "\\" not in pattern
        and all(ord(char) >= 32 for char in pattern) for pattern in patterns
    )


def source_boundary(files):
    if SOURCE_BOUNDARY_FILE not in files:
        return [], None
    try:
        boundary = json.loads(files[SOURCE_BOUNDARY_FILE])
    except ValueError:
        boundary = None
    if (isinstance(boundary, dict) and boundary.get("schema") == "ssh-source-boundary/v1"
            and valid_root_exclusions(boundary.get("excluded_roots"))):
        return boundary["excluded_roots"], None
    return [], "Invalid SSH source boundary declaration."


def excluded_by_root(path, patterns):
    root = path.split("/", 1)[0]
    return any(fnmatchcase(root, pattern) for pattern in patterns)


def decode(path, data, metadata):
    encoding_hint = re.search(r"_(?:cp|ccsid)(\d{1,5})\.[^.]+$", path, re.I)
    ccsid = metadata.get("ccsid") or (str(int(encoding_hint[1])) if encoding_hint else "")
    if ccsid and ccsid not in CODECS:
        return "", f"Unsupported CCSID {ccsid}", ccsid
    if not ccsid and (b"\x00" in data[:2048] or path.lower().endswith(".dat")):
        return "", "Binary or unspecified encoding", ccsid
    choices = [CODECS[ccsid]] if ccsid else ["utf-8-sig", "cp1252"]
    width_hint = re.search(r"_(\d{1,5})_(?:cp|ccsid)\d{1,5}\.dat$", path, re.I)
    width_text = metadata.get("record_length") or (width_hint[1] if width_hint else "")
    width = int(width_text) if width_text.isdecimal() and len(width_text) <= 5 else 0
    if width and len(data) % width:
        return "", "Invalid fixed record length", ccsid
    for codec in choices:
        try:
            content = ("\n".join(data[i:i + width].decode(codec) for i in range(0, len(data), width))
                       if width else data.decode(codec))
            return content, codec, ccsid
        except UnicodeError:
            pass
    return "", "Decode failed", ccsid


def classify(path, metadata):
    name = PurePosixPath(path).name.lower()
    suffix = PurePosixPath(path).suffix.lower().lstrip(".")
    if name in EXPORT_METADATA or path == SOURCE_BOUNDARY_FILE:
        return "Export manifest"
    if "/fixtures/" in f"/{path.lower()}":
        return "Data fixture"
    if "/interfaces/" in f"/{path.lower()}":
        return "Interface sample"
    if suffix == "csv" and "manifest" in path.lower():
        return "Export manifest"
    return KINDS.get(suffix, KINDS.get(metadata.get("source_type", "").lower(), "Other"))


CL_TOKEN = re.compile(r"/\*|\*/|'(?:[^']|'')*'|[^'/*]+|.", re.S)
CL_HEAD = re.compile(r"^(?:[\w@$#]+:\s*)?(?:[\w@$#]+/)?([\w@$#]+)\b(.*)", re.I)
CL_BUILD = re.compile(r"CRT(?:SQL(?:RPGI?|CBL[LI]?)|BNDRPG|RPGMOD|PGM|SRVPGM|BNDCBL|CBLMOD|BNDCL|CLMOD|CLPGM|PF|LF|DSPF|PRTF)$")
CL_OPERAND = rf"[&*]?{NAME}(?:/[&*]?{NAME})?"
CL_PARAMETER = re.compile(rf"\b(PGM|FILE|TOFILE)\(\s*(['\"]?)({CL_OPERAND})\2\s*\)", re.I)
CL_SUBMITTED_CALL = re.compile(r"^CMD\(\s*CALL\s+", re.I)
RPG_ACCESS = re.compile(r"^\s*(CHAIN|SETLL|SETGT|READE|READPE|READ|READP|READC|EXFMT|WRITE|UPDATE|DELETE)(?:\([A-Z]+\))?\s+([^;]+);", re.I)
DDS_BASE = re.compile(r"\b(?:PFILE|JFILE)\(\s*([^)]+)\)", re.I)


def rpg_access_target(statement):
    """Return the source operand naming a file or record format, never a key."""
    match = RPG_ACCESS.match(statement)
    if not match:
        return None
    operation = match[1].upper()
    operands = re.findall(r"(?:[^\s()]+|\([^)]*\))+", match[2])
    offset = 1 if operation in {"CHAIN", "SETLL", "SETGT", "READE", "READPE"} else 0
    if len(operands) > offset and re.fullmatch(r"[\w@$#]+", operands[offset]):
        return operation, operands[offset].upper()
    return None


def cl_commands(lines):
    """Yield complete CL statements with their original continuation coordinates."""
    in_comment = False
    pending = []
    for number, line in enumerate(lines, 1):
        parts = []
        for match in CL_TOKEN.finditer(line):
            token = match[0]
            if token == "*/" and in_comment:
                in_comment = False
            elif token == "/*" and not in_comment:
                in_comment = True
                parts.append(" ")
            elif not in_comment:
                parts.append(token)
        code = "".join(parts).strip()
        if not code:
            continue
        continued = code.endswith(("+", "-"))
        pending.append((number, code[:-1].rstrip() if continued else code))
        if not continued:
            yield pending[0][0], number, " ".join(piece for _, piece in pending)
            pending.clear()


def cl_dependencies(lines):
    """Extract executable CL calls and file overrides from complete statements."""
    for first, last, statement in cl_commands(lines):
        head = CL_HEAD.match(statement)
        if not head:
            continue
        command, tail = head[1].upper(), head[2].lstrip()
        if command == "SBMJOB":
            nested = CL_SUBMITTED_CALL.match(tail)
            if not nested:
                continue
            category, parameters = "batch submission", tail[nested.end():]
            if not re.match(r"^PGM\(", parameters, re.I):
                continue
        elif command == "CALL":
            category, parameters = "program call", tail
            if not re.match(r"^PGM\(", parameters, re.I):
                continue
        elif command == "OVRDBF":
            parameters = {}
            depth, position = 0, 0
            while position < len(tail):
                char = tail[position]
                if char in "'\"":
                    quote = char
                    position += 1
                    while position < len(tail):
                        if tail[position] == quote:
                            position += 1
                            if position >= len(tail) or tail[position] != quote:
                                break
                        position += 1
                    continue
                match = CL_PARAMETER.match(tail, position) if depth == 0 else None
                if match:
                    parameters[match[1].upper()] = match[3]
                    position = match.end()
                    continue
                depth += (char == "(") - (char == ")")
                position += 1
            if "FILE" in parameters and "TOFILE" in parameters:
                yield first, last, "file override", parameters["TOFILE"], statement, parameters["FILE"]
            continue
        elif command in {"CPYFRMIMPF", "CPYTOIMPF"}:
            for match in CL_AUXILIARY["interface stream"].finditer(tail):
                yield first, last, "interface stream", match[1], statement, ""
            continue
        elif CL_BUILD.fullmatch(command):
            for match in CL_AUXILIARY["build member"].finditer(tail):
                yield first, last, "build member", match[1], statement, ""
            continue
        else:
            continue
        match = CL_PARAMETER.match(parameters)
        if match and match[1].upper() == "PGM":
            target = match[3]
            dynamic = re.search(r"(?:^|/)[&*]", target)
            yield first, last, "dynamic call" if category == "program call" and dynamic else category, target, statement, ""


def cl_operational_constructs(lines):
    """Resolve command semantics before considering similarly named parameters."""
    for first, last, statement in cl_commands(lines):
        if not (head := CL_HEAD.match(statement)):
            continue
        command, tail = head[1].upper(), head[2].lstrip()
        if command in {"COMMIT", "ROLLBACK"} and not tail.startswith("("):
            yield first, last, command, "transactions"
        elif command in {"STRCMTCTL", "ENDCMTCTL"}:
            yield first, last, command, "commitment control"
        elif command in {"STRJRNPF", "ENDJRNPF", "STRJRN", "ENDJRN", "CRTJRN", "CRTJRNRCV"}:
            yield first, last, command, "journaling"
        elif CL_BUILD.fullmatch(command):
            yield first, last, command, "build and deployment"


def scan(path, data, meta):
    posix = PurePosixPath(path)
    kind = classify(path, meta)
    body, encoding, ccsid = decode(path, data, meta)
    if kind == "Other" and any(ord(char) < 32 and char not in "\t\n\r\f" for char in body):
        body, encoding = "", "Binary or unspecified encoding"
    lines = body.splitlines()
    entry = {"path": path, "member": meta.get("member") or posix.stem.upper(), "kind": kind,
             "source_type": meta.get("source_type") or posix.suffix.lstrip(".").upper(),
             "source_file": meta.get("source_file") or (posix.parent.name if kind in PROGRAMS | DDS | {"Copybook"} else ""),
             "source_area": posix.parts[-3] if len(posix.parts) >= 3 else "",
             "library": meta.get("library", ""), "ccsid": ccsid, "encoding": encoding,
             "line_count": len(lines), "bytes": len(data), "sha256": digest(data)}
    facts = []
    def add(category, number, statement, target="", basis="source statement", end=None):
        facts.append({"category": category, "path": path, "start": number, "end": end or number,
                      "statement": statement[:440], "target": target if category == "interface stream" else target.upper(), "basis": basis})
    if lines:
        add("inventory", 1, f'{kind} member {entry["member"]} · {len(lines)} lines')
    if kind in {"Interface sample", "Operational notes", "Operational script"}:
        if kind == "Interface sample" and lines:
            lengths = sorted({len(line) for line in lines})
            add("interface", 1, f"{len(lines)} records; decoded record lengths {lengths}; encoding {encoding}")
        for n, line in enumerate(lines, 1):
            if kind != "Interface sample" and re.search(
                    r"^#|\blibrar(?:y|ies)\b|CHGCURLIB|ADDLIBLE|SBMJOB|CCSID|scheduler|journal", line, re.I):
                add("operations", n, line.strip())
    if kind in PROGRAMS | DDS | {"Copybook", "Db2 SQL", "Binder"}:
        if lines:
            add("program" if kind in PROGRAMS else "structure", 1,
                f'{entry["member"]} is a {kind} source member.')
        prototypes = {}
        header_sql = kind == "Db2 SQL"
        data_loads = Counter()
        if kind == "CL":
            for first, last, category, target, statement, file in cl_dependencies(lines):
                add(category, first, statement, target, end=last)
                if file:
                    facts[-1]["file"] = file.upper()
        for n, line in enumerate(lines, 1):
            code = line.strip()
            if not code or code.startswith(("//", "--", "/*", "*>")) or (
                kind in DDS and len(line) > 6 and line[6:7] == "*"
            ) or (kind == "COBOL" and line[6:7] in {"*", "/"}):
                continue
            if kind in DDS:
                if kind == "Logical file":
                    for base in DDS_BASE.finditer(code):
                        for target in re.findall(QUAL, base[1]):
                            add("logical file base", n, code, target)
                match = re.match(r"^\s*A\s+(?:(R|K|S|O)\s+)?([A-Z@$#][A-Z0-9_@$#]*)\b", line, re.I)
                if match:
                    role = {"R": "record", "K": "key", "S": "select", "O": "omit"}.get(match[1], "field")
                    if role != "field" or re.match(r"^\s*A\s{8,}", line, re.I):
                        add("database" if kind in {"Physical file", "Logical file", "DDS"} else "screen",
                            n, f"{role.title()} {match[2]} · {code}")
            if kind in {"RPG", "RPGLE", "SQLRPGLE"}:
                if not header_sql:
                    for statement in re.finditer(r"(?:^|;)\s*[^;]*;", code):
                        fragment = statement[0].lstrip("; ")
                        if access := rpg_access_target(fragment):
                            operation, target = access
                            category = {"WRITE": "record write", "UPDATE": "record update",
                                        "DELETE": "record delete"}.get(operation, "record I/O")
                            add(category, n, fragment, target)
                declaration = re.search(rf"\bDCL-PR\s+({NAME})\s+EXTPGM\(\s*['\"]({QUAL})", code, re.I)
                if declaration:
                    prototypes[declaration[1].upper()] = declaration[2]
                else:
                    for proc, target in prototypes.items():
                        if re.search(rf"(?<![\w-]){re.escape(proc)}\s*\(", code, re.I):
                            add("program invocation", n, code, target)
            if re.search(r"\bEXEC\s+SQL\b", code, re.I):
                header_sql = True
            for category, regex in PATTERNS:
                if kind == "CL":
                    continue
                if category.startswith("SQL") and not header_sql:
                    continue
                if category == "program call" and kind == "Db2 SQL":
                    continue
                for m in regex.finditer(code):
                    if category == "program call" and m[1].upper() == "PGM" and code[m.end():].startswith("("):
                        continue
                    if category == "SQL read" and re.search(r"\bDELETE\s+$", code[:m.start()], re.I):
                        continue
                    if category == "SQL read" and re.search(r"\bCREATE\s+(?:OR\s+REPLACE\s+)?VIEW\b", code[:m.start()], re.I):
                        continue
                    if category == "SQL insert" and kind == "Db2 SQL" and re.search(r"\bVALUES\b", code, re.I):
                        name = m[1].upper()
                        data_loads[name] += 1
                        if data_loads[name] > 1:
                            continue
                        add(category, n, f"Literal seed data inserted into {name}.", name)
                    else:
                        add(category, n, code, m[1])
            if kind != "Db2 SQL" and ";" in code:
                header_sql = False
            for category, regex in SIGNALS.items():
                if regex.search(code):
                    add(category, n, code)
            if kind in {"RPG", "RPGLE", "SQLRPGLE"}:
                for branch in re.finditer(r"(?i)\b(if|elseif|when)\s+([^;]+);\s*([^;]+);", code):
                    action = branch[3].strip()
                    if not re.match(r"(?i)(endif|else|endmon|when|other)\b", action):
                        add("branch rule", n, f"When {branch[2].strip()}, the branch executes {action}.")
                if re.match(r"(?i)^(if|elseif|when)\s+[^;]+;$", code) and n < len(lines):
                    following = lines[n].strip().split(";", 1)[0]
                    if following and not re.match(r"(?i)(if|endif|else|when|other|endmon|//)\b", following):
                        add("branch rule", n, f"When {code.split(None, 1)[1][:-1]}, the next statement is {following}.", end=n + 1)
            if kind == "COBOL" and re.match(r"(?i)^WHEN\b", code) and n < len(lines):
                following = lines[n].strip()
                if re.match(r"(?i)^(MOVE|CALL|SET|DISPLAY|COMPUTE|PERFORM|ADD|SUBTRACT)\b", following):
                    add("branch rule", n, f"{code.capitalize()} leads to {following}.", end=n + 1)
            if kind == "Copybook" and re.search(r"\bPIC\b|\bDCL-PR\b|\bDCL-DS\b", code, re.I):
                add("record layout", n, code)
            if kind != "Db2 SQL" and not any(f["start"] == n for f in facts[-16:]):
                for rule in V21:
                    if re.search(rule["regex"], code):
                        add("v2.1 candidate", n, code, basis=rule["category"] + " candidate")
                        break
    return entry, facts


def analysis_groups(inventory, edges):
    linked = defaultdict(set)
    for edge in edges:
        if edge["resolved"] and edge["resolved"] != edge["path"] and edge["category"] != "build member":
            linked[edge["path"]].add(edge["resolved"])
            if edge["category"] in {"program call", "program invocation"}:
                linked[edge["resolved"]].add(edge["path"])
    eligible = PROGRAMS | DDS | {"Copybook", "Db2 SQL", "Binder", "Operational notes",
                                 "Operational script", "Interface sample"}
    return [{"primary": row["path"], "kind": row["kind"],
             "related": sorted(linked[row["path"]])} for row in inventory if row["kind"] in eligible]


PROTOTYPE = re.compile(rf"\bDCL-PR\s+({NAME})\s+EXTPGM\(\s*['\"]({QUAL})", re.I)


def included_program_calls(inventory, facts, files, metadata):
    """Find executable free-form RPG calls through unambiguous local or included prototypes."""
    members = defaultdict(list)
    for item in inventory:
        if item["kind"] == "Copybook":
            members[item["member"].upper()].append(item)
    includes = defaultdict(set)
    for fact in facts:
        if fact["category"] != "copybook":
            continue
        *qualifiers, member = re.split(r"[./,]", fact["target"])
        matches = members[member]
        if qualifiers:
            matches = [row for row in matches if qualifiers[-1] in {
                row["source_file"].upper(), row["library"].upper()}]
        if len(matches) == 1:
            includes[fact["path"]].add(matches[0]["path"])
    known_sites = {(f["path"], f["start"], f["target"]) for f in facts if f["category"] == "program invocation"}
    statements = {}

    def source(path):
        if path not in statements:
            code, _, _ = decode(path, files[path], metadata.get(path.casefold(), {}))
            statements[path] = [(n, row.split("//", 1)[0]) for n, row in enumerate(code.splitlines(), 1)
                                if not row.lstrip().startswith(("//", "/*", "*"))]
        return statements[path]

    for item in inventory:
        path = item["path"]
        if not includes[path] or item["kind"] not in {"RPG", "RPGLE", "SQLRPGLE"}:
            continue
        seen = {path}
        remaining = [path]
        prototypes = defaultdict(set)
        while remaining:
            current = remaining.pop()
            for line, code in source(current):
                if match := PROTOTYPE.search(code):
                    prototypes[match[1].upper()].add((match[2].upper(), current, line))
            for included in includes[current] - seen:
                seen.add(included)
                remaining.append(included)
        if not prototypes:
            continue
        call = re.compile(rf"\b({'|'.join(re.escape(name) for name in sorted(prototypes))})\s*\(", re.I)
        for line, code in source(path):
            if re.search(r"\b(?:DCL-PR|DCL-PI|END-PR|END-PI)\b", code, re.I):
                continue
            sanitized = re.sub(r"'(?:[^']|'')*'", " ", code)
            for match in call.finditer(sanitized):
                matches = prototypes[match[1].upper()]
                if len(matches) != 1:
                    continue
                target, declaration, declaration_line = next(iter(matches))
                if (path, line, target) in known_sites:
                    continue
                known_sites.add((path, line, target))
                yield {"category": "program invocation", "path": path, "start": line, "end": line,
                       "statement": f"Call through {match[1]} prototype", "target": target,
                       "basis": "resolved prototype", "declaration": {"path": declaration, "line": declaration_line}}


def discover(data):
    files = unpack(data, lazy=True)
    metadata, declarations, _, _, _ = export_metadata(files)
    with ThreadPoolExecutor(max_workers=6) as executor:
        rows = list(executor.map(lambda p: scan(p, files[p], metadata.get(p.casefold(), {})), sorted(files)))
    inventory = [row[0] for row in rows]
    facts = [fact for _, group in rows for fact in group]
    facts.extend(included_program_calls(inventory, facts, files, metadata))
    from .catalog import blank_sql_literals, declared_layouts, mask_sql_comments
    for item in inventory:
        if item["kind"] != "Db2 SQL":
            continue
        path = item["path"]
        body, _, _ = decode(path, files[path], metadata.get(path.casefold(), {}))
        for layout in declared_layouts(path, body.splitlines(), item["kind"], item["member"]):
            if layout.get("object_kind") not in {"SQL view", "SQL index"}:
                continue
            category = "SQL view base" if layout["object_kind"] == "SQL view" else "SQL index base"
            for reference in layout["references"]:
                facts.append({"category": category, "path": path, "start": reference["line"],
                              "end": reference["line"], "statement": f'{layout["name"]} uses {reference["target"]}',
                              "target": reference["target"].upper(), "basis": "declared SQL access path"})
    by_name = defaultdict(list)
    known_hashes = {}
    for item in inventory:
        by_name[item["member"].upper()].append(item)
        sha = item["sha256"]
        item["duplicate_of"] = known_hashes.get(sha)
        known_hashes.setdefault(sha, item["path"])
    edges = []
    formats = defaultdict(set)
    routines = defaultdict(set)
    sql_objects = defaultdict(set)
    declared_names = defaultdict(set)
    for fact in facts:
        if fact["category"] == "file declaration":
            declared_names[fact["path"]].add(fact["target"])
    for item in inventory:
        path = item["path"]
        if item["kind"] in DDS:
            body, _, _ = decode(path, files[path], metadata.get(path.casefold(), {}))
            for layout in declared_layouts(path, body.splitlines(), item["kind"], item["member"]):
                formats[layout["name"].upper()].add(path)
        if item["kind"] == "Db2 SQL":
            body, _, _ = decode(path, files[path], metadata.get(path.casefold(), {}))
            for layout in declared_layouts(path, body.splitlines(), item["kind"], item["member"]):
                identity = re.sub(r"\s+", "", layout["name"].upper().replace("/", "."))
                sql_objects[identity].add(path)
                sql_objects[identity.rsplit(".", 1)[-1]].add(path)
            source = blank_sql_literals(mask_sql_comments(body))
            for match in re.finditer(rf"\bCREATE\s+(?:OR\s+REPLACE\s+)?PROCEDURE\s+({QUAL})\s*\(", source, re.I):
                routines[match[1].upper().replace("/", ".")].add(path)
    for index, fact in enumerate(facts, 1):
        fact["id"] = f"E{index:05}"
        if not fact["target"] or fact["category"] == "SQL definition":
            continue
        name = re.split(r"[./,]", fact["target"])[-1]
        candidates = by_name[name]
        category = fact["category"]
        if category in {"record I/O", "record write", "record update", "record delete"}:
            file_names = declared_names[fact["path"]]
            direct = {row["path"] for row in by_name[name] if row["member"].upper() in file_names}
            format_paths = formats[name] & {row["path"] for declaration in file_names
                                           for row in by_name[declaration]}
            candidates = [row for row in inventory if row["path"] in direct | format_paths]
        if category == "SQL call":
            routine_paths = routines[fact["target"].replace("/", ".")]
            if "." not in fact["target"]:
                routine_paths = {path for key, paths in routines.items() if key.rsplit(".", 1)[-1] == name
                                 for path in paths}
            candidates = [row for row in inventory if row["path"] in routine_paths]
        if category in {"SQL view base", "SQL index base"}:
            sql_key = re.sub(r"\s+", "", fact["target"].replace("/", "."))
            sql_paths = sql_objects[sql_key]
            named_paths = {row["path"] for row in candidates}
            candidates = [row for row in inventory if row["path"] in (
                sql_paths if "." in sql_key and sql_paths else sql_paths | named_paths)]
        if (category in {"dynamic call", "interface stream"}
                or re.search(r"(?:^|/)[&*]", fact["target"])
                or re.search(r"(?:^|/)[&*]", fact.get("file", ""))):
            candidates = []
        if category in {"program call", "program invocation", "batch submission"}:
            candidates = [c for c in candidates if c["kind"] in PROGRAMS]
        if category == "file override":
            candidates = [c for c in candidates if c["kind"] in DDS | {"Db2 SQL"}]
        if category == "copybook":
            candidates = [c for c in candidates if c["kind"] == "Copybook"]
        if category.startswith("SQL") and category != "SQL call" or category == "logical file base":
            candidates = [c for c in candidates if c["kind"] in DDS | {"Db2 SQL"}]
        if category in {"file declaration", "record I/O", "record write", "record update", "record delete"}:
            candidates = [c for c in candidates if c["kind"] in DDS | {"Db2 SQL"}]
        if category in {"record update", "record delete"}:
            candidates = [c for c in candidates if c["kind"] not in {"Printer file", "Display file"}]
        qualifier = re.split(r"[./,]", fact["target"])[:-1]
        if qualifier and category != "SQL call" and not (
                category in {"SQL view base", "SQL index base"} and "." in sql_key and sql_paths):
            matches = [c for c in candidates if qualifier[-1] in
                       {c["library"].upper(), c["source_file"].upper()}]
            declared = [c for c in candidates if c["library"] or "," in fact["target"]]
            candidates = matches or ([] if declared or category in {"program call", "batch submission", "file override"}
                                     and fact["path"].lower().endswith((".cl", ".clle", ".clp")) else candidates)
        fact["resolution"] = ("export candidate" if len(candidates) == 1 else
                              "ambiguous" if candidates else "unresolved")
        fact["resolved"] = candidates[0]["path"] if len(candidates) == 1 else ""
        if category in {"record write", "record update", "record delete"} and fact["resolved"]:
            target_kind = candidates[0]["kind"]
            if target_kind == "Printer file":
                fact["category"] = "printer write"
            elif target_kind == "Display file":
                fact["category"] = "display write"
        edges.append({k: fact[k] for k in ("id", "category", "path", "start", "end", "target", "file", "resolution", "resolved", "declaration")
                      if k in fact})
    gaps = [f"{item['path']}: {item['encoding']}" for item in inventory
            if not item["line_count"] and item["kind"] != "Data fixture"]
    exclusions, _ = source_boundary(files)
    gaps.extend(f"Manifest entry missing from export: {p}" for p in sorted(set(declarations) - {p.casefold() for p in files})
                if not excluded_by_root(declarations[p][0]["path"], exclusions))
    return {"inventory": inventory, "facts": facts, "edges": edges, "gaps": gaps,
            "analysis_groups": analysis_groups(inventory, edges),
            "counts": dict(Counter(i["kind"] for i in inventory)),
            "archive_sha256": digest(data), "manifest_entries": len(metadata)}
