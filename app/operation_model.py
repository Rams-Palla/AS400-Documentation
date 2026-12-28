"""Application-wide A3 synthesis and deterministic operation ownership checks."""
import re
from collections import defaultdict
from typing import Literal

from pydantic import BaseModel

from .catalog import IDENTIFIER, feature_key, mask_sql_comments
from .discovery import PROGRAMS, cl_commands, cl_operational_constructs
from .manual import redact_lines, redact_record
from .store import digest, encode

SCOPE = "Canonical business functionality synthesis"
CALLS = {"program call", "program invocation"}
DECLARATIONS = {"program prototype", "external procedure prototype"}
EXTERNAL_DECLARATION = re.compile(r"(?:^|;)\s*DCL-(?:PR|PI)\b|\bEXT(?:PGM|PROC)\s*\(", re.I)
VIEW = re.compile(rf"^\s*CREATE\s+(?:OR\s+REPLACE\s+)?VIEW\s+"
                  rf"((?:{IDENTIFIER})(?:\s*[./]\s*(?:{IDENTIFIER}))?)"
                  rf"(?:\s*\([^)]*\))?\s+AS\b", re.I)
Relationship = Literal["shared business implementation", "supporting validation", "authorization dependency",
                       "calculation dependency", "data-access dependency", "upstream caller", "downstream processing",
                       "technical utility", "interface component", "operational orchestration"]
Responsibility = Literal["shared support", "technical utility", "interface component", "operational orchestration",
                         "build and deployment", "unresolved"]


class BusinessModule(BaseModel):
    name: str
    purpose: str
    domain: str | None


class SourceBlock(BaseModel):
    member: str
    start: int
    end: int
    responsibility: str


class SupportingMember(BaseModel):
    member: str
    role: Relationship


class BusinessOperation(BaseModel):
    module: str
    name: str
    purpose: str
    trigger: str
    outcome: str
    implementation: list[SourceBlock]
    dispatch: list[str]
    supporting: list[SupportingMember]


class TechnicalComponent(BaseModel):
    member: str
    role: Responsibility
    line: int
    responsibility: str


class CanonicalSynthesis(BaseModel):
    modules: list[BusinessModule]
    operations: list[BusinessOperation]
    components: list[TechnicalComponent]


def member_aliases(inventory):
    paths = sorted(row["path"] for row in inventory if row["kind"] in PROGRAMS | {"Db2 SQL"})
    return {f"M{i}": path for i, path in enumerate(paths, 1)}


def relationship_kind(edge, lines):
    path, line = edge["path"], edge["start"]
    if edge["category"] not in CALLS | DECLARATIONS or not 1 <= line <= len(lines.get(path, ())):
        return None
    code = lines[path][line - 1].strip()
    if not code or code.startswith(("//", "--", "/*", "*>")):
        return None
    if edge["category"] in DECLARATIONS or EXTERNAL_DECLARATION.search(code):
        return "declaration"
    declaration = edge.get("declaration") or {}
    if (declaration.get("path"), declaration.get("line")) == (path, line):
        return "declaration"
    return "invocation"


def call_identity(row):
    return row["caller"], row["line"], row["target"]


def dispatch_entries(edges, lines):
    """Index conditioned call sites, preserving distinct branches into one program."""
    entries = {}
    branches = {}
    for edge in sorted(edges, key=lambda row: (row["path"], row["start"], row.get("resolved") or "")):
        caller, line, target = edge["path"], edge["start"], edge.get("resolved")
        if not target or relationship_kind(edge, lines) != "invocation":
            continue
        source = lines[caller]
        for number in range(line, max(0, line - 4), -1):
            statement = source[number - 1].strip()
            match = re.match(r"^(?:[Cc]\s+)?(WHEN|ELSEIF|IF|ELSEIFCOND|IFCOND)\s+([^;]+)", statement, re.I)
            opens_block = number == line or not statement[match.end():].strip("; ") if match else False
            if match and opens_block and (match[1].upper() == "WHEN" or re.search(r"['\"]", match[2])):
                entries[caller, line, target] = {"caller": caller, "target": target, "line": line,
                                                 "condition_line": number, "condition": match[2].strip()}
                break
            if number < line and statement and not statement.startswith(("//", "/*", "*")):
                break
        if (caller, line, target) not in entries:
            if caller not in branches:
                branches[caller] = select_branches(source)
            if branch := branches[caller].get(line):
                number, condition = branch
                entries[caller, line, target] = {"caller": caller, "target": target, "line": line,
                                                 "condition_line": number, "condition": condition}
    return {f"D{i}": row for i, row in enumerate(entries.values(), 1)}


