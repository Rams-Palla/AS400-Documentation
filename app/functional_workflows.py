"""Source control structure for the existing canonical operation documentation."""
import re
from collections import defaultdict, deque
from dataclasses import dataclass, field

from .calculation_control import sql_words, tokens
from .catalog import mask_sql_comments
from .discovery import cl_commands
from .developer import result_sites
from .manual import redact_record
from .operation_model import call_identity, relationship_kind
from .store import digest, encode

RPG = {"RPG", "RPGLE", "SQLRPGLE"}
QUOTED = r"'(?:[^']|'')*'|\"(?:[^\"]|\"\")*\""
RPG_SCAN = re.compile(QUOTED + r"|//[^\n]*|/\*[\s\S]*?\*/|;")
CONTROL_ENDS = set("ELSE ELSEIF ENDIF WHEN OTHER ENDSL ENDDO ENDFOR ON-ERROR ENDMON".split())


@dataclass(frozen=True)
class Statement:
    text: str
    start: int
    end: int
    ordinal: int = 0
    verb: str | None = None
    argument: str | None = None

    @property
    def opcode(self):
        return self.verb or self.text.split(maxsplit=1)[0].upper()

    @property
    def operand(self):
        if self.argument is not None:
            return self.argument
        return self.text[len(self.opcode):].strip()


@dataclass
class Block:
    statement: Statement
    body: list = field(default_factory=list)
    alternatives: list = field(default_factory=list)
    end: Statement | None = None


class UnsupportedFlow(ValueError):
    """The source cannot be converted to a complete flow using the supported grammar."""


def rpg_statements(lines):
    """Keep statement order, including multiple RPG operations on one source line."""
    source = "\n".join("" if line.lstrip().startswith(("**", "/")) and not line.lstrip().startswith("/*") else line
                       for line in lines)
    source = RPG_SCAN.sub(lambda match: re.sub(r"[^\n]", " ", match[0]) if match[0].startswith(("//", "/*")) else match[0], source)
    start, interface, runtime, ordinal = 0, None, False, 0
    for marker in RPG_SCAN.finditer(source):
        if marker[0] != ";":
            continue
        raw = source[start:marker.start()]
        first = source.count("\n", 0, start + len(raw) - len(raw.lstrip())) + 1
        start = marker.end()
        text = " ".join(raw.splitlines()).strip()
        if not text:
            continue
        statement = Statement(text, first, source.count("\n", 0, marker.start()) + 1, ordinal)
        ordinal += 1
        op = statement.opcode
        if interface:
            if op == interface:
                interface = None
            continue
        if op in {"DCL-PR", "DCL-PI", "DCL-DS", "DCL-ENUM"} and not re.search(r"\bQUALIFIED\s+LIKEDS\b|\bLIKEDS\s*\(", text, re.I):
            interface = "END-" + op[4:]
            continue
        if op.startswith(("DCL-", "CTL-", "END-DS")):
            if op == "DCL-PROC" and runtime:
                raise UnsupportedFlow("Additional RPG procedures require a separate entry-point scope.")
            continue
        if op in {"GOTO", "TAG", "EXSR", "BEGSR", "ENDSR", "END-PROC", "CALLB"}:
            raise UnsupportedFlow(f"Control transfer {op} needs a separately verified flow.")
        runtime = True
        yield statement
    if source[start:].strip() or interface:
        raise UnsupportedFlow("Incomplete RPG statement or declaration boundary.")


def fixed_rpg_statements(lines):
    comparisons = {"EQ": "=", "NE": "<>", "GT": ">", "LT": "<", "GE": ">=", "LE": "<="}
    for line, raw in enumerate(lines, 1):
        if raw[5:6].upper() != "C" or raw[6:7] == "*":
            continue
        if raw[6:11].strip():
            raise UnsupportedFlow("Fixed-format indicator or control-level guards require verified branch evidence.")
        opcode = raw[25:35].strip().upper()
        if not opcode or opcode in {"PLIST", "PARM", "KLIST", "KFLD"}:
            continue
        condition = raw[35:].strip()
        if opcode.startswith(("IF", "DOW", "DOU")) and opcode[-2:] in comparisons:
            condition = f'{raw[11:25].strip()} {comparisons[opcode[-2:]]} {raw[35:49].strip()}'
            opcode = opcode[:-2]
        if opcode in {"GOTO", "TAG", "EXSR", "BEGSR", "ENDSR", "CALLB", "CABEQ", "CAS", "DO", "COMP"}:
            raise UnsupportedFlow(f"Fixed-format {opcode} requires verified transfer or indicator evidence.")
        yield Statement(raw.strip(), line, line, line, opcode, condition)