def reconcile_operation_relationships(canonical, edges, lines):
    """Keep call-site claims at their evidenced scope and preserve declared dependencies separately."""
    invocations, declarations = {}, defaultdict(dict)
    for edge in edges:
        target = edge.get("resolved")
        if not target:
            continue
        caller, line = edge["path"], edge["start"]
        kind = relationship_kind(edge, lines)
        site = {"caller": caller, "target": target, "line": line}
        if kind == "invocation":
            if location := edge.get("declaration"):
                declarations[caller, target][location["path"], location["line"]] = location
            invocations[caller, line, target] = site
        elif kind == "declaration":
            declarations[caller, target][caller, line] = {"path": caller, "line": line}
    conditions = {call_identity(row): row for row in dispatch_entries(edges, lines).values()}
    # Saved dispatch records preserve the action identity used when A3 selected an operation.
    operations = canonical["operations"]
    primary_by_path = defaultdict(set)
    selected_by_site = defaultdict(set)
    for operation in operations:
        for path in operation["implementing_source_members"]:
            primary_by_path[path].add(operation["id"])
        for row in operation["dispatch"]:
            selected_by_site[call_identity(row)].add(operation["id"])

    revised = []
    for operation in operations:
        ident = operation["id"]
        primary = set(operation["implementing_source_members"])
        previous = [*operation.get("program_dependencies", []), *operation["relationships"]]
        roles = {(row["caller"], row["target"], row["path"]): row["role"] for row in previous}
        prerequisites = {call_identity(row): row for row in previous if row.get("basis") ==
                         "conditional call before operation dispatch"}
        pairs, links = {}, []
        for key, site in invocations.items():
            caller, line, target = key
            callers_primary, targets_primary = caller in primary, target in primary
            prior = prerequisites.get(key)
            prerequisite = prior and any(entry["caller"] == caller and line < entry["condition_line"]
                                         for entry in operation["dispatch"])
            if callers_primary == targets_primary and not prerequisite:
                continue
            path = target if callers_primary or prerequisite else caller
            pair = caller, target, path
            role = roles.get(pair, "downstream processing" if callers_primary else "upstream caller")
            pairs[pair] = {"path": path, "caller": caller, "target": target, "role": role}
            selected = selected_by_site[key]
            if ident in selected:
                evidence_type = "operation dispatch"
            elif prerequisite:
                evidence_type = "shared prerequisite"
            elif selected:
                continue
            elif callers_primary and any(block["path"] == caller and block["start"] <= line <= block["end"]
                                         for block in operation["ownership_evidence"]):
                evidence_type = "implementation call"
            elif targets_primary and key not in conditions and len(primary_by_path[target]) == 1:
                evidence_type = "shared invocation"
            else:
                continue
            evidence = {**site, "path": path, "role": role, "scope": evidence_type}
            if branch := conditions.get(key):
                evidence.update(condition=branch["condition"], condition_line=branch["condition_line"])
            if prerequisite:
                evidence["basis"] = prior["basis"]
            links.append(evidence)

        for caller, target in declarations:
            if (caller in primary) == (target in primary):
                continue
            path = target if caller in primary else caller
            pair = caller, target, path
            pairs.setdefault(pair, {"path": path, "caller": caller, "target": target,
                                    "role": roles.get(pair, "interface declaration")})
        for pair, dependency in pairs.items():
            relevant = [call_identity(row) for row in links if (row["caller"], row["target"], row["path"]) == pair]
            dependency["scope"] = "program dependency"
            dependency["qualification"] = ("Operation call sites are listed separately." if relevant else
                                           "Source dependency retained; operation-specific invocation is undetermined.")
            dependency["declarations"] = list(declarations[pair[:2]].values())
        revised.append({**operation, "relationships": links, "program_dependencies": list(pairs.values())})
    components = [{**component, "supporting_operations": [
        {"operation": op["id"], "role": role} for op in revised for role in sorted({row["role"] for row in
            [*op["relationships"], *op["program_dependencies"]] if row["path"] == component["path"]})]}
                  for component in canonical["components"]]
    return {**canonical, "operations": revised, "components": components}


def supporting_sql_views(inventory, lines, sites):
    """Record Db2 view definitions as technical owners of their authored expressions."""
    from .calculation_control import sql_words

    by_path = defaultdict(list)
    for site in sites:
        by_path[site["path"]].append(site)
    definitions = []
    for member in inventory:
        path = member["path"]
        if member["kind"] != "Db2 SQL" or not by_path[path]:
            continue
        source = mask_sql_comments("\n".join(lines[path]))
        views, start = [], 0
        ends = [left for word, left, _ in sql_words(source) if word == ";"]
        for end in [*ends, len(source)]:
            statement = source[start:end]
            if view := VIEW.match(statement):
                first = source.count("\n", 0, start + len(statement) - len(statement.lstrip())) + 1
                last = source.count("\n", 0, start + len(statement.rstrip())) + 1
                tokens = list(sql_words(statement[view.end():]))
                section = statement[view.end():]
                select = next((right for word, _, right in tokens if word == "SELECT"), None)
                read = next((left for word, left, _ in tokens if word == "FROM" and select is not None and left > select), None)
                predicate = next((right for word, _, right in tokens if word == "WHERE" and read is not None and right > read), None)
                boundary = next((left for word, left, _ in tokens if predicate is not None and left > predicate and
                                 word in {"GROUP", "ORDER", "HAVING", "FETCH", "UNION", "EXCEPT", "INTERSECT", "WITH"}), len(section))
                name = view[1]
                views.append({"id": "sql_view_" + digest(encode([path, name]))[:24], "name": name,
                    "path": path, "start": first, "end": last, "role": "supporting SQL view definition",
                    "projection": section[select:read].strip() if read is not None else None,
                    "predicate": section[predicate:boundary].strip() if predicate is not None else None,
                    "calculation_sites": [site["id"] for site in by_path[path] if first <= site["line"] <= last],
                    "qualification": "Source defines a view. Runtime use, consumers, and scheduling are unverified."})
            start = end + 1
        if any(view["calculation_sites"] for view in views):
            definitions.extend(views)
    return redact_record(definitions)


def select_branches(lines):
    active, found = [], {}
    for number, line in enumerate(lines, 1):
        text = line.strip()
        if re.match(r"^(SELECT\s*;|EVALUATE\b)", text, re.I):
            active.append(None)
        elif active and re.match(r"^(ENDSL|END-EVALUATE)\b", text, re.I):
            active.pop()
        elif active and (branch := re.match(r"^WHEN\s+([^;]+)", text, re.I)):
            active[-1] = (number, branch[1].strip())
        elif active and re.match(r"^OTHER\b", text, re.I):
            active[-1] = None
        if active and active[-1]:
            found[number] = active[-1]
    return found


def matching_select_range(source, condition):
    normalize = lambda value: re.sub(r"\s+", "", value).casefold()
    target = normalize(condition)
    matching = [(number, start) for number, (start, guard) in select_branches(source).items()
                if normalize(guard) == target]
    starts = {start for _, start in matching}
    if len(starts) == 1:
        return next(iter(starts)), matching[-1][0]
    return None


def build_members(inventory, lines):
    builds = {}
    for row in inventory:
        path = row["path"]
        if row["kind"] == "CL":
            start = next((first for first, _, _, role in cl_operational_constructs(lines[path])
                          if role == "build and deployment"), None)
            if start:
                builds[path] = start
    return builds