COBOL_TOKEN = re.compile(QUOTED + r"|\b(?:END-EVALUATE|END-IF|EVALUATE|WHEN|ELSE|IF|MOVE|COMPUTE|"
                         r"ADD|SUBTRACT|MULTIPLY|DIVIDE|DISPLAY|CALL|GOBACK|STOP\s+RUN|CONTINUE|PERFORM|GO\s+TO)\b", re.I)


def cobol_statements(lines):
    source = "\n".join("" if raw[6:7] in {"*", "/"} else raw[7:72] if raw[:6].strip().isdigit() or raw[:6] == "      "
                       else raw for raw in lines)
    procedure = re.search(r"\bPROCEDURE\s+DIVISION\b[^.]*\.", source, re.I)
    if not procedure:
        raise UnsupportedFlow("COBOL procedure entry is unavailable.")
    starts = [row for row in COBOL_TOKEN.finditer(source, procedure.end()) if row[0][0] not in "'\""]
    for index, match in enumerate(starts):
        boundary = starts[index + 1].start() if index + 1 < len(starts) else len(source)
        text = " ".join(source[match.start():boundary].split()).rstrip(".")
        first = source.count("\n", 0, match.start()) + 1
        last = source.count("\n", 0, match.start() + len(source[match.start():boundary].rstrip())) + 1
        opcode = match[0].upper()
        argument = text[len(match[0]):].strip()
        if opcode in {"PERFORM", "GO TO"} or opcode == "EVALUATE" and argument.upper() != "TRUE":
            raise UnsupportedFlow(f"COBOL {opcode} requires verified paragraph or selector semantics.")
        aliases = {"EVALUATE": "SELECT", "WHEN": "WHEN-GROUP", "END-EVALUATE": "ENDSL", "END-IF": "ENDIF",
                   "GOBACK": "RETURN", "STOP RUN": "RETURN"}
        verb = "OTHER" if opcode == "WHEN" and argument.upper() == "OTHER" else aliases.get(opcode, opcode)
        yield Statement(text, first, last, index, verb, argument)


def source_statements(lines, kind):
    if kind in RPG:
        if not any(line.lstrip().startswith("**FREE") for line in map(str.upper, lines)) and any(
                len(line) > 6 and line[5:6].upper() in {"C", "D", "F", "H", "P"} and not line[:5].strip() for line in lines):
            return list(fixed_rpg_statements(lines))
        return list(rpg_statements(lines))
    if kind == "COBOL":
        return list(cobol_statements(lines))
    if kind == "CL":
        steps = [Statement(text, first, last, i) for i, (first, last, text) in enumerate(cl_commands(lines))]
        if any(step.opcode in {"IF", "ELSE", "DO", "DOFOR", "DOWHILE", "DOUNTIL", "ENDDO", "MONMSG", "GOTO", "SELECT"}
               for step in steps):
            raise UnsupportedFlow("CL conditional commands or monitors require a verified command scope.")
        return [step for step in steps if step.opcode not in {"PGM", "DCL", "ENDPGM", "DCLF"}]
    if kind == "Db2 SQL":
        sql = mask_sql_comments("\n".join(lines))
        steps, start = [], 0
        for end in [*(left for word, left, _ in sql_words(sql) if word == ";"), len(sql)]:
            raw = sql[start:end]
            if raw.strip():
                first = sql.count("\n", 0, start + len(raw) - len(raw.lstrip())) + 1
                last = sql.count("\n", 0, start + len(raw.rstrip())) + 1
                steps.append(Statement(" ".join(raw.split()), first, last, len(steps)))
            start = end + 1
        if any(step.opcode not in {"SELECT", "WITH", "VALUES"} for step in steps):
            raise UnsupportedFlow("The SQL source contains definitions or statements without a verified execution trigger.")
        return steps
    raise UnsupportedFlow(f"Structured {kind} control flow requires verified procedure or indicator evidence.")