def synthesis_context(discovery, sources, accepted, feedback, selection=(), previous=None):
    from .agents import AgentContext

    aliases = member_aliases(discovery["inventory"])
    by_path = {path: alias for alias, path in aliases.items()}
    lines = {path: sources.lines(path) for path in sources.paths}
    entries = dispatch_entries(discovery["edges"], lines)
    builds = build_members(discovery["inventory"], lines)
    descriptions = defaultdict(list)
    for claim in accepted:
        detail = claim.get("detail") or {}
        if claim["section"] not in {"programs", "batch", "interfaces"} or not detail.get("steps"):
            continue
        direct = [sources.resolve(point["evidence_id"]) for point in detail.get("evidence_locations", [])
                  if point["role"] == "direct"]
        for path in {ref["path"] for ref in direct if ref} & by_path.keys():
            if len(descriptions[path]) < 3:
                descriptions[path].append((detail.get("purpose") or claim["text"])[:220])
    hints = []
    line_budget = max(6, min(100, 4500 // max(1, len(aliases))))
    for alias, path in aliases.items():
        if selection and path not in selection:
            hints.append({"member": alias, "path": path, "kind": sources.paths[path]["kind"], "scope": "context only"})
            continue
        raw = redact_lines(sources.lines(path), structural=True)
        calls = [edge for edge in discovery["edges"] if edge["path"] == path
                 and edge.get("resolved") in by_path and relationship_kind(edge, lines) == "invocation"]
        important = {n for edge in calls for n in range(edge["start"] - 3, edge["start"] + 3)}
        relevant = [(line, text.strip()) for line, text in enumerate(raw, 1) if text.strip()]
        if len(relevant) > 85:
            relevant = [(line, text) for line, text in relevant if line in important or re.search(
                r"\b(when|evaluate|perform|proc|insert|update|delete|write|exfmt|read|return|call|submit|select|if)\b",
                text, re.I)]
        if len(relevant) > line_budget:
            leading = line_budget * 7 // 10
            selected = [*relevant[:leading], *relevant[-(line_budget - leading):]]
        else:
            selected = relevant
        hints.append({"member": alias, "path": path, "kind": sources.paths[path]["kind"],
                      "build_line": builds.get(path), "accepted_context": descriptions[path],
                      "calls": [[edge["start"], by_path[edge["resolved"]]] for edge in calls],
                      "source": "\n".join(f"{line} {text[:420]}" for line, text in selected)})
    context_kinds = {"Operational notes", "Menu"}
    if not selection:
        context_kinds.update({"Display file", "Printer file"})
    docs = [ref for path in sources.index() if sources.paths[path]["kind"] in context_kinds
            or re.search(r"(?:^|/)readme(?:\.|$)", path, re.I) for ref in sources.spans(path)[:2]][:10]
    signals = [{**row, "id": ident, "caller": by_path.get(row["caller"], row["caller"]),
                "target": by_path[row["target"]]} for ident, row in entries.items() if row["target"] in by_path
                and (not selection or row["target"] in selection)]
    if selection:
        hints.insert(0, {"review_members": sorted(by_path[path] for path in selection),
                        "existing_modules": [row["name"] for row in previous["modules"]]})
        feedback += ("\nThe review_members list defines the complete revision scope. Only return operations and component "
                     "roles for those members. Other members can be listed as dependencies where the source supports it. "
                     "Reuse suitable existing module names. Provide no operation for a member that only sets up schema, "
                     "initializes the application or routes other operations.")
    return AgentContext(evidence=docs, claims=[], feedback=feedback, sections=[], scope=SCOPE,
        static_hints=[{"conditional_calls": signals}, *hints], gaps=[])


def combine_proposals(previous, correction, selected, aliases):
    """Replace only the previously accepted primary records whose members were reviewed."""
    lookup = {path: alias for alias, path in aliases.items()}
    original_modules = {module["id"]: module for module in previous["modules"]}
    modules = {feature_key(module["name"]): module for module in original_modules.values()}
    for module in correction["modules"]:
        modules.setdefault(feature_key(module["name"]), module)
    operations = []
    for row in previous["operations"]:
        if set(row["implementing_source_members"]) & selected:
            if not set(row["implementing_source_members"]) <= selected:
                raise ValueError("Select all primary members of an operation before revising its ownership.")
            continue
        operations.append({"module": original_modules[row["module_id"]]["name"], "name": row["title"],
            "purpose": row["purpose"][0], "trigger": row["triggers"][0], "outcome": row["outcome"],
            "dispatch": row["dispatch_ids"],
            "implementation": [{"member": lookup[block["path"]], "start": block["start"], "end": block["end"],
                                "responsibility": block["basis"]} for block in row["ownership_evidence"]],
            "supporting": [{"member": lookup[path], "role": role} for path, role in sorted({(rel["path"], rel["role"])
                            for rel in [*row.get("program_dependencies", []), *row["relationships"]]
                            if rel["path"] in lookup and rel["role"] != "interface declaration"})]})
    operations += [row for row in correction["operations"] if row["implementation"] and
                   all(aliases.get(block["member"]) in selected for block in row["implementation"])]
    components = [{"member": lookup[component["path"]], "role": component["role"], "line": component["line"],
                   "responsibility": component["responsibility"]}
                  for row in previous["components"] if (component := row["component"]) and component["line"]
                  and component["path"] in lookup and component["path"] not in selected]
    components += [row for row in correction["components"] if aliases.get(row["member"]) in selected]
    return {"modules": list(modules.values()), "operations": operations, "components": components}


def canonical_id(prefix, scope, *labels):
    return prefix + digest(encode([scope, *map(feature_key, labels)]))[:24]


def validate_synthesis(proposal, discovery, sources, scope):
    """Bind model-authored roles to original coordinates and supported dependencies."""
    aliases = member_aliases(discovery["inventory"])
    lines = {path: sources.lines(path) for path in sources.paths}
    entries = dispatch_entries(discovery["edges"], lines)
    builds = build_members(discovery["inventory"], lines)
    calls = defaultdict(list)
    for edge in discovery["edges"]:
        if edge.get("resolved") and relationship_kind(edge, lines) == "invocation":
            calls[edge["path"], edge["resolved"]].append(edge["start"])
    modules = {feature_key(row["name"]): {**row, "id": canonical_id("module_", scope, row["name"])}
               for row in proposal["modules"] if all(row[k].strip() for k in ("name", "purpose"))}
    technical, problems = {}, []
    for row in proposal["components"]:
        path = aliases.get(row["member"])
        if path in lines and 1 <= row["line"] <= len(lines[path]) and row["responsibility"].strip():
            technical[path] = {"path": path, "role": row["role"], "line": row["line"], "responsibility": row["responsibility"]}
    for path, line in builds.items():
        if path in lines and path in aliases.values():
            technical[path] = {"path": path, "role": "build and deployment", "line": line,
                               "responsibility": "Source contains IBM i build or deployment commands."}
    setup = {"CHGCURLIB", "ADDLIBLE", "CHGLIBL", "RMVLIBLE", "OVRDBF", "DLTOVR"}
    for row in discovery["inventory"]:
        path = row["path"]
        if row["kind"] != "CL" or path in builds:
            continue
        commands = [(first, re.split(r"\s|\(", statement.strip(), maxsplit=1)[0].upper())
                    for first, _, statement in cl_commands(lines[path])]
        names = {command for _, command in commands}
        if "CALL" in names and names.intersection(setup) and names <= setup | {"PGM", "ENDPGM", "DCL", "CALL"}:
            technical[path] = {"path": path, "role": "operational orchestration",
                "line": next(line for line, command in commands if command in setup),
                "responsibility": "Prepares the IBM i execution environment and invokes the application entry point."}
    operations, equivalences, merged = {}, {}, []
    used_dispatch = set()
    for row in proposal["operations"]:
        module = modules.get(feature_key(row["module"]))
        if not module or any(not row[k].strip() for k in ("name", "purpose", "trigger", "outcome")):
            problems.append({"operation": row["name"], "reason": "Module or business lifecycle description is incomplete."})
            continue
        primary = []
        for block in row["implementation"]:
            path = aliases.get(block["member"])
            first, last = block["start"], block["end"]
            dispatch = [entries[key] for key in row["dispatch"] if key in entries and entries[key]["target"] == path]
            region = matching_select_range(lines[path], dispatch[0]["condition"]) if len(dispatch) == 1 else None
            if region:
                first, last = region
            if (path in lines and path not in builds and technical.get(path, {}).get("role") != "operational orchestration"
                    and 1 <= first <= last <= len(lines[path]) and any(line.strip() for line in lines[path][first - 1:last])):
                primary.append({"path": path, "start": first, "end": last, "basis": block["responsibility"],
                                "role": "primary business implementation", "source_binding":
                                "matching action branch" if region else "verified source coordinates"})
        if not primary:
            problems.append({"operation": row["name"], "reason": "No eligible source range for primary implementation."})
            continue
        primary_paths = {block["path"] for block in primary}
        dispatch = sorted({key for key in row["dispatch"] if key in entries and entries[key]["target"] in primary_paths})
        if not dispatch and len(primary) == 1:
            block, = primary
            code = " ".join(lines[block["path"]][block["start"] - 1:block["end"]])
            if (any(item["target"] == block["path"] for item in entries.values())
                    and re.search(r"\bSELECT\b.*\bINTO\b.*\bFROM\b", code, re.I)
                    and not re.search(r"\b(?:INSERT|UPDATE|DELETE|MERGE|WRITE|EXFMT|DISPLAY|PRINT|CALL)\b", code, re.I)):
                problems.append({"operation": row["name"], "reason": "Source read is a supporting processing block of dispatched operations."})
                continue
        ident = canonical_id("operation_", scope, module["name"], row["name"])
        signature = (module["id"], tuple(dispatch), *(feature_key(row[key]) for key in ("purpose", "trigger", "outcome")),
                     tuple(sorted((block["path"], block["start"], block["end"]) for block in primary)))
        owner = equivalences.get(signature, ident)
        if owner in operations:
            previous = operations[owner]
            if previous["dispatch_ids"] != dispatch or feature_key(previous["outcome"]) != feature_key(row["outcome"]):
                problems.append({"operation": row["name"], "reason": "Same name was proposed for different outcomes or triggers."})
                continue
            for block in primary:
                if block not in previous["ownership_evidence"]:
                    previous["ownership_evidence"].append(block)
            previous["implementing_source_members"] = sorted({block["path"] for block in previous["ownership_evidence"]})
            merged.append({"superseded_id": ident, "canonical_id": owner, "title": row["name"],
                           "basis": "matching semantic identity, trigger, implementation and outcome"})
            continue
        equivalences[signature] = ident
        support = {}
        for other in row["supporting"]:
            path = aliases.get(other["member"])
            if not path or path in primary_paths:
                continue
            for owner in sorted(primary_paths):
                for caller, target in ((owner, path), (path, owner)):
                    for line in calls[caller, target]:
                        upstream_role = ("operational orchestration" if technical.get(path, {}).get("role") ==
                                         "operational orchestration" else "upstream caller")
                        support[path, caller, line] = {"path": path, "caller": caller, "target": target,
                            "line": line, "role": other["role"] if caller == owner else upstream_role}
            if other["role"] in {"supporting validation", "authorization dependency", "calculation dependency"}:
                for key in dispatch:
                    entry = entries[key]
                    caller = entry["caller"]
                    for line in calls[caller, path]:
                        # An explicit conditional call in the dispatcher supplies context for an earlier prerequisite.
                        if line < entry["condition_line"] and any(item["caller"] == caller and item["target"] == path
                                and item["line"] == line for item in entries.values()):
                            support[path, caller, line] = {"path": path, "caller": caller, "target": path,
                                "line": line, "role": other["role"], "basis": "conditional call before operation dispatch"}
        for (caller, target), coordinates in calls.items():
            if (caller in primary_paths) == (target in primary_paths):
                continue
            path = target if caller in primary_paths else caller
            for line in coordinates:
                role = ("downstream processing" if caller in primary_paths else
                        "operational orchestration" if technical.get(path, {}).get("role") == "operational orchestration"
                        else "upstream caller")
                support.setdefault((path, caller, line), {"path": path, "caller": caller, "target": target,
                                                           "line": line, "role": role})
        operations[ident] = {"id": ident, "module_id": module["id"], "title": row["name"], "purpose": [row["purpose"]],
            "triggers": [row["trigger"]], "outcome": row["outcome"], "ownership_evidence": primary,
            "implementing_source_members": sorted(primary_paths), "relationships": list(support.values()),
            "dispatch_ids": dispatch, "dispatch": [entries[key] for key in dispatch],
            "ownership_status": "source coordinates checked; meaning authored by A3"}
        used_dispatch.update(dispatch)
    used_modules = {row["module_id"] for row in operations.values()}
    coverage = []
    for path in aliases.values():
        if sources.paths[path]["kind"] not in PROGRAMS:
            continue
        primary = [row["id"] for row in operations.values() if path in row["implementing_source_members"]]
        supports = sorted({(row["id"], relation["role"]) for row in operations.values()
                           for relation in row["relationships"] if relation["path"] == path})
        category = technical.get(path)
        coverage.append({"path": path, "primary_operations": primary,
                         "supporting_operations": [{"operation": ident, "role": role} for ident, role in supports],
                         "component": category or (None if primary or supports else {"path": path, "role": "unresolved",
                          "line": None, "responsibility": "No independently supported operation or component role was established."})})
    canonical = {"modules": [row for row in modules.values() if row["id"] in used_modules],
            "operations": list(operations.values()), "components": coverage, "issues": problems, "merged": merged,
            "unmapped_dispatch": [row for key, row in entries.items() if key not in used_dispatch]}
    return redact_record(reconcile_operation_relationships(canonical, discovery["edges"], lines))