class ControlBlocks:
    def __init__(self, statements):
        self.statements = statements
        self.index = 0

    def peek(self):
        return self.statements[self.index].opcode if self.index < len(self.statements) else None

    def take(self, expected=None):
        if self.peek() is None or (expected and self.peek() != expected):
            raise UnsupportedFlow(f"Expected {expected or 'a source statement'} at a control boundary.")
        item = self.statements[self.index]
        self.index += 1
        return item

    def sequence(self, stop=()):
        blocks = []
        while (opcode := self.peek()) and opcode not in stop:
            if opcode in CONTROL_ENDS:
                raise UnsupportedFlow(f"Unbalanced {opcode} in source.")
            node = Block(self.take())
            if opcode == "IF":
                stops = {"ELSEIF", "ELSE", "ENDIF"}
                node.body = self.sequence(stops)
                while self.peek() == "ELSEIF":
                    node.alternatives.append(Block(self.take(), self.sequence(stops)))
                if self.peek() == "ELSE":
                    node.alternatives.append(Block(self.take(), self.sequence({"ENDIF"})))
                node.end = self.take("ENDIF")
            elif opcode == "SELECT":
                grouped = []
                while self.peek() in {"WHEN", "WHEN-GROUP"}:
                    choice = self.take()
                    body = self.sequence({"WHEN", "WHEN-GROUP", "OTHER", "ENDSL"})
                    if choice.opcode == "WHEN-GROUP" and not body and self.peek() == "WHEN-GROUP":
                        grouped.append(choice)
                        continue
                    if grouped:
                        grouped.append(choice)
                        choice = Statement(" ".join(item.text for item in grouped), grouped[0].start, choice.end,
                                           grouped[0].ordinal, "WHEN", " OR ".join(f"({item.operand})" for item in grouped))
                        grouped = []
                    node.alternatives.append(Block(choice, body))
                if self.peek() == "OTHER":
                    node.alternatives.append(Block(self.take(), self.sequence({"ENDSL"})))
                node.end = self.take("ENDSL")
            elif opcode in {"DOU", "DOW", "FOR"}:
                end = "ENDFOR" if opcode == "FOR" else "ENDDO"
                node.body, node.end = self.sequence({end}), self.take(end)
            elif opcode == "MONITOR":
                node.body = self.sequence({"ON-ERROR", "ENDMON"})
                handler = self.take("ON-ERROR")
                node.alternatives.append(Block(handler, self.sequence({"ENDMON"})))
                node.end = self.take("ENDMON")
            blocks.append(node)
        return blocks


def action_value(condition):
    parts = tokens(condition)
    return (parts[0], parts[2]) if len(parts) == 3 and parts[1] == "=" and parts[2].startswith("'") else None


def action_outcome(condition, action):
    parts = tokens(condition)
    if action and len(parts) == 3 and parts[0] == action[0] and parts[1] in {"=", "<>"} and parts[2].startswith("'"):
        return (parts[2] == action[1]) == (parts[1] == "=")
    return None


def specialized_action(statements, dispatch):
    action = action_value(dispatch[0]["condition"]) if len(dispatch) == 1 else None
    if not action:
        return None
    changes = re.compile(rf"^(?:EVAL\s+)?{re.escape(action[0])}\s*(?:[+*/-]?=)(?!=)", re.I)
    if any(changes.match(item.text) for item in statements):
        return None
    if any(item.opcode in {"IF", "ELSEIF", "WHEN"} and action_outcome(item.operand, action) is not None for item in statements):
        return action
    return None


class SourceFlow:
    def __init__(self, ident, path, action, calls, results):
        self.ident, self.path, self.action = ident, path, action
        self.calls = calls
        self.results = results
        self.nodes, self.edges = {}, []
        self.exit = self.node("end", "Workflow exit")

    def node(self, kind, label, statement=None, variant="", **attributes):
        suffix = [statement.start, statement.ordinal] if statement else []
        ident = "step_" + digest(encode([self.ident, self.path, kind, variant, *suffix]))[:24]
        source = {"path": self.path, "line": statement.start, "end": statement.end} if statement else None
        self.nodes[ident] = {"id": ident, "type": kind, "label": label, "source": source,
                             "statement": statement.text if statement else None,
                             "ordinal": statement.ordinal if statement else None, **attributes}
        return ident

    def edge(self, source, target, kind="sequential", label=None):
        self.edges.append({"source": source, "target": target, "type": kind, "label": label})

    def chain(self, blocks, following, loop=None):
        for block in reversed(blocks):
            following = self.block(block, following, loop)
        return following

    def branch(self, branches, following, loop):
        otherwise = following
        for branch in reversed(branches):
            statement = branch.statement
            if statement.opcode in {"ELSE", "OTHER"}:
                fallback = self.node("activity", f"{statement.opcode.title()} branch", statement)
                self.edge(fallback, self.chain(branch.body, following, loop), "alternative branch")
                otherwise = fallback
                continue
            condition = statement.operand
            fixed = action_outcome(condition, self.action)
            node = self.node("decision", condition, statement, condition=condition, selected_outcome=fixed)
            if fixed is not False:
                self.edge(node, self.chain(branch.body, following, loop), "conditional true", "True")
            if fixed is not True:
                self.edge(node, otherwise, "conditional false", "False")
            otherwise = node
        return otherwise

    def block(self, block, following, loop):
        statement = block.statement
        op = statement.opcode
        if op == "IF":
            return self.branch([Block(statement, block.body), *block.alternatives], following, loop)
        if op == "SELECT":
            return self.branch(block.alternatives, following, loop)
        if op in {"DOU", "DOW", "FOR"}:
            test = self.node("loop", statement.operand, statement, condition=statement.operand,
                             test_position="after body" if op == "DOU" else "before body",
                             terminator_line=block.end.start)
            entry = self.node("activity", "Enter loop body", statement, "enter") if op == "DOU" else test
            tail = self.node("activity", "Repeat loop test", block.end, "repeat")
            self.edge(tail, test, "loop continuation")
            body = self.chain(block.body, tail, (following, tail))
            if op == "DOU":
                self.edge(entry, body)
            self.edge(test, body, "loop continuation", "False" if op == "DOU" else "True" if op == "DOW" else "Next value")
            self.edge(test, following, "loop exit", "True" if op == "DOU" else "False" if op == "DOW" else "Range exhausted")
            return entry
        if op == "MONITOR":
            handler, = block.alternatives
            handler_id = self.node("failure", "Handle monitored exception", handler.statement)
            self.edge(handler_id, self.chain(handler.body, following, loop))
            existing = set(self.nodes)
            normal = self.chain(block.body, following, loop)
            for ident in sorted(self.nodes.keys() - existing):
                if self.nodes[ident]["type"] in {"activity", "decision", "invocation", "commit", "rollback"}:
                    self.edge(ident, handler_id, "exception", handler.statement.operand or "Monitored error")
            return normal
        if op in {"LEAVE", "ITER"}:
            if not loop:
                raise UnsupportedFlow(f"{op} is outside a supported loop.")
            node = self.node("activity", "Exit loop" if op == "LEAVE" else "Continue loop", statement)
            self.edge(node, loop[0 if op == "LEAVE" else 1], "loop exit" if op == "LEAVE" else "loop continuation")
            return node
        if op == "RETURN":
            node = self.node("return", "Return to caller", statement, outcome=statement.operand or "Current result")
            self.edge(node, self.exit, "return")
            return node
        return self.activity(statement, following)

    def activity(self, statement, following):
        sql = re.match(r"EXEC\s+SQL\s+(SELECT|INSERT|UPDATE|DELETE|COMMIT|ROLLBACK)\b(?:\s+(?:INTO\s+|FROM\s+)?([^\s(]+))?", statement.text, re.I)
        op = sql[1].upper() if sql else statement.opcode
        calls = [row for row in self.calls if statement.start <= row["line"] <= statement.end
                 and row["match"].search(statement.text)]
        result = next((value for variable, value in self.results.get(statement.start, ()) if
                       re.match(rf"^{re.escape(variable)}\s*=\s*'{re.escape(value)}'", statement.text, re.I)), None)
        if calls:
            kind, label = "invocation", "Submit job" if op == "SBMJOB" else "Invoke " + ", ".join(
                dict.fromkeys(row["target"].rsplit("/", 1)[-1].split(".")[0] for row in calls))
        elif op in {"COMMIT", "ROLLBACK"}:
            kind, label = op.lower(), "Commit changes" if op == "COMMIT" else "Roll back changes"
        elif result and result.upper() != "OK":
            kind, label = "failure", f"Set result to {result}"
        elif sql:
            subject = re.search(r"\bFROM\s+([^\s(]+)", statement.text, re.I) if op == "SELECT" else None
            label = {"SELECT": "Read", "INSERT": "Insert into", "UPDATE": "Update", "DELETE": "Delete from"}[op]
            label += " " + (subject[1] if subject else sql[2] or "records")
            kind = "activity"
        else:
            kind, label = "activity", statement.text.splitlines()[0][:72]
        node = self.node(kind, label, statement, result=result,
                         invocations=[{key: value for key, value in row.items() if key != "match"} for row in calls])
        self.edge(node, following, "transaction completion" if kind in {"commit", "rollback"} else
                  "invocation" if kind == "invocation" else "sequential")
        return node

    def build(self, statements, independent_queries=False):
        if not statements:
            raise UnsupportedFlow("No executable statements were established for this entry point.")
        entry = self.node("start", "Independent SQL queries" if independent_queries else "Enter workflow")
        if independent_queries:
            for statement in statements:
                query = self.node("activity", "Evaluate selection and return rows", statement)
                self.edge(entry, query, "independent query")
                self.edge(query, self.exit, "return")
        else:
            self.edge(entry, self.chain(ControlBlocks(statements).sequence(), self.exit))
        outgoing = defaultdict(list)
        for edge in self.edges:
            outgoing[edge["source"]].append(edge["target"])
        visited, pending = set(), deque([entry])
        while pending:
            node = pending.popleft()
            if node not in visited:
                visited.add(node)
                pending.extend(outgoing[node])
        return {"entry": entry, "exit": self.exit, "nodes": [item for key, item in self.nodes.items() if key in visited],
                "transitions": [row for row in self.edges if row["source"] in visited]}


def workflow_id(scope, path):
    return "workflow_" + digest(encode([scope, path]))[:24]


def indexed_calls(edges, lines, members):
    calls = defaultdict(dict)
    external = re.compile(r"\bDCL-PR\s+([\w@$#-]+).*?\bEXTPGM\s*\(\s*['\"]([^'\"]+)", re.I)
    aliases = defaultdict(set)
    for path, source in lines.items():
        for line in source:
            if match := external.search(line):
                aliases[path, re.split(r"[/.]", match[2])[-1].upper()].add(match[1])
    for edge in edges:
        if not edge.get("resolved") or relationship_kind(edge, lines) != "invocation":
            continue
        path, line, target = edge["path"], edge["start"], edge["resolved"]
        if target not in members:
            continue
        member = members[target]["member"].upper()
        names = {member, *aliases[path, member]}
        if declaration := edge.get("declaration"):
            decl_path, number = declaration["path"], declaration["line"]
            if 1 <= number <= len(lines.get(decl_path, ())):
                if match := external.search(lines[decl_path][number - 1]):
                    names.add(match[1])
        expression = "|".join(re.escape(name) for name in sorted(names))
        pattern = re.compile(rf"(?<![\w-])(?:{expression})\s*\(|\bCALL(?:P)?\s+(?:PGM\(\s*)?"
                             rf"['\"]?(?:[\w@$#]+[/.])?(?:{expression})(?![\w-])", re.I)
        site = {"caller": path, "target": target, "line": line, "match": pattern}
        if pattern.search(lines[path][line - 1]):
            calls[path][line, target] = site
    return {path: list(rows.values()) for path, rows in calls.items()}


def graph_issues(graph, expected=None):
    """Check structural guarantees and, when available, the source-derived graph contract."""
    errors = []
    nodes = {item["id"]: item for item in graph["nodes"]}
    if len(nodes) != len(graph["nodes"]) or graph["entry"] not in nodes or graph["exit"] not in nodes:
        errors.append("Missing or duplicate entry, exit, or step identity.")
    outgoing = defaultdict(list)
    for edge in graph["transitions"]:
        if edge["source"] not in nodes or edge["target"] not in nodes:
            errors.append("A transition refers to an unknown step.")
        outgoing[edge["source"]].append(edge["type"])
    for ident, node in nodes.items():
        edges = set(outgoing[ident])
        source = node["source"]
        if node["type"] not in {"start", "end"} and (not source or not 1 <= source["line"] <= source["end"]):
            errors.append("An executable step lacks valid source coordinates.")
        if node["type"] == "invocation" and (not source or not node.get("invocations") or any(
                call["caller"] != source["path"] or not source["line"] <= call["line"] <= source["end"]
                for call in node["invocations"])):
            errors.append("An invocation is unrelated to its implementing source statement.")
        if node["type"] in {"commit", "rollback"} and not re.match(
                rf"^(?:EXEC\s+SQL\s+)?{node['type']}\b", node["statement"] or "", re.I):
            errors.append("A transaction boundary lacks an executing source statement.")
        if node["type"] == "decision":
            fixed = node["selected_outcome"]
            required = {"conditional true", "conditional false"} if fixed is None else {
                "conditional true" if fixed else "conditional false"}
            if edges - {"exception"} != required:
                errors.append("A decision is missing its applicable alternative or has an unsupported transition.")
        if node["type"] == "return" and (edges != {"return"} or any(
                edge["target"] != graph["exit"] for edge in graph["transitions"] if edge["source"] == ident)):
            errors.append("A return must terminate the current workflow.")
        if node["type"] == "loop" and not {"loop continuation", "loop exit"} <= edges:
            errors.append("A loop lacks a continuation or exit.")
    if expected is not None and graph != expected:
        errors.append("Workflow nodes, evidence, or transitions differ from the source-derived graph.")
    return list(dict.fromkeys(errors))


def build_workflows(document, snapshot, discovery):
    """Project source execution paths without reauthoring accepted business or ownership semantics."""
    canonical = document["canonical_operations"]
    members = {row["path"]: row for row in document["inventory"]}
    lines = {path: snapshot.lines(path) for path in snapshot.index()}
    operations = canonical["operations"]
    linked_operations = defaultdict(list)
    concrete_targets = {}
    for operation in operations:
        for path in operation["implementing_source_members"]:
            linked_operations[path].append(workflow_id(operation["id"], path))
        for dispatch in operation["dispatch"]:
            concrete_targets[call_identity(dispatch)] = workflow_id(operation["id"], dispatch["target"])
    components = {row["path"]: row["component"] for row in canonical["components"] if row["component"]}
    shared_paths = {path for path, row in components.items() if row["role"] == "operational orchestration"}
    shared_paths.update(dispatch["caller"] for row in operations for dispatch in row["dispatch"])
    shared_paths.update(link["path"] for row in operations for link in row["relationships"] if
                        link["role"] in {"calculation dependency", "supporting validation"}
                        and members[link["path"]]["kind"] == "COBOL")
    shared_paths -= linked_operations.keys()
    shared_paths.update(path for path, workflows in linked_operations.items() if len(workflows) > 1)
    calls = indexed_calls([*discovery["edges"], *document["edges"]], lines, members)
    by_data, ledgers = defaultdict(list), {}
    retained = {row["id"]: row for section in document["sections"] for row in section["claims"]
                if row["section"] in {"programs", "rules", "batch"}}
    evidence_by_path = defaultdict(list)
    for trace in document["traceability"]:
        if trace["claim_id"] not in retained:
            continue
        for evidence in trace["evidence"]:
            for coordinate in evidence.get("locations", []):
                if coordinate["role"] == "direct":
                    evidence_by_path[evidence["path"]].append((trace["claim_id"], coordinate["start"], coordinate["end"]))
    for row in document["data_access"]:
        by_data[row["program"]].append(row)
    for row in document.get("source_coverage_ledger", []):
        ledgers[row["path"]] = row["functional_blocks"]
    for rows in calls.values():
        for row in rows:
            target = row["target"]
            candidates = linked_operations.get(target, [])
            row["workflow"] = (concrete_targets.get(call_identity(row)) or
                               (workflow_id("shared", target) if target in shared_paths else
                                candidates[0] if len(candidates) == 1 else None))

    workflows = []
    scopes = [(row, path) for row in operations for path in row["implementing_source_members"]]
    scopes += [(None, path) for path in sorted(shared_paths)]
    for operation, path in scopes:
        kind = members[path]["kind"]
        ident = workflow_id(operation["id"] if operation else "shared", path)
        component = components.get(path, {})
        prerequisites = [{
            "caller_path": row["caller"], "caller_line": row["line"],
            "target_path": row["target"], "condition": row.get("condition"),
            "condition_path": row["caller"] if row.get("condition") else None,
            "condition_line": row.get("condition_line"), "relationship_role": row["role"],
            "evidence": [{"path": row["caller"], "line": row["line"], "role": "caller invocation"}],
            **({"basis": row["basis"]} if row.get("basis") else {}),
        } for row in (operation or {}).get("relationships", []) if row["scope"] == "shared prerequisite"]
        dispatch = [row for row in (operation or {}).get("dispatch", []) if row["target"] == path]
        results = defaultdict(list)
        for result in result_sites(path, lines.get(path, ()), kind):
            results[result["result_line"]].append((result["parameter"], result["code"]))
        record = {"id": ident, "title": operation["title"] if operation else f'{members[path]["member"]} processing',
                  "path": path, "type": "operation" if operation else "shared application processing",
                  "operation": operation["id"] if operation else None, "module": operation["module_id"] if operation else None,
                  "purpose": operation["purpose"][0] if operation else component.get("responsibility", "Routes application entry actions."),
                  "triggers": operation["triggers"] if operation else [], "dispatch": dispatch,
                  "prerequisites": prerequisites, "outcome": operation["outcome"] if operation else None,
                  "findings": [], "transaction": {"local": [], "caller": []}, "limitations": []}
        if kind == "Db2 SQL":
            record["limitations"].append("The source defines independent queries. Runtime execution and scheduling are unverified.")
        try:
            statements = source_statements(lines.get(path, ()), kind)
            action = None
            if operation and len(linked_operations[path]) > 1:
                action = specialized_action(statements, dispatch)
                if not action:
                    raise UnsupportedFlow("No stable source action condition qualifies this operation-specific path.")
            graph = SourceFlow(ident, path, action, calls.get(path, []), results).build(statements, kind == "Db2 SQL")
            if issues := graph_issues(graph):
                raise UnsupportedFlow(" ".join(issues))
        except UnsupportedFlow as error:
            record["limitations"].append(str(error))
            record["status"] = "applicable but incomplete"
            record["graph"] = None
            workflows.append(record)
            continue
        for node in graph["nodes"]:
            if not (source := node["source"]):
                continue
            node["functional_blocks"] = [block["id"] for block in ledgers.get(path, []) if any(
                first <= source["end"] and source["line"] <= last for first, last in block["source_ranges"])]
            node["data"] = [{"target": row["target"], "path": row["target_path"], "operation": row["operation"]}
                            for row in by_data[path] if source["line"] <= row["line"] <= source["end"]
                            and node["type"] not in {"decision", "loop", "return"}]
            if node["type"] in {"commit", "rollback"}:
                record["transaction"]["local"].append({"type": node["type"], "step": node["id"], **source})
        covered = {line for node in graph["nodes"] if (source := node["source"])
                   for line in range(source["line"], source["end"] + 1)}
        record["findings"] = sorted({claim for claim, first, last in evidence_by_path[path]
                                     if any(first <= line <= last for line in covered)})
        record["calculation_sites"] = [site["id"] for site in document.get("calculation_sites", [])
                                       if site["path"] == path and site["line"] in covered]
        record.update(status="evidence qualified", graph=graph)
        workflows.append(record)

    by_id = {row["id"]: row for row in workflows}
    for record in workflows:
        if record["graph"] is None:
            continue
        for entry in record["dispatch"]:
            caller = by_id.get(workflow_id("shared", entry["caller"]))
            if caller and caller["transaction"]["local"]:
                record["transaction"]["caller"].append({"workflow": caller["id"], "path": caller["path"], "line": entry["line"]})
        for node in record["graph"]["nodes"]:
            for invocation in node.get("invocations", []):
                if invocation["workflow"] not in by_id:
                    invocation["workflow"] = None
    return redact_record(workflows)
