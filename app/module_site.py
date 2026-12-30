"""Native Doxygen output for the IBM i business-module contract."""

import json
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from pathlib import PurePosixPath
from xml.etree import ElementTree

from .assembly import Link, esc, highlighted, run_renderer, table
from .calculations import MATERIAL_FIELDS
from .catalog import feature_key
from .config import ROOT
from .completeness import contract_assessment, contract_status
from .discovery import PROGRAMS
from .store import digest, encode


CONTRACT = json.loads((ROOT / "blueprints/golden/business-site.json").read_text(encoding="utf-8"))
UNAVAILABLE = "The approved export and authored findings do not establish this information."


@dataclass
class Page:
    key: str
    title: str
    sections: list = field(default_factory=list)
    children: list = field(default_factory=list)

    def add(self, key, title, content, level=1):
        if content:
            self.sections.append((key, title, content, level))

    @property
    def url(self):
        return "index.html" if self.key == "index" else f"{self.key}.html"


def file_key(path):
    return "member_" + digest(path.encode())[:24]


def source_key(path):
    return "source_" + digest(path.encode())[:24]


def list_items(items):
    rendered = [item.html() if isinstance(item, Link) else esc(item) for item in items]
    return "<ul>\n" + "".join(f"<li>{item}</li>\n" for item in rendered) + "</ul>\n" if rendered else ""


def rows(headers, values):
    values = list(values)
    return table(headers, values) if values else ""


def paragraph(text):
    return f"<p>{esc(text)}</p>"


def complete_journey(journey):
    return all(journey.get(key) for key in ("entry", "rule", "processing_block", "program", "source")) and all(
        journey.get(key) for key, required in journey["requirements"].items() if required)


class BusinessSite:
    def __init__(self, document, members, sources, graphs, render_graphs, *, snapshot=None):
        self.doc = document
        self.members = members
        self.sources = sources
        self.graphs = graphs
        self.render_graphs = render_graphs
        self.snapshot = snapshot
        self.pages = {}
        self.claims = {row["id"]: row for section in document["sections"] for row in section["claims"]}
        self.traces = {row["claim_id"]: row["evidence"] for row in document["traceability"]}
        self.by_section = defaultdict(list)
        self.edges = defaultdict(list)
        self.incoming = defaultdict(list)
        self.layouts = defaultdict(list)
        self.access = defaultdict(list)
        self.modules = []
        self.module_diagrams = {}
        self.journeys = []
        self.journey_pairs = set()
        self.journey_scopes = []
        self.operation_links = {}
        self.operation_records = {}
        self.associated_owners = defaultdict(list)
        for link in document["feature_associations"]:
            self.associated_owners[link["rule"]].append(link)
        self.operations_by_module = defaultdict(list)
        for edge in document["edges"]:
            self.edges[edge["path"]].append(edge)
            if edge.get("resolved"):
                self.incoming[edge["resolved"]].append(edge)
        for row in self.claims.values():
            if row.get("origin") != "dependency index" and row["section"] != "inventory":
                self.by_section[row["section"]].append(row)
        for row in document["record_layouts"]:
            self.layouts[row["path"]].append(row)
        for row in document["data_access"]:
            self.access[row["program"]].append(row)
        identities = {row["feature"].strip() for row in self.by_section["overview"]
                      if row.get("feature") and row.get("certainty") == "observed"
                      and (row.get("detail") or {}).get("site_topic") == "application_identity"
                      and any(location["role"] in {"direct", "declaration"}
                              for evidence in self.traces[row["id"]] for location in evidence.get("locations", []))}
        self.application_name = next(iter(identities)) if len(identities) == 1 else document["application"]
        self.field_bindings = defaultdict(list)
        self.usage_by_layout = defaultdict(list)
        for row in document["field_usage"]:
            self.field_bindings[row["program"]].append(row)
            self.usage_by_layout[row["layout"]].append(row)
        self.build_targets = defaultdict(list)
        for target in document["developer_maintenance"]["runtime_settings"]:
            if path := target.get("source_path"):
                self.build_targets[path].append(target)
        self.claim_destinations = {}
        self.contracts_assessed = []
        self.taxonomy = {}
        self.canonical = document.get("canonical_operations")
        self.canonical_by_module = defaultdict(list)
        self.canonical_note_owner = {}
        self.functional_workflows = document.get("functional_workflows", [])
        from .workflow_prerequisites import effective_narratives, publication

        self.workflow_projection = document.get("workflow_prerequisites", {"preconditions": {}, "shared": {}, "invocation": {}})
        self.workflow_narratives = effective_narratives(document.get("workflow_narratives", {}), self.workflow_projection)
        self.workflow_publication = {row["id"]: publication(row, self.workflow_narratives.get(row["id"]), self.workflow_projection)
                                     for row in self.functional_workflows}
        self.workflow_narratives = {ident: {**note, "prerequisites": self.workflow_publication[ident]["preconditions"]}
                                    for ident, note in self.workflow_narratives.items()}
        self.workflows_by_id = {row["id"]: row for row in self.functional_workflows}
        self.workflows_by_operation = defaultdict(list)
        for row in self.functional_workflows:
            self.workflows_by_operation[row["operation"]].append(row)
        self.supporting_definitions = defaultdict(list)
        for definition in (self.canonical or {}).get("supporting_definitions", []):
            path = definition["path"]
            self.supporting_definitions[path].append({**definition, "reference": f'{file_key(path)}.html#{definition["id"]}',
                                                      "source": f'{source_key(path)}.html#L{definition["start"]}'})
        self.operation_aliases = []
        self.calculation_sites = defaultdict(list)
        self.calculation_notes = defaultdict(list)
        self.calculation_owners = defaultdict(set)
        canonical = {feature_key(row.get("feature")) for row in self.by_section["overview"]
                     if (row.get("detail") or {}).get("site_topic") == "module_taxonomy"}
        for entry in document.get("calculation_sites", []):
            self.calculation_sites[entry["path"]].append(entry)
        for note in document.get("calculation_documentation", []):
            self.calculation_notes[note["path"]].append(note)
            owner = feature_key(note.get("feature"))
            if owner and owner in canonical:
                self.calculation_owners[note["path"]].add(owner)

    def page(self, key, title, parent=None):
        page = Page(key, title)
        self.pages[key] = page
        if parent:
            parent.children.append(page)
        return page

    def member(self, path):
        if path in self.members:
            return Link(f"{file_key(path)}.html", self.members[path]["member"])
        return path or "Unresolved"

    def cite(self, path, line):
        if line in self.sources.get(path, {}):
            return Link(f"{source_key(path)}.html#L{line}", f"{path}:{line}")
        return self.member(path)

    def picture(self, name, title, description=None):
        if name in self.graphs or name in self.module_diagrams and self.render_graphs:
            return (f'<figure><iframe class="ibmi-diagram" sandbox="allow-top-navigation-by-user-activation" '
                    f'loading="lazy" src="{esc(name)}.svg" title="{esc(title)}"></iframe>'
                    f'<figcaption>{esc(description or title)} · <a href="{esc(name)}.svg">Open diagram</a></figcaption></figure>')
        if name in self.module_diagrams:
            return f'<p><a href="{esc(name)}.dot">{esc(title)} (Graphviz source)</a></p>'
        return ""

    def findings(self, claims, page=None, *, narrative=False):
        parts = []
        for row in claims:
            ident = row["id"]
            title = row.get("heading") or row["text"][:100]
            if ident in self.claim_destinations:
                destination = self.claim_destinations[ident]
                parts.append('<p>' + Link(destination, title).html() + '</p>')
                continue
            if page:
                self.claim_destinations[ident] = f"{page.url}#finding-{ident}"
            detail = row.get("detail") or {}
            links = []
            for ref in self.traces[ident]:
                locations = ref.get("locations", [])
                points = {(point["start"], point["role"]) for point in locations} or {(ref["start"], "context")}
                for point, role in sorted(points):
                    item = self.cite(ref["path"], point)
                    links.append(f'{esc(role.capitalize())} · ' + (item.html() if isinstance(item, Link) else esc(item)))
            content = [paragraph(row["text"])]
            if qualification := row.get("evidence_qualification"):
                content.insert(0, "<p><strong>Evidence review</strong> " + esc(qualification) + "</p>")
            elif row.get("certainty") in {"inferred", "unresolved"}:
                content.insert(0, f'<p><strong>{esc(row["certainty"].capitalize())}</strong></p>')
            if detail.get("purpose") and detail["purpose"] != row["text"]:
                content.append(paragraph(detail["purpose"]))
            if detail.get("trigger"):
                content.append("<p><strong>Trigger</strong> " + esc(detail["trigger"]) + "</p>")
            for key, label in (("formula", "Formula"), ("precision_rounding", "Precision and rounding"),
                               ("transaction_boundary", "Transaction boundary")):
                if detail.get(key):
                    content.append(f"<p><strong>{label}</strong> {esc(detail[key])}</p>")
            for key, label in (("preconditions", "Preconditions"), ("inputs", "Inputs"), ("steps", "Processing steps"),
                               ("outputs", "Outcomes"), ("exceptions", "Exceptions"), ("affected_data", "Affected data"),
                               ("lineage", "Data movement"), ("diagnostics", "Diagnostic checks"),
                               ("recovery", "Recovery"), ("maintenance_impact", "Maintenance impact"),
                               ("limitations", "Evidence limits")):
                if detail.get(key) and (not narrative or key in {"steps", "limitations"}):
                    listing = list_items(detail[key])
                    if key == "steps":
                        listing = "<ol>" + listing.removeprefix("<ul>\n").removesuffix("</ul>\n") + "</ol>"
                    content.append(f"<p><strong>{label}</strong></p>" + listing)
            for key in ("branches", "transitions"):
                if detail.get(key):
                    content.append(rows(["Condition", "Action", "Outcome"],
                                        ([x["condition"], x["action"], x.get("outcome")] for x in detail[key])))
            anchor = f' id="finding-{esc(ident)}"' if page else ""
            parts.append(f'<article{anchor}><h4>{esc(title)}</h4>\n{"\n".join(content)}\n'
                         f'<p class="source-citations">Source evidence {" · ".join(dict.fromkeys(links))}</p></article>\n')
        return "".join(parts)

    def add_modules(self, parent):
        if self.canonical:
            self.add_canonical_modules(parent)
            return
        candidates = {}
        aliases = defaultdict(set)
        identifiers = {feature_key(row["member"]) for row in self.members.values()}
        build_sources = {row["path"] for row in self.doc["maintenance"]["runbook"]
                         if row["area"] == "Build and deployment"}
        for feature in self.doc["features"]:
            if feature["kind"] != "business" or feature["name"] == "Functionality unresolved":
                continue
            candidates[feature_key(feature["name"])] = {"name": feature["name"], "domain": feature.get("domain"),
                                                        "ids": feature["units"] + feature["rules"],
                                                        "has_program": bool(feature["units"])}
        for row in self.by_section["overview"]:
            detail = row.get("detail") or {}
            if detail.get("capability_type") == "business" and (key := feature_key(row.get("feature"))):
                refs = self.traces[row["id"]]
                direct_paths = {ref["path"] for ref in refs if any(
                    loc["role"] == "direct" for loc in ref.get("locations", ()))}
                if detail.get("kind") == "technical processing" and direct_paths and direct_paths <= build_sources:
                    continue
                if detail.get("site_topic") == "module_taxonomy" and detail.get("kind") == "technical processing":
                    continue
                label = row["feature"]
                identifier = key
                if key in identifiers and row.get("heading"):
                    label = re.sub(r"\s*\(([^()]*)\)\s*$", lambda match:
                                   "" if feature_key(match[1]) in identifiers else match[0], row["heading"]).strip()
                    key = feature_key(label)
                if not key or key in identifiers:
                    continue
                candidate = candidates.setdefault(key, {"name": label, "domain": detail.get("domain"), "ids": []})
                candidate["ids"].append(row["id"])
                if detail.get("site_topic") == "module_taxonomy":
                    if any(self.members[path]["kind"] in PROGRAMS for path in direct_paths):
                        self.taxonomy[key] = row
                    for alias in {identifier, *(feature_key(value) for value in detail.get("equivalent_feature_labels", []))} - {key}:
                        aliases[alias].add(key)

        def members(ids):
            return {ref["path"] for ident in ids for ref in self.traces[ident] if self.members[ref["path"]]["kind"] in PROGRAMS}

        labels = {key: key for key in candidates}
        canonical_labels = {target for values in aliases.values() for target in values}
        for alias, targets in sorted(aliases.items()):
            if alias in candidates and len(targets) == 1:
                owner, = targets
                if owner != alias and alias not in canonical_labels and (
                        members(candidates[alias]["ids"]) & members(candidates[owner]["ids"])):
                    labels[alias] = owner
                    candidates[owner]["ids"].extend(candidates[alias]["ids"])
        for key, feature in sorted(candidates.items()):
            if (labels[key] != key or key in identifiers or self.taxonomy and key not in self.taxonomy
                    or not self.taxonomy and not feature.get("has_program")):
                continue
            ids = feature["ids"]
            ids += [row["id"] for row in self.claims.values() if labels.get(feature_key(row.get("feature"))) == key
                    and row.get("origin") != "dependency index"]
            findings = [self.claims[ident] for ident in dict.fromkeys(ids)]
            programs = {ref["path"] for row in findings for ref in self.traces[row["id"]]
                        if self.members[ref["path"]]["kind"] in PROGRAMS and
                        (not ref.get("locations") or any(loc["role"] == "direct" for loc in ref["locations"]))}
            if not programs:
                continue
            number = len(self.modules) + 3
            node = self.page("module_" + digest(key.encode())[:24], f"{number}. {feature['name']}", parent)
            supporting = {edge["resolved"] for path in programs for edge in self.edges[path]
                          if edge["category"] in {"program call", "program invocation"}
                          and edge.get("resolved") in self.members
                          and self.members[edge["resolved"]]["kind"] in PROGRAMS} - programs
            self.modules.append({"id": node.key, "name": feature["name"], "page": node.url, "programs": sorted(programs),
                                 "number": number, "claims": list(dict.fromkeys(ids)), "domain": feature.get("domain"),
                                 "called_export_candidates": sorted(supporting),
                                 "classification": "application synthesis" if key in self.taxonomy else "candidate"})
            self.module_page(node, findings, programs)

    def add_canonical_modules(self, parent):
        ledger = {row["path"]: row["functional_blocks"] for row in self.doc.get("source_coverage_ledger", [])}
        for raw in self.canonical["operations"]:
            record = {**raw, "ownership_evidence": [dict(block) for block in raw["ownership_evidence"]]}
            record["location"] = f'{record["module_id"]}.html#{record["id"]}'
            record["findings"] = []
            for block in record["ownership_evidence"]:
                block["finding_ids"] = []
                block["functional_blocks"] = [row["id"] for row in ledger.get(block["path"], [])
                    if any(first <= block["end"] and block["start"] <= last for first, last in row["source_ranges"])]
                block["source"] = f'{source_key(block["path"])}.html#L{block["start"]}'
                for claim in self.claims.values():
                    if claim.get("origin") == "dependency index" or claim["section"] == "overview":
                        continue
                    if any(ref["path"] == block["path"] and any(
                            loc["role"] == "direct" and loc["start"] <= block["end"] and block["start"] <= loc["end"]
                            for loc in ref.get("locations", [])) for ref in self.traces[claim["id"]]):
                        block["finding_ids"].append(claim["id"])
                record["findings"].extend(block["finding_ids"])
            record["findings"] = list(dict.fromkeys(record["findings"]))
            record["contextual_findings"] = [claim["id"] for claim in self.claims.values()
                if claim["id"] not in record["findings"] and claim["section"] in {"programs", "rules", "interfaces", "batch"}
                and claim.get("origin") != "dependency index" and any(
                    ref["path"] == block["path"] and ref["verification"] == "verified snapshot"
                    and ref["start"] <= block["end"] and block["start"] <= ref["end"]
                    for ref in self.traces[claim["id"]] for block in record["ownership_evidence"])]
            record["rules"] = [ident for ident in record["findings"] if self.claims[ident]["section"] == "rules"]
            record["workflows"] = [ident for ident in record["findings"] if
                                   (self.claims[ident].get("detail") or {}).get("site_topic") == "workflow"]
            record["interfaces"] = [ident for ident in record["findings"] if self.claims[ident]["section"] == "interfaces"]
            record["data"] = sorted({item["target_path"] for block in record["ownership_evidence"]
                                     for item in self.access[block["path"]] if item.get("target_path")
                                     and block["start"] <= item["line"] <= block["end"]})
            record["calculations"] = []
            record["workflow_ids"] = [row["id"] for row in self.workflows_by_operation[record["id"]]]
            record["maintenance_journeys"] = []
            record["troubleshooting"] = [row["id"] for row in self.doc["developer_maintenance"]["troubleshooting"]
                if any(row["path"] == block["path"] and block["start"] <= row["result_line"] <= block["end"]
                       for block in record["ownership_evidence"])]
            self.canonical_by_module[record["module_id"]].append(record)
            self.operation_records[record["location"]] = record

        # Prefer a unique matching source block. A shared dependency never supplies primary calculation ownership.
        for path, notes in self.calculation_notes.items():
            candidates = [op for op in self.operation_records.values() if path in op["implementing_source_members"]]
            for note in notes:
                lines = {site["line"] for site in self.calculation_sites[path] if site["id"] in note["sites"]}
                owners = [op for op in candidates if any(block["path"] == path
                    and any(block["start"] <= line <= block["end"] for line in lines) for block in op["ownership_evidence"])]
                if not owners and not candidates:
                    owners = [op for op in self.operation_records.values() if any(rel["path"] == path
                              and rel["role"] == "calculation dependency" for rel in
                              [*op["relationships"], *op.get("program_dependencies", [])])]
                if len(owners) == 1:
                    owner, = owners
                    self.canonical_note_owner[note["id"]] = owner["module_id"]
                    owner["calculations"].append(note["id"])

        for module in sorted(self.canonical["modules"], key=lambda row: row["name"].casefold()):
            records = self.canonical_by_module[module["id"]]
            ids = list(dict.fromkeys(ident for row in records for ident in [*row["findings"], *row["contextual_findings"]]))
            programs = {path for row in records for path in row["implementing_source_members"]}
            supporting = {link["path"] for row in records for link in
                          [*row["relationships"], *row.get("program_dependencies", [])]} - programs
            number = len(self.modules) + 3
            node = self.page(module["id"], f'{number}. {module["name"]}', parent)
            self.modules.append({**module, "page": node.url, "programs": sorted(programs), "number": number,
                                 "claims": ids, "called_export_candidates": sorted(supporting),
                                 "classification": "canonical application synthesis"})
            self.module_page(node, [self.claims[ident] for ident in ids], programs)

    def canonical_operations_content(self, node):
        content = []
        for record in self.canonical_by_module[node.key]:
            self.operations_by_module[node.key].append(record)
            findings = [self.claims[ident] for ident in record["findings"]]
            for claim in findings:
                self.operation_links.setdefault((node.key, claim["id"]), Link(record["location"], record["title"]))
            self.assess(node, record["id"], record["title"], record["id"], findings, True)
            content.extend([f'<h4 id="{record["id"]}">{esc(record["title"])}</h4>', paragraph(record["purpose"][0]),
                rows(["Trigger", "Business outcome"], [[record["triggers"][0], record["outcome"]]]),
                self.workflow_links(self.workflows_by_operation[record["id"]]),
                rows(["Primary implementation", "Processing responsibility", "First source line", "Last source line"],
                    ([self.member(row["path"]), row["basis"], self.cite(row["path"], row["start"]),
                                                                            self.cite(row["path"], row["end"])]
                     for row in record["ownership_evidence"])),
                rows(["Dispatch condition", "Entry point", "Source"],
                    ([row["condition"], self.member(row["caller"]), self.cite(row["caller"], row["line"])]
                     for row in record["dispatch"])),
                rows(["Supporting component", "Relationship", "Evidence scope", "Executable source"],
                    ([self.member(row["path"]), row["role"], row.get("scope"), self.cite(row["caller"], row["line"])]
                     for row in record["relationships"])),
                rows(["Program dependency", "Relationship", "Qualification"],
                    ([self.member(row["path"]), row["role"], row["qualification"]]
                     for row in record.get("program_dependencies", []))),
                rows(["Interface component", "Declaration source"],
                    ([self.member(row["path"]), self.cite(declaration["path"], declaration["line"])]
                     for row in record.get("program_dependencies", []) for declaration in row["declarations"])),
                list_items(Link(f'{file_key(path)}.html#{file_key(path)}_calculations',
                                f'{self.members[path]["member"]} calculation reference')
                           for path in sorted({rel["path"] for rel in [*record["relationships"], *record.get("program_dependencies", [])]
                                               if self.calculation_notes[rel["path"]]})),
                self.findings(findings, node)])
        return "".join(content)

    def module_page(self, node, claims, programs):
        prefix = node.key
        by_topic = defaultdict(list)
        routing = {"programs": "functionalities", "rules": "validation", "batch": "workflow", "interfaces": "exchange",
                   "structures": "records", "database": "database", "screens": "user_actions", "security": "operations",
                   "architecture": "architecture", "dependencies": "dependencies", "risks": "errors", "overview": "summary"}
        allowed = {key for group in ("functional", "technical") for key, _ in CONTRACT[group]}
        for row in claims:
            topic = (row.get("detail") or {}).get("site_topic")
            selected = topic if topic in allowed else routing.get(row["section"], "summary")
            by_topic[selected].append(row)
            if (row.get("detail") or {}).get("formula") and selected != "calculations":
                by_topic["calculations"].append(row)
        edges = [edge for path in sorted(programs) for edge in self.edges[path]]
        accesses = [row for path in sorted(programs) for row in self.access[path]]
        related = set(programs) | {edge["resolved"] for edge in edges if edge.get("resolved")}
        layouts = [layout for path in sorted(related) for layout in self.layouts[path]]
        invokes = [row for row in edges if row["category"] in {"program call", "program invocation"}]
        display = [row for row in accesses if row["operation"] == "display"]
        jobs = [row for row in self.doc["developer_maintenance"]["batch_flows"] if row["path"] in programs]
        branches = [row for row in self.doc["developer_maintenance"]["troubleshooting"] if row["path"] in programs]
        diagrams = {"architecture": [edge for edge in edges if edge["category"] in {"program call", "program invocation", "file declaration", "copybook"}],
                    "dependencies": edges, "navigation_diagram": [*invokes, *({"path": row["program"], "resolved": row["target_path"],
                            "target": row["target"], "category": "display operation"} for row in display)],
                    "database_diagram": [{"path": row["program"], "resolved": row["target_path"], "target": row["target"],
                                           "category": row["operation"]} for row in accesses if row["operation"] != "display"]}
        diagrams["data_flow"] = [
            {"path": row["target_path"] or row["target"], "resolved": row["program"], "category": row["operation"]}
            if row["operation"] in {"read", "select", "SQL read"} else
            {"path": row["program"], "resolved": row["target_path"], "target": row["target"], "category": row["operation"]}
            for row in accesses if row["operation"] != "display"]
        generated = {}
        graph_assets = {}
        for key, edges_for_graph in diagrams.items():
            if edges_for_graph:
                raw = self.graph(edges_for_graph)
                graph = graph_assets.setdefault(raw, f"{prefix}_{key}")
                self.module_diagrams[graph] = raw
                generated[key] = graph
        fields = [item for item in layouts if item["kind"] == "Display file"]
        data = {
            "programs": self.object_list(programs), "records": self.record_listing(layouts),
            "workflow": rows(["Wrapper", "Order in source", "Target", "Evidence"],
                ([self.member(row["path"]), index, self.member(step["target"]), self.cite(row["path"], step["line"])]
                 for row in jobs for index, step in enumerate(row["steps"], 1))),
            "invocations": self.edge_list(invokes), "navigation": self.edge_list(diagrams["navigation_diagram"]),
            "database": self.access_table(accesses), "data_flow": self.field_table(
                entry for path in sorted(programs) for entry in self.field_bindings[path]),
            "errors": rows(["Outcome", "Branch", "Member", "Diagnostic checks", "Recovery notes", "Source"],
                ([row["code"], row["condition"], self.member(row["path"]), " · ".join(row["guidance"]["diagnostics"]),
                  " · ".join(row["guidance"]["recovery"]), self.cite(row["path"], row["result_line"])] for row in branches)),
            "routines": self.contracts(programs),
            "operations_catalogue": self.operations(node, claims),
        }
        data["exchange"] = data["data_flow"]
        printers = {item["path"] for item in layouts if item["kind"] == "Printer file"}
        print_writes = [row for row in accesses if row.get("target_path") in printers and row["operation"] == "print"]
        report_programs = {row["program"] for row in print_writes}
        data["reporting"] = rows(["Implementing program", "Output record", "Printer file", "Direct source"],
            ([self.member(row["program"]), row["target"], self.member(row["target_path"]),
              self.cite(row["program"], row["line"])] for row in print_writes))
        if print_writes:
            data["reporting"] += paragraph("The export identifies these output record writes. Confirm job schedules and spool settings on IBM i.")
            steps = {}
            for path in sorted(report_programs):
                outputs = {row["target_path"] for row in print_writes if row["program"] == path}
                report_fields = {column["name"].casefold() for layout in layouts if layout["path"] in outputs
                                 for column in layout["fields"]}
                for access in self.access[path]:
                    if access["operation"] in {"position", "read", "print"}:
                        statement = self.sources.get(path, {}).get(access["line"], access["statement"])
                        steps[path, access["line"]] = (statement.strip(), self.member(access["target_path"] or access["target"]))
                for line, statement in self.sources.get(path, {}).items():
                    if re.match(r"^\s*(?:DOW|DOU|ENDDO|FOR|ENDFOR|RETURN)\b", statement, re.I):
                        steps.setdefault((path, line), (statement.strip(), None))
                    assignments = re.findall(r"(?:^|;)\s*(\w+)\s*=(?!=)", statement)
                    if any(field.casefold() in report_fields for field in assignments):
                        steps.setdefault((path, line), (statement.strip(), None))
            data["reporting"] += rows(["Implementing program", "Source statement in member order", "Object", "Direct source"],
                ([self.member(path), statement, target, self.cite(path, line)]
                 for (path, line), (statement, target) in sorted(steps.items())))
            data["reporting"] += self.record_listing([layout for layout in layouts if layout["path"] in printers])
        owner = feature_key(self.modules[-1]["name"])
        calculation_programs = {path for path in programs if not self.calculation_owners[path]
                                or owner in self.calculation_owners[path]}
        module_notes = [note for path in sorted(calculation_programs) for note in self.calculation_notes[path]
                        if not self.calculation_owners[path] or feature_key(note.get("feature")) == owner]
        calculation_ids = None
        if self.canonical:
            module_notes = [note for notes in self.calculation_notes.values() for note in notes
                            if self.canonical_note_owner.get(note["id"]) == node.key]
            calculation_programs = set(programs)
            excluded = {site for notes in self.calculation_notes.values() for note in notes
                        if self.canonical_note_owner.get(note["id"]) not in {None, node.key} for site in note["sites"]}
            calculation_ids = {site["id"] for path in programs for site in self.calculation_sites[path]} - excluded
            calculation_ids.update(site for note in module_notes for site in note["sites"])
        data["calculations"] = self.calculation_content(calculation_programs, module_notes, calculation_ids)
        program_models = self.doc["developer_maintenance"]["programs"]
        data["operations"] = rows(["Program", "Observed counter update", "Exact source"],
            ([self.member(path), counter.get("statement") or counter.get("counter") or counter.get("name"),
              self.cite(path, counter["line"])]
             for path in sorted(programs) for counter in program_models.get(path, {}).get("counter_sites", [])))
        data["database"] += rows(["Program", "Source-observed transaction statement", "Exact source"],
            ([self.member(path), site["operation"], self.cite(path, site["line"])]
             for path in sorted(programs) for site in program_models.get(path, {}).get("transaction_sites", [])))
        if fields or display:
            screen_keys = [(frame, key) for frame in self.doc["screen_formats"] if frame["path"] in related
                           for key in frame["keys"]]
            data["user_actions"] = "<h4>Screen Fields</h4>" + self.record_listing(fields) + rows(
                ["Record format", "Field", "Type", "Usage", "Evidence"],
                ([row["name"], col["name"], col.get("type"), col.get("direction") or col.get("attributes"),
                  self.cite(row["path"], col["line"])] for row in fields for col in row["fields"])) + rows(
                ["Function key", "Indicator", "Screen format", "Declaration"],
                ([key["command"], key["indicator"], frame["format"], self.cite(frame["path"], key["line"])]
                 for frame, key in screen_keys)) + rows(["Program", "Display operation", "Evidence"],
                 ([self.member(row["program"]), row["target"], self.cite(row["program"], row["line"])] for row in display))
        number = self.modules[-1]["number"]
        module_claims = [row for row in claims if (row.get("detail") or {}).get("site_topic") in {"module_taxonomy", "module_overview"}]
        by_topic["summary"] = [row for row in by_topic["summary"] if row not in module_claims]
        module_intro = paragraph(self.modules[-1].get("purpose", "")) + self.findings(module_claims, node) + self.object_list(programs)
        if supporting := self.modules[-1]["called_export_candidates"]:
            module_intro += paragraph("Additional source members matched by calls from the implementing programs.")
            module_intro += self.object_list(supporting)
        self.assess(node, "module_overview", "Module Overview", prefix + "_overview", module_claims, bool(programs))
        node.add(prefix + "_overview", f"{number}.1 Module Overview", module_intro)
        for group_index, (group, heading) in enumerate((("functional", "Functional Documentation"),
                                                         ("technical", "Technical Documentation")), 2):
            node.add(prefix + "_" + group, f"{number}.{group_index} {heading}", paragraph(heading + " for the implementing members."))
            shown = 0
            for topic, title in CONTRACT[group]:
                anchor = prefix + "_" + topic
                if topic == "workflow":
                    workflows = [flow for flow in self.functional_workflows if flow["module"] == node.key]
                    if workflows:
                        data[topic] = paragraph("Each entry identifies the trigger and source-backed path for one operation.") + self.workflow_links(workflows)
                        prerequisites = {(row["target_path"], row["caller_path"], row["caller_line"])
                                         for flow in workflows for row in flow["prerequisites"]}
                        data[topic] += rows(["Shared prerequisite", "Executable source"],
                                            ([self.member(path), self.cite(caller, line)] for path, caller, line in sorted(prerequisites)))
                diagram = self.picture(generated[topic], title, self.diagram_explanation(topic)) if topic in generated else ""
                signals = {
                    "architecture_explanation": ["source relationships"] if edges else [],
                    "dependency_explanation": ["resolved or unresolved source relationships"] if edges else [],
                    "database": ["source database access"] if accesses and any(row["operation"] != "display" for row in accesses) else [],
                    "invocations": ["source invocations"] if invokes else [],
                    "exchange": ["source field bindings"] if data["exchange"] else [],
                    "operations": ["batch wrapper steps"] if jobs else [],
                    "reporting": ["printer file output"] if print_writes else [],
                    "errors": ["source outcome branches"] if branches else [],
                }
                if topic == "calculations":
                    self.assess_calculations(node, title, anchor, calculation_programs, module_notes,
                                             by_topic[topic], bool(data["calculations"]), calculation_ids)
                    content = data["calculations"] + (self.findings(by_topic[topic], node) if not self.canonical else "")
                else:
                    self.assess(node, topic, title, anchor, by_topic[topic], bool(data.get(topic) or diagram),
                                signals=signals.get(topic, ()))
                    if topic == "workflow" and workflows:
                        self.assess_workflow_graphs(workflows)
                    content = ("" if topic == "workflow" and self.functional_workflows else self.findings(by_topic[topic], node)) + data.get(topic, "") + diagram
                if content:
                    shown += 1
                    node.add(anchor, f"{number}.{group_index}.{shown} {title}", content, level=2)
        ids = {row["id"] for row in claims}
        self.journey_scopes.append((node, ids))

    @staticmethod
    def diagram_explanation(topic):
        return {
            "architecture": "Source-observed component relationships. Runtime bindings require confirmation.",
            "dependencies": "Edges distinguish the discovered relationship types. Unresolved names have no reference link.",
            "data_flow": "Named reads point into the program and writes point out to the destination object. Field transformations are documented separately.",
            "database_diagram": "Program-to-object access. Edges do not establish database constraints or transaction ownership.",
            "navigation_diagram": "Observed calls and display operations. Interactive sequencing and user choices are described in the source-cited workflow.",
        }.get(topic)

    def workflow_links(self, workflows):
        return rows(["Functional workflow", "Implementing entry", "Trigger", "Evidence qualification"],
                    ([Link(f'{row["id"]}.html', row["title"]), self.member(row["path"]),
                      self.workflow_narratives.get(row["id"], {}).get("trigger") or " · ".join(row["triggers"]),
                      row["status"]] for row in workflows))

    def workflow_narrative_sections(self, page, workflow, narrative):
        from .workflow_narratives import numbered_steps

        steps = {row["id"]: row for row in workflow["graph"]["nodes"]}
        numbers = {row["id"]: index for index, row in numbered_steps(workflow).items()}

        def references(item):
            related = [self.cite(ref["path"], ref["line"]) for ref in item.get("caller_sources", [])]
            used = set()
            for ident in item["steps"]:
                step = steps[ident]
                source = step["source"]
                related.append(Link(f"{page.url}#{ident}", f'Step {numbers[ident]} · {step["label"]}'))
                for line in {source["line"], source["end"]} - used:
                    related.append(self.cite(source["path"], line))
                    used.add(line)
            return "<details><summary>Workflow steps and source evidence</summary>" + list_items(related) + "</details>"

        if narrative["prerequisites"]:
            page.add(workflow["id"] + "_preconditions", "Preconditions", "".join(
                self.workflow_evidence(item, prefix=f'{item["owner"].capitalize()} · ') + references(item)
                for item in narrative["prerequisites"]))
        stages = []
        for number, stage in enumerate(narrative["stages"], 1):
            stages.extend([f'<h4>{number}. {esc(stage["title"])}</h4>',
                           paragraph(stage["entry"]), paragraph(stage["text"]), paragraph(stage["outcome"]), references(stage)])
        page.add(workflow["id"] + "_functional", "Functional Processing Workflow", "".join(stages))
        return references

    def workflow_evidence(self, item, prefix=""):
        links = [Link(item[key], label) for key, label in
                 (("orchestration", "Caller workflow and dispatch checks"), ("authorization", "Authorize Action workflow and rules"))
                 if item.get(key)]
        links.extend(self.cite(ref["path"], ref["line"]) for ref in item.get("sources", []))
        return f'<p id="{esc(item["id"])}">{esc(prefix + item["text"])}</p>' + list_items(links)

    def assess_workflow_graphs(self, workflows):
        assessment = self.contracts_assessed[-1]
        complete = all(row["status"] == "evidence qualified" and row["graph"] for row in workflows)
        status = "evidence qualified" if complete else "incomplete"
        sources = ["source-derived workflow transitions"]
        assessment.update(status=status, applicability="evidenced",
                          assessment=contract_assessment(status, "evidenced", present=complete, structural=True,
                                                         signals=sources, direct=complete),
                          validation="source-derived control flow", evidence_availability="direct" if complete else "partial",
                          source_signals=sources,
                          limitation="Workflow source controls and coordinates were checked; runtime behavior is unverified."
                          if complete else "One or more applicable workflows have a source-evidence limitation.",
                          missing_detail=[] if complete else [row["id"] for row in workflows if not row["graph"]],
                          workflow_ids=[row["id"] for row in workflows])

    def workflow_diagrams(self, workflow, ordered):
        from .assembly import dot_source

        shapes = {"decision": ("diamond", "#fff4d8"), "loop": ("diamond", "#e9e6ff"),
                  "start": ("oval", "#dbf3e5"), "end": ("oval", "#e8eef0"), "return": ("oval", "#e8eef0"),
                  "failure": ("box", "#ffe7e3"), "rollback": ("box", "#ffe7e3"), "commit": ("box", "#dbf3e5"),
                  "invocation": ("component", "#e5edf8")}
        nodes = {row["id"]: row for row in ordered}
        diagrams = []
        for offset in range(0, len(ordered), 24):
            local = {row["id"] for row in ordered[offset:offset + 24]}
            edges = [edge for edge in workflow["graph"]["transitions"] if edge["source"] in local or edge["target"] in local]
            involved = local | {key for edge in edges for key in (edge["source"], edge["target"])}
            displayed = []
            for ident in sorted(involved):
                node = nodes[ident]
                source = node["source"]
                shape, color = shapes.get(node["type"], ("box", "#e8f5fb"))
                label = node["label"]
                if source:
                    label = f'{source["line"]} · {label}'
                displayed.append({"id": ident, "member": label if ident in local else f"Linked step · {label}",
                                  "path": node["statement"] or node["label"], "library": "", "kind": "",
                                  "url": f'{workflow["id"]}.html#{ident}', "shape": shape, "fillcolor": color})
            graph = {"nodes": displayed, "connections": [{"source": edge["source"], "target": edge["target"],
                "type": edge["label"] or (edge["type"] if edge["type"] != "sequential" else "")} for edge in edges]}
            name = f'{workflow["id"]}_{offset // 24 + 1}'
            self.module_diagrams[name] = dot_source(graph).encode()
            diagrams.append(name)
        return diagrams

    def add_functional_workflows(self, parent):
        from .workflow_narratives import numbered_steps

        if not self.functional_workflows:
            return
        index = self.page("functional_workflows", "Functional Workflows", parent)
        index.add("shared_workflows", "Application entry and shared processing", self.workflow_links(self.workflows_by_operation[None]))
        index.add("operation_workflows", "Business operation paths", self.workflow_links(
            [row for row in self.functional_workflows if row["operation"]]))
        index.add("workflow_coverage", "Workflow coverage", list_items([Link("workflow-contracts.json", "Workflow contracts and evidence")]))
        operation_links = {row["id"]: row["location"] for row in self.operation_records.values()}
        for workflow in self.functional_workflows:
            node = self.page(workflow["id"], workflow["title"], index)
            narrative = self.workflow_narratives.get(workflow["id"])
            publication = self.workflow_publication[workflow["id"]]
            overview = paragraph(workflow["purpose"]) + list_items([self.member(workflow["path"]),
                *([Link(operation_links[workflow["operation"]], "Canonical business operation")] if workflow["operation"] else [])])
            if context := publication["invocation_context"]:
                submitter = context["submission"]["workflow"]
                overview += self.workflow_evidence({"id": workflow["id"] + "_invocation", "text": context["text"],
                    "sources": [ref for key in ("direct", "submission", "scheduler") for ref in context[key]["sources"]]})
                overview += list_items([Link(f"{submitter}.html", self.workflows_by_id[submitter]["title"])])
            elif narrative:
                overview += rows(["Entry trigger"], [[narrative["trigger"]]])
            else:
                overview += rows(["Entry trigger", "Business outcome"], [[" · ".join(workflow["triggers"]), workflow["outcome"] or "See source-supported exits"]])
            if not publication["preconditions"]:
                overview += rows(["Prerequisite", "Shared processing source"], ([self.member(row["target_path"]),
                                                                                     self.cite(row["caller_path"], row["caller_line"])]
                                 for row in workflow["prerequisites"]))
            overview += list_items(workflow["limitations"])
            node.add(workflow["id"] + "_entry", "Entry and outcome", overview)
            for definition in publication["shared_preconditions"]:
                node.add(definition["id"] + "_section", "Shared caller checks",
                         self.workflow_evidence(definition))
            graph = workflow["graph"]
            if not graph:
                continue
            evidence_links = self.workflow_narrative_sections(node, workflow, narrative) if narrative else None
            related = [self.finding_link(ident) for ident in workflow["findings"]]
            path = workflow["path"]
            if workflow.get("calculation_sites"):
                related.append(Link(f'{file_key(path)}.html#{file_key(path)}_calculations', "Calculation documentation"))
            ordered = sorted(graph["nodes"], key=lambda row: (row["source"]["line"] if row["source"] else
                -1 if row["type"] == "start" else float("inf"), row["ordinal"] or 0, row["id"]))
            numbers = {row["id"]: index for index, row in numbered_steps(workflow).items()}
            for i, name in enumerate(self.workflow_diagrams(workflow, ordered), 1):
                node.add(name + "_diagram", f"Execution path diagram {i}" if len(ordered) > 24 else "Execution path diagram",
                         self.picture(name, "Source-backed control flow"))
            local, caller = workflow["transaction"]["local"], workflow["transaction"]["caller"]
            if local or caller or (narrative and narrative["transactions"]):
                explanation = "".join(paragraph(item["text"]) + evidence_links(item)
                                      for item in narrative["transactions"]) if narrative else ""
                node.add(workflow["id"] + "_transactions", "Transaction control", explanation + rows(["Statement", "Executing member", "Source"],
                    ([row["type"], self.member(row["path"]), self.cite(row["path"], row["line"])] for row in local)) + rows(
                    ["Calling workflow with transaction control", "Dispatch source"],
                    ([Link(f'{row["workflow"]}.html', self.workflows_by_id[row["workflow"]]["title"]), self.cite(row["path"], row["line"])]
                     for row in caller)))
            if narrative:
                node.add(workflow["id"] + "_outcomes", "Success, rejection and alternative outcomes", "".join(
                    paragraph(f'{item["kind"].capitalize()} · {item["text"]}') + evidence_links(item) for item in narrative["outcomes"]))
            node.add(workflow["id"] + "_steps", "Processing steps and source evidence", table(
                ["Step", "Source statement", "Source line", "Data and invoked workflows"],
                ([f'{numbers[row["id"]]}. {row["label"]}' if row["id"] in numbers else row["label"], row["statement"] or "", self.cite(row["source"]["path"], row["source"]["line"])
                  if row["source"] else "Workflow boundary", "; ".join(f'{item["operation"]} {item["target"]}' for item in row.get("data", []))]
                 for row in ordered), [row["id"] for row in ordered])
                + rows(["Invocation source", "Invoked implementation"],
                    ([self.cite(item["caller"], item["line"]), Link(f'{item["workflow"]}.html', self.workflows_by_id[item["workflow"]]["title"])
                      if item["workflow"] else self.member(item["target"])] for row in ordered for item in row.get("invocations", []))))
            labels = {row["id"]: row["label"] for row in ordered}
            node.add(workflow["id"] + "_transitions", "Decisions, transfers and exits", rows(["From", "Outcome", "To"],
                ([Link(f'{node.url}#{edge["source"]}', labels[edge["source"]]), edge["label"] or edge["type"],
                  Link(f'{node.url}#{edge["target"]}', labels[edge["target"]])] for edge in graph["transitions"] if edge["type"] != "sequential")))
            if related:
                node.add(workflow["id"] + "_evidence", "Business rules and accepted implementation findings", list_items(related))

    def operations(self, node, claims):
        if self.canonical:
            return self.canonical_operations_content(node)
        groups = defaultdict(list)
        for row in claims:
            if (operation := (row.get("detail") or {}).get("subfunction")) and row["section"] in {"programs", "rules", "batch", "interfaces"}:
                groups[feature_key(operation)].append(row)
        content = []
        for normalized, findings in sorted(groups.items()):
            label = findings[0]["detail"]["subfunction"]
            key = "operation_" + digest(f"{node.key}/{normalized}".encode())[:24]
            location = f"{node.url}#{key}"
            ownership = {}
            for row in findings:
                detail = row.get("detail") or {}
                if (row["section"] == "programs" and detail.get("steps") or
                        row["section"] == "rules" and any(detail.get(key) for key in ("branches", "formula", "transitions"))):
                    for ref in self.traces[row["id"]]:
                        for loc in ref.get("locations", []):
                            if (loc["role"] == "direct" and ref["verification"] == "verified snapshot"
                                    and self.members[ref["path"]]["kind"] in PROGRAMS):
                                ownership[ref["path"], loc["start"], loc["end"]] = {
                                    "basis": "direct rule implementation" if row["section"] == "rules"
                                    else "direct functional walkthrough", "finding": row["id"],
                                    "role": "implementation candidate"}
                for relationship in self.associated_owners[row["id"]]:
                    for ref in relationship["source"]:
                        if "program" not in ref.get("supports", ["program"]):
                            continue
                        ownership.setdefault((ref["path"], ref["start"], ref["end"]), {
                            "basis": "evidence-backed rule and implementation association",
                            "finding": relationship["program"], "rule": row["id"], "role": "implementation candidate"})
            for coordinate in list(ownership):
                path, first, last = coordinate
                operational = self.doc["developer_maintenance"]["programs"].get(path, {}).get("operational_sites", [])
                if any(site["category"] == "build and deployment" and first <= site["end"] and site["line"] <= last
                       for site in operational):
                    del ownership[coordinate]
            implementing = {path for path, _, _ in ownership}
            supporting = {ref["path"] for row in findings for ref in self.traces[row["id"]]} - implementing
            linked_data = {access["target_path"] for path, first, last in ownership for access in self.access[path]
                           if access["target_path"] and first <= access["line"] <= last}
            workflows = [row["id"] for row in findings if (row.get("detail") or {}).get("site_topic") == "workflow"
                         and (row.get("detail") or {}).get("steps")]
            record = {"id": key, "title": label, "location": location,
                "findings": [row["id"] for row in findings], "implementing_source_members": sorted(implementing),
                "purpose": list(dict.fromkeys(detail["purpose"] for row in findings
                                if (detail := row.get("detail") or {}).get("purpose"))),
                "triggers": list(dict.fromkeys(detail["trigger"] for row in findings
                                 if (detail := row.get("detail") or {}).get("trigger"))),
                "rules": [row["id"] for row in findings if row["section"] == "rules"],
                "workflows": workflows, "data": sorted(linked_data),
                "additional_cited_members": sorted(supporting), "ownership_status": "source-supported candidate"
                if implementing else "undetermined",
                "ownership_evidence": [{"path": path, "start": first, "end": last, **basis}
                                       for (path, first, last), basis in sorted(ownership.items())]}
            self.operations_by_module[node.key].append(record)
            self.operation_records[location] = record
            for row in findings:
                self.operation_links[node.key, row["id"]] = Link(location, label)
            self.assess(node, key, f"Operation: {label}", key, findings)
            content.append(f'<h4 id="{key}">{esc(label)}</h4>' + self.findings(findings, node))
        return "".join(content)

    def rule_journeys(self, node, ids, *, unassigned=False):
        entries = []
        rule_data = []
        workflow_by_operation = defaultdict(list)
        for ident in sorted(ids):
            detail = self.claims[ident].get("detail") or {}
            operation = self.operation_links.get((node.key, ident))
            if operation and detail.get("site_topic") == "workflow" and detail.get("steps"):
                workflow_by_operation[operation.href].append(ident)
        for row in self.doc["feature_associations"]:
            pair = row["rule"], row["program"]
            if row["rule"] not in ids and row["program"] not in ids or unassigned and pair in self.journey_pairs:
                continue
            ref = next((item for item in row["source"] if "rule" in item.get("supports", ("rule",))), row["source"][0])
            implementation = next((item for item in row["source"] if "program" in item.get("supports", ("program",))), ref)
            source = self.cite(ref["path"], ref["start"])
            rule, program = self.finding_link(row["rule"]), self.finding_link(row["program"])
            operation = self.operation_links.get((node.key, row["rule"]))
            implementation_operation = self.operation_links.get((node.key, row["program"]))
            # A verified rule/program association may identify the implementation even
            # when their authored operation labels differ.
            operation = next((link for link in (operation, implementation_operation) if link and any(
                evidence["path"] == ref["path"] and evidence["start"] <= ref["end"] and
                ref["start"] <= evidence["end"] for evidence in self.operation_records[link.href]["ownership_evidence"])),
                None)
            workflows = [ident for ident in workflow_by_operation[operation.href] if any(
                evidence["path"] == ref["path"] and any(loc["role"] == "direct"
                    for loc in evidence.get("locations", [])) for evidence in self.traces[ident])] if operation else []
            programme = self.claims[row["program"]].get("detail") or {}
            decision = self.claims[row["rule"]].get("detail") or {}
            embedded_workflow = bool(operation and programme.get("steps") and programme.get("outputs"))
            workflow = self.finding_link(workflows[0]) if len(workflows) == 1 else program if embedded_workflow else None
            projected = next((row for row in self.workflows_by_operation[self.operation_records[operation.href]["id"]]
                              if row["graph"] and row["path"] == ref["path"]) , None) if operation and self.functional_workflows else None
            if projected:
                step = next((item for item in projected["graph"]["nodes"] if item["source"] and
                             item["source"]["line"] <= ref["end"] and ref["start"] <= item["source"]["end"]), None)
                if step:
                    workflow = Link(f'{projected["id"]}.html#{step["id"]}', projected["title"])
                else:
                    projected = None
            if not isinstance(workflow, Link):
                workflow = None
            related_data = sorted({binding["target_path"] for binding in self.access[ref["path"]]
                                   if binding.get("target_path") and ref["start"] <= binding["line"] <= ref["end"]})
            # An isolated formula may be maintained at its implementing block without an invented workflow.
            workflow_required = bool(decision.get("site_topic") == "workflow" or len(decision.get("transitions", [])) > 1)
            data_required = bool(related_data)
            entries.append([operation or "Unresolved", workflow or ("Unresolved" if workflow_required else "Not applicable"), rule, program,
                            self.member(implementation["path"]), source])
            rule_data.extend([rule, self.member(path), source] for path in related_data)
            if all(isinstance(item, Link) for item in (rule, program, source)):
                self.journey_pairs.add(pair)
                self.journeys.append({"module": node.url if not unassigned else None,
                                      "entry": operation.href if operation else program.href,
                                      "operation": operation.href if operation else None,
                                      "workflow": workflow.href if workflow else None,
                                      "rule": rule.href, "processing_block": program.href,
                                      "program": f'{file_key(implementation["path"])}.html', "source": source.href,
                                      "data": [f"{file_key(path)}.html" for path in related_data if path in self.members],
                                      "rule_id": row["rule"], "program_finding": row["program"],
                                      "requirements": {"module": not unassigned, "workflow": workflow_required, "data": data_required},
                                      "entry_type": "technical reference" if unassigned else "business module",
                                      "workflow_basis": "source-derived workflow step" if projected else "authored workflow" if len(workflows) == 1 else
                                      "ordered steps in linked walkthrough" if embedded_workflow else None,
                                      "qualification": "linked source evidence; semantic path requires independent verification"})
        if unassigned:
            entries.extend(self.technical_journeys())
            entries.extend(self.outcome_journeys())
        node.add(node.key + "_rule_program", "Rule-to-Program Traceability",
                 rows(["Operation", "Workflow", "Business rule", "Processing block", "File reference", "Direct source"],
                      entries) + rows(["Business rule", "Directly related data", "Source"], rule_data), level=2)

    def technical_journeys(self):
        """Expose directly linked rule sites without relying on module taxonomy or a separate walkthrough."""
        linked = {row["rule_id"] for row in self.journeys if complete_journey(row)}
        ledger = {row["path"]: row["functional_blocks"] for row in self.doc.get("source_coverage_ledger", [])}
        results = defaultdict(list)
        for site in self.doc["developer_maintenance"]["troubleshooting"]:
            for claim_id in site["rules"]:
                results[claim_id, site["path"]].append(site["result_line"])
        for ident in sorted(self.claims.keys() - linked):
            claim = self.claims[ident]
            detail = claim.get("detail") or {}
            if (claim["section"] != "rules" or claim.get("certainty") not in {"observed", "inferred"}
                    or claim.get("semantic_review") == "qualified"):
                continue
            declarations = {ref["path"] for ref in self.traces[ident] if ref["verification"] == "verified snapshot"
                            and any(loc["role"] == "declaration" for loc in ref.get("locations", []))}
            if claim["certainty"] == "inferred" and not declarations:
                continue
            rule = self.finding_link(ident)
            if not isinstance(rule, Link):
                continue
            for ref in self.traces[ident]:
                path = ref["path"]
                if ref["verification"] != "verified snapshot" or path not in ledger:
                    continue
                for loc in ref.get("locations", []):
                    if loc["role"] != "direct":
                        continue
                    candidates = [(max(first, loc["start"]), item) for item in ledger[path]
                                  if item["materiality"] in {"critical", "significant"} and ident in item["claims"]
                                  for first, last in item["source_ranges"] if first <= loc["end"] and loc["start"] <= last]
                    producing = [number for number in results[ident, path] if loc["start"] <= number <= loc["end"]]
                    if not candidates and not producing:
                        continue
                    line, block = min(candidates, key=lambda candidate: candidate[0]) if candidates else (min(producing), None)
                    source = self.cite(path, line)
                    if not isinstance(source, Link):
                        continue
                    program = self.member(path)
                    operation = next((link for (_, claim_id), link in self.operation_links.items()
                                      if claim_id == ident and path in
                                      self.operation_records[link.href]["implementing_source_members"]), None)
                    data = sorted({binding["target_path"] for binding in self.access[path]
                                   if binding.get("target_path") in self.members
                                   and line <= binding["line"] <= loc["end"]})
                    if claim["certainty"] == "inferred" and not declarations.intersection(data):
                        continue
                    workflow_required = bool(detail.get("site_topic") == "workflow" or len(detail.get("transitions", [])) > 1)
                    workflow = rule if workflow_required and len(detail.get("steps", [])) >= 2 else None
                    entry = operation or program
                    self.journeys.append({
                        "entry": entry.href, "module": operation.href.split("#")[0] if operation else None,
                        "operation": operation.href if operation else None, "workflow": workflow.href if workflow else None,
                        "rule": rule.href, "rule_id": ident, "program_finding": None, "processing_block": source.href,
                        "functional_block_id": block["id"] if block else None,
                        "program": program.href, "source": source.href, "data": [self.member(item).href for item in data],
                        "requirements": {"workflow": workflow_required, "data": bool(data)},
                        "entry_type": "business operation" if operation else "implementing program",
                        "qualification": "source-linked decision; independent verification required" if claim["certainty"] == "observed"
                                         else "inferred interpretation supported by an executable site and its linked declaration",
                    })
                    yield [entry, workflow or ("Unresolved" if workflow_required else "Not applicable"),
                           rule, source, program, source]
                    break
                else:
                    continue
                break

    def outcome_journeys(self):
        """Attach each precisely cited outcome to its rule and implementing program."""
        complete = {(row["rule_id"], row["program"]): row for row in self.journeys if complete_journey(row)}
        destinations = {(row["rule_id"], row["source"]) for row in self.journeys if complete_journey(row)}
        blocks = {row["path"]: row["functional_blocks"] for row in self.doc.get("source_coverage_ledger", [])}
        for site in self.doc["developer_maintenance"]["troubleshooting"]:
            path, line = site["path"], site["result_line"]
            program = self.member(path)
            source = self.cite(path, line)
            if not isinstance(program, Link) or not isinstance(source, Link):
                continue
            for ident in site["rules"]:
                anchor = (ident, source.href)
                template = complete.get((ident, program.href))
                if not template or anchor in destinations or not any(
                    loc["role"] == "direct" and loc["start"] <= line <= loc["end"] and loc["end"] - loc["start"] < 4
                    for ref in self.traces[ident] if ref["path"] == path and ref["verification"] == "verified snapshot"
                    for loc in ref.get("locations", [])
                ):
                    continue
                entry = Link(f'maintenance_guidance.html#{site["id"]}', site["code"])
                block = next((item["id"] for item in blocks.get(path, ()) if ident in item["claims"]
                              and any(first <= line <= last for first, last in item["source_ranges"])), None)
                self.journeys.append({**template, "entry": entry.href, "entry_type": "observed outcome",
                                      "source": source.href, "processing_block": source.href,
                                      "program_finding": None, "functional_block_id": block,
                                      "result": site["code"], "condition": site["condition"]})
                destinations.add(anchor)
                workflow = Link(template["workflow"], "Workflow") if template["workflow"] else "Not applicable"
                yield [entry, workflow, self.finding_link(ident), source, program, source]

    def finding_link(self, ident):
        claim = self.claims[ident]
        title = claim.get("heading") or claim["text"][:100]
        if claim.get("rule_id"):
            title += ' (' + claim["rule_id"] + ')'
        return Link(self.claim_destinations[ident], title) if ident in self.claim_destinations else title

    def assess(self, node, topic, title, anchor, claims, structural=False, *, signals=()):
        direct = [row for row in claims if any(
            loc["role"] == "direct" for ref in self.traces[row["id"]] for loc in ref.get("locations", []))]
        requirements = CONTRACT.get("required_detail", {}).get(topic, [])
        status, applicability, missing = contract_status(
            requirements, [row.get("detail") or {} for row in direct], present=bool(claims) or structural,
            signals=signals)
        reason = {
            "evidence qualified": "Source coordinates and required details exist. Independent accuracy remains unverified.",
            "incomplete": "Material detail or direct citation remains incomplete.",
            "missing evidence": "Available source signals need authored documentation." if signals else
            "Applicability and evidence availability remain undetermined.",
        }[status]
        self.contracts_assessed.append({
            "id": f"{node.key}:{topic}", "topic": topic, "expected_content": title,
            "component": node.title, "location": f"{node.url}#{anchor}" if claims or structural else None,
            "status": status, "limitation": reason, "validation": "structural",
            "applicability": applicability, "source_signals": sorted(set(signals)),
            "missing_detail": missing, "requires_runtime_verification": topic in {"authorization", "operations", "performance", "integrations"},
            "independent_validation": "not validated",
            "assessment": contract_assessment(status, applicability, present=bool(claims),
                                              structural=structural, signals=signals, direct=bool(direct)),
            "evidence_availability": "direct" if direct else "source signals available" if signals or structural
            else "partial" if claims else "unknown",
            "claims": [row["id"] for row in claims], "required_detail": requirements,
        })

    def calculation_content(self, programs, notes, selected=None):
        content = []
        authored = {ident for note in notes for ident in note["sites"]}
        ledger = {row["path"]: row["functional_blocks"] for row in self.doc.get("source_coverage_ledger", [])}
        for note in notes:
            path, detail = note["path"], note["detail"]
            calculation = detail["calculation"]
            sites = [site for site in self.calculation_sites[path] if site["id"] in note["sites"]]
            title = note["title"] or self.members[path]["member"]
            part = [f'<h4>{esc(title)}</h4>', paragraph(note["text"]), paragraph(detail["purpose"] or ""),
                    rows(["Input", "Source variable or field", "Business meaning", "Data source", "Authored numeric type"],
                         ([row["name"], row["variable"], row["meaning"], row["origin"],
                           row["numeric_type"] or "Unverified"] for row in calculation["inputs"])),
                    "<h5>Calculation formula</h5>", paragraph(detail["formula"]),
                    rows(["Technical expression", "Source statement in evaluation order", "Functional responsibility", "Exact source"],
                         ([site["expression"], self.sources.get(path, {}).get(site["line"], "").strip(),
                           ", ".join(dict.fromkeys(block["responsibility"]
                             for block in ledger.get(path, []) if any(first <= site["line"] <= last
                                                                      for first, last in block["source_ranges"])))
                           or site["category"], self.cite(path, site["line"])] for site in sites))]
            declarations = note.get("numeric_declarations", {})
            part.append(rows(["Variable", "Source-declared type", "Precision", "Scale", "Declaration"],
                             ([variable, row["type"], row["precision"], row["scale"], self.cite(row["path"], row["line"])]
                              for variable, row in declarations.items())))
            for key, heading in (("preconditions", "Preconditions"), ("steps", "Calculation steps"),
                                 ("outputs", "Output and business outcome"), ("limitations", "Evidence limitations")):
                if detail.get(key):
                    body = list_items(detail[key])
                    if key == "steps":
                        body = "<ol>" + body.removeprefix("<ul>\n").removesuffix("</ul>\n") + "</ol>"
                    part.extend([f"<h5>{heading}</h5>", body])
            if detail.get("branches"):
                part.extend(["<h5>Validation and decision logic</h5>",
                             rows(["Condition", "Action", "Outcome"],
                                  ([item["condition"], item["action"], item.get("outcome")] for item in detail["branches"]))])
            if control := note.get("source_control"):
                if control["guards"]:
                    labels = {"branch": "Evaluate the branch", "assign": "Assign the result and continue",
                              "return": "Return immediately"}
                    part.extend(["<h5>Source-checked control order</h5>",
                                 rows(["Condition", "Enclosing guards", "Effect when true", "Result code", "Source"],
                                      ([guard["condition"] or "Else", ", ".join(map(str, guard["parents"])),
                                        labels[guard["disposition"]], guard["result"], self.cite(path, guard["line"])]
                                       for guard in control["guards"]))])
                if control["predicates"]:
                    part.append("<h5>Source-checked SQL predicate</h5>")
                    for predicate in control["predicates"]:
                        part.extend([paragraph(predicate["predicate"]), list_items([
                            self.cite(path, predicate["line"]), self.cite(path, predicate["end"])])])
            if detail.get("precision_rounding"):
                part.extend(["<h5>Numeric behaviour</h5>", paragraph(detail["precision_rounding"])])
            if example := calculation.get("example"):
                values = ", ".join(f'{item["variable"]} = {item["value"]}' for item in example["values"])
                part.extend(["<h5>Illustrative worked example</h5>",
                             paragraph(f'{values}. {example["expression"]} = {example["result"]}.')])
            dependencies = sorted({row["target_path"] for row in self.access[path] if row.get("target_path")})
            part.extend(["<h5>Implementation and source evidence</h5>", self.object_list({path, *dependencies}),
                         self.edge_list(edge for edge in [*self.edges[path], *self.incoming[path]]
                                        if edge.get("resolved") and edge["category"] in {"program call", "program invocation"}),
                         rows(["Evidence role", "Source"], ([loc["role"], self.cite(loc["path"], loc["start"])]
                                                             for loc in note["locations"]))])
            content.extend(part)
        pending = [site for path in sorted(programs) for site in self.calculation_sites[path]
                   if site["id"] not in authored and (selected is None or site["id"] in selected)]
        if pending:
            content.extend(["<h4>Calculation candidates awaiting explanation</h4>",
                            rows(["Implementing program", "Source expression", "Exact source"],
                                 ([self.member(site["path"]), site["expression"], self.cite(site["path"], site["line"])]
                                  for site in pending))])
        return "".join(content)

    def assess_calculations(self, node, title, anchor, programs, notes, claims, present, selected=None):
        sites = {site["id"] for path in programs for site in self.calculation_sites[path]} if selected is None else selected
        complete = {ident for note in notes if not note["missing_detail"] for ident in note["sites"]}
        missing = sorted({item for note in notes for item in note["missing_detail"]})
        if sites and sites <= complete:
            status, state, applicability = "evidence qualified", "applicable and complete", "evidenced"
        elif sites and notes:
            status, state, applicability = "incomplete", "applicable but incomplete", "evidenced"
        elif sites:
            status, state, applicability = "incomplete", "applicable but missing authored documentation", "evidenced"
        elif claims:
            status, state, applicability = "missing evidence", "applicable but missing verified calculation evidence", "evidenced"
        elif any(path not in self.sources for path in programs):
            status, state, applicability = "undetermined", "applicability undetermined", "undetermined"
        else:
            status, state, applicability = "not applicable", "no material calculation candidates in the attributed source", "not applicable"
        self.contracts_assessed.append({
            "id": f"{node.key}:calculations", "topic": "calculations", "expected_content": title,
            "component": node.title, "location": f"{node.url}#{anchor}" if present or claims else None,
            "status": status, "applicability": applicability, "limitation": state, "calculation_state": state,
            "validation": "structural", "independent_validation": "not validated",
            "source_signals": sorted(sites), "uncovered_sites": sorted(sites - complete),
            "missing_detail": missing, "claims": [row["id"] for row in claims],
            "calculation_notes": [note["id"] for note in notes], "required_detail": list(MATERIAL_FIELDS),
        })

    def source_contract(self, node, anchor, topic, *, available, reason):
        self.contracts_assessed.append({
            "id": f"{node.key}:{topic}",
            "topic": topic,
            "expected_content": topic.replace("_", " ").capitalize(),
            "component": node.title,
            "location": f"{node.url}#{anchor}" if available else None,
            "status": "structurally complete" if available else "not applicable",
            "applicability": "evidenced" if available else "outside accessible source scope",
            "limitation": reason,
            "validation": "structural",
            "independent_validation": "not applicable to structural contract",
        })

    def object_list(self, paths):
        return list_items(self.member(path) for path in sorted(paths))

    def edge_list(self, edges):
        return rows(["Origin", "Relationship", "Named target", "Source export match", "Status", "Evidence"],
                    ([self.member(row["path"]), row["category"], row.get("target"), self.member(row.get("resolved")),
                      row.get("target_classification") or row.get("resolution") or "source candidate",
                      self.cite(row["path"], row.get("start"))] for row in edges))

    def access_table(self, access):
        return rows(["Program", "Operation", "Object or format", "Export match", "Source"],
                    ([self.member(row["program"]), row["operation"], row["target"], self.member(row["target_path"]),
                      self.cite(row["program"], row["line"])] for row in access))

    def field_table(self, bindings):
        return rows(["Program", "Field", "Observed binding", "Source variables", "Destination", "Declaration", "Use"],
                    ([self.member(row["program"]), row["field"], row["flow"], ", ".join(row.get("input_variables", [])),
                     row.get("destination") or "Unresolved",
                     self.cite(row["origin"], row["declaration_line"]) if row.get("origin") else "Unresolved",
                     self.cite(row["program"], row["line"])] for row in bindings))

    def record_listing(self, layouts):
        return rows(["Record or data structure", "Source member", "Declared fields", "Declaration"],
                    ([Link(f'{file_key(row["path"])}.html#{row["id"]}', row["name"]), self.member(row["path"]),
                      len(row["fields"]), self.cite(row["path"], row["line"])] for row in layouts))

    def contracts(self, paths):
        return rows(["Member", "Entry or prototype", "Parameters", "Result declaration", "Evidence"],
                    ([self.member(path), row["name"], ", ".join(p["name"] for p in row["parameters"]),
                      row.get("returns") or "Unspecified", self.cite(path, row["line"]) ]
                     for path in sorted(paths) for row in self.members[path]["contracts"]))

    def build(self):
        home = self.page("index", "1. Application Overview")
        name = next((claim.get("feature") for claim in self.by_section["overview"]
                     if (claim.get("detail") or {}).get("site_topic") == "primary_workflow" and claim.get("feature")), None)
        primary = self.page("primary_module", f"2. Primary Application Module · {name}" if name else "2. Primary Application Module", home)
        self.add_modules(home)
        modules = self.page("business_modules", "Business Module Index", primary)
        technical = self.page("technical_reference", "Application-wide Technical Reference", home)
        libraries = self.page("packages", "Packages / Libraries", home)
        structures = self.page("classes", "Classes / Data Structures", home)
        files = self.page("files", "Files", home)
        self.overview(home, primary, modules)
        self.primary_page(primary)
        modules.add("business_module_list", "Business Module Index",
                    list_items(Link(row["page"], row["name"]) for row in self.modules) or paragraph(UNAVAILABLE))
        self.libraries(libraries)
        self.structures(structures)
        self.files(files)
        self.references(technical)
        self.add_functional_workflows(primary)
        for node, claim_ids in self.journey_scopes:
            self.rule_journeys(node, claim_ids)
        self.rule_journeys(technical, set(self.claims), unassigned=True)
        if self.canonical:
            self.add_operation_aliases(technical)
            for journey in self.journeys:
                if operation := self.operation_records.get(journey.get("operation")):
                    operation["maintenance_journeys"].append(journey["rule"])
        self.add_business_rule_index(primary, technical)
        return self.pages

    def add_business_rule_index(self, primary, technical):
        from .business_rules import BUSINESS, build_catalog
        from .rule_correlations import insert_bindings

        operations = [op for op in self.operation_records.values() if "module_id" in op]
        rule_inputs = {**self.doc, "_insert_bindings": insert_bindings(self.snapshot)}
        self.rule_catalog = build_catalog(rule_inputs, self.modules, operations, self.sources, self.members,
                                          lambda path: file_key(path) + ".html",
                                          lambda path, line: f"{source_key(path)}.html#L{line}", self.claim_destinations)
        catalog = self.rule_catalog
        if not catalog["rules"] and not catalog["program_observations"]:
            return
        page = self.page("business_rule_index", "Business Rule Index", primary)
        main_link = Link(page.url, page.title)
        primary.add("application_rule_index", "Business Rule Index", list_items([main_link]))
        technical.add("technical_rule_index", "Rule implementation and source evidence", list_items([main_link]))
        groups = defaultdict(lambda: defaultdict(lambda: defaultdict(list)))
        reverse = defaultdict(dict)

        def rule_links(records):
            return list_items(Link(r["url"], r["title"]) for r in records)

        for rule in catalog["rules"]:
            business = rule["classification"] in BUSINESS
            for module in rule["modules"] if business and rule["scope"] != "cross-cutting control" else []:
                matching = [op for op in rule["operations"] if op["module"] == module["id"]]
                for op in matching or [{"title": "Operation assignment unresolved", "url": None, "id": None}]:
                    labels = sorted({c["name"] for c in rule["capabilities"] if op["id"] in c["operations"] or not c["operations"]})
                    for label in labels or ["Capability assignment under review"]:
                        groups[(module["name"], module["url"])][label][(op["title"], op["url"])].append(rule)
            for link in [*rule["modules"], *rule["operations"], *rule["workflows"], *rule["implementations"]]:
                reverse[link["url"]][rule["id"]] = rule
            if rule["scope"] == "cross-cutting control":
                groups[("Shared controls", None)]["Shared caller controls"][("", None)].append(rule)
            elif not business:
                section = "Unresolved findings" if rule["scope"] == "unresolved review" else "Technical and application controls"
                groups[(section, None)][rule["scope"]][("", None)].append(rule)
            elif not rule["modules"]:
                groups[("Module assignment unresolved", None)]["Business rules"][("", None)].append(rule)

        for (name, module_url), capabilities in sorted(groups.items(), key=lambda group: group[0][0].casefold()):
            body = [list_items([Link(module_url, name)])] if module_url else []
            for label, entries in sorted(capabilities.items()):
                body.append(f"<h4>{esc(label)}</h4>")
                for (title, target), records in sorted(entries.items(), key=lambda pair: pair[0][0].casefold()):
                    if title:
                        body.append(f"<h5>{Link(target, title).html() if target else esc(title)}</h5>")
                    body.append(rule_links(records))
            key = "rule_group_" + digest(encode([name, module_url]))[:20]
            page.add(key, name, "".join(body))
        for target, records in reverse.items():
            destination, _, anchor = target.partition("#")
            if node := self.pages.get(destination.removesuffix(".html")):
                key = node.key + "_rule_index" + ("_" + anchor if anchor else "")
                op = self.operation_records.get(target)
                title = f'{op["title"]} rules and controls' if op else "Rules and controls in the Business Rule Index"
                node.add(key, title, rule_links(records.values()))
        page.add("business_rule_records", "Rule details and implementation evidence",
                 "".join(self.business_rule_record(rule) for rule in catalog["rules"]))
        page.add("business_decision_aliases", "Previous decision references", "".join(
            f'<p id="{legacy}">{Link(f"{page.url}#{canonical}", "Open canonical decision").html()}</p>'
            for legacy, canonical in catalog.get("decision_aliases", {}).items()))
        page.add("business_rule_aliases", "Previous rule references", "".join(
            f'<p id="{legacy}">{Link(f"{page.url}#{canonical}", f"Open consolidated rule {canonical}").html()}</p>'
            for legacy, canonical in catalog["aliases"].items()))
        page.add("program_rule_observations", "Program responsibility observations", "".join(
            f'<h3 id="{esc(item["id"])}">{esc(item["title"])}</h3>' +
            list_items([*(Link(f["url"], "Original program finding") for f in item["findings"] if f["url"]),
                        *(Link(ref["first"], ref["path"]) for ref in item["evidence"])])
            for item in catalog["program_observations"]))
        page.add("business_rule_catalog_assets", "Catalog and validation",
                 list_items([Link("business-rule-catalog.json", "Machine-readable catalog"),
                             Link("business-rule-validation.json", "Deterministic validation and unresolved findings"),
                             Link("application-agnostic-audit.json", "Application-agnostic implementation audit")]))

    def business_rule_record(self, rule):
        from .business_rules import DETAIL_LABELS

        ident = rule["id"]
        body = [f'<h3 id="{ident}" data-rule-field="{ident}-title">{esc(rule["title"])}</h3>',
                f'<p data-rule-field="{ident}-classification">{esc(rule["classification"])}</p>',
                paragraph(rule["classification_basis"]),
                f'<p data-rule-field="{ident}-scope">{esc(rule["scope"])}</p>',
                f'<p data-rule-field="{ident}-scope-reason">{esc(rule["scope_reason"])}</p>',
                list_items(cap["name"] for cap in rule["capabilities"]),
                f'<p data-rule-field="{ident}-capability-reason">{esc(rule["capability_reason"])}</p>',
                *(f'<p data-rule-field="{ident}-summary-{i}">{esc(text)}</p>' for i, text in enumerate(rule["summary"])),
                "<dl>" + "".join(f'<dt>{label}</dt><dd data-rule-field="{ident}-{field}">{esc(" · ".join(rule[field]))}</dd>'
                                for field, label in DETAIL_LABELS.items() if rule[field]) + "</dl>"]
        for decision in rule["decisions"]:
            body.append(f'<div id="{decision["id"]}"><h4>Decision</h4>')
            for key, label in (("condition", "Condition"), ("action", "Action"), ("outcome", "Immediate outcome"),
                               ("outcome_reason", "Outcome evidence"), ("caller_effect", "Caller effect")):
                body.append(f'<p><strong>{label}</strong></p><p data-rule-field="{decision["id"]}-{key}">'
                            f'{esc(decision[key])}</p>')
            body.append(list_items(Link(ref, "Verified finding source") for ref in decision["evidence"]) + "</div>")
        body.append(list_items(Link(f'business_rule_index.html#{item["id"]}', item["condition"])
                               for item in rule.get("decision_references", [])))
        body.extend([
            rows(["Implementation evidence", "Role", "First source line", "Last source line"],
                 ([Link(ref["member"], ref["path"]), ref["role"], Link(ref["first"], str(ref["start"])),
                   Link(ref["last"], str(ref["end"]))] for ref in rule["evidence"])),
            list_items([*(Link(m["url"], m["name"]) for m in rule["modules"]),
                        *(Link(op["url"], f'{op["title"]} · {op["relationship"]}') for op in rule["operations"]),
                        *(Link(w["url"], w["title"]) for w in rule["workflows"]),
                        *(Link(r["url"], r["path"]) for r in rule["implementations"]),
                        *(Link(r["url"], f'{r["operation"]} · {r["path"]}') for r in rule["data_model"]),
                        *(Link(r["url"], f'{r["kind"]} · {r["path"]}') for r in rule["dependencies"]),
                        *(Link(r["url"], f'{r["code"]} · {r["path"]}:{r["line"]}') for r in rule["return_codes"]),
                        *(Link(c["source"], c["expression"]) for c in rule["calculation_sites"]),
                        *(Link(f["url"], f'Original finding {f["id"]}') for f in rule["findings"] if f["url"])]),
            rows(["Workflow", "Transaction scope"], ([Link(w["url"], w["title"]),
                 ", ".join([scope for scope in ("local", "caller") if w["transaction"].get(scope)]) or "Not evidenced"]
                 for w in rule["workflows"])),
            list_items([*rule["review_findings"], *rule["limitations"]]),
        ])
        return "<article>" + "".join(body) + "</article>"

    def add_operation_aliases(self, parent):
        legacy = BusinessSite({**self.doc, "canonical_operations": None}, self.members, self.sources, {}, False)
        legacy.add_modules(None)
        archive = self.page("operation_index_history", "Previous operation references", parent)
        for module in legacy.modules:
            records = legacy.operations_by_module[module["id"]]
            if not records:
                continue
            page = self.page(module["id"], module["name"], archive)
            for old in records:
                old_ids = set(old["findings"])
                candidates = [record for record in self.operation_records.values() if old_ids.intersection(record["findings"])]
                matched = [Link(record["location"], record["title"]) for record in candidates]
                fallback = [self.finding_link(ident) for ident in old["findings"]]
                page.add(old["id"], old["title"], list_items([*matched, *fallback]))
                self.operation_aliases.append({"previous_id": old["id"], "previous_title": old["title"],
                    "location": old["location"], "previous_findings": old["findings"],
                    "canonical_operations": [record["id"] for record in candidates],
                    "disposition": "reclassified by overlapping accepted source findings" if matched else
                    "retained as source findings without an operation assignment"})

    def overview(self, node, primary, modules):
        buckets = defaultdict(list)
        for claim in self.by_section["overview"]:
            buckets[(claim.get("detail") or {}).get("site_topic") or "background"].append(claim)
        if self.modules:
            self.module_diagrams["application_hierarchy"] = self.hierarchy_graph()
        descriptions = []
        for module in self.modules:
            link = Link(module["page"], module["name"]).html()
            taxonomy = self.taxonomy.get(feature_key(module["name"])) or {}
            purpose = module.get("purpose") or (taxonomy.get("detail") or {}).get("purpose")
            descriptions.append(f'<li><strong>{link}</strong>{f" — {esc(purpose)}" if purpose else ""}</li>')
        extra = {"features": "<ul>" + "".join(descriptions) + "</ul>" if descriptions else "",
                 "authorization": "<p>See the " +
                 Link("technical_reference.html#security", "Security and Access reference").html() + ".</p>",
                 "primary_workflow": list_items([Link(primary.url, primary.title)]),
                 "purpose": paragraph("Use this reference to trace IBM i behavior through business modules, calls, data, and original source."),
                 "hierarchy": self.picture("application_hierarchy", "Source-supported business functionality")
                 + list_items([Link(modules.url, modules.title)])}
        node.add("introduction", "1. Introduction", paragraph(self.application_name)
                 + self.findings(buckets["application_identity"], node, narrative=True))
        self.assess(node, "introduction", "Application Introduction", "introduction", buckets["application_identity"], True)
        for topic, title in CONTRACT["overview"]:
            relevant = [] if self.canonical and topic in {"features", "hierarchy"} else buckets[topic]
            content = self.findings(relevant, node, narrative=True) + extra.get(topic, "")
            self.assess(node, topic, title, "overview_" + topic, buckets[topic], bool(extra.get(topic)))
            node.add("overview_" + topic, title, content or paragraph(UNAVAILABLE), level=2)

    def hierarchy_graph(self):
        from .assembly import dot_source

        nodes = {("application", ""): {"id": "n_application", "member": self.application_name,
                                 "path": "Application", "kind": "", "library": "", "url": "index.html"}}
        connections = []
        for module in self.modules:
            parent = nodes["application", ""]
            if domain := module.get("domain"):
                key = ("domain", domain)
                if key not in nodes:
                    nodes[key] = {"id": "n" + digest(domain.encode())[:20], "member": domain,
                                     "path": domain, "kind": "Business domain", "library": ""}
                    connections.append({"source": parent["id"], "target": nodes[key]["id"], "type": "domain"})
                parent = nodes[key]
            nodes["module", module["id"]] = {"id": module["id"], "member": module["name"], "path": module["name"],
                                   "kind": "", "library": "", "url": module["page"]}
            connections.append({"source": parent["id"], "target": module["id"], "type": "capability"})
            for operation in self.canonical_by_module[module["id"]]:
                nodes["operation", operation["id"]] = {"id": operation["id"], "member": operation["title"],
                    "path": operation["title"], "kind": "", "library": "", "url": operation["location"]}
                connections.append({"source": module["id"], "target": operation["id"], "type": "operation"})
        if self.supporting_definitions:
            nodes["technical", "views"] = {"id": "n_supporting_views", "member": "Supporting SQL view definitions",
                "path": "Supporting SQL view definitions", "kind": "", "library": "",
                "url": "technical_reference.html#supporting_sql_views"}
            connections.append({"source": "n_application", "target": "n_supporting_views", "type": "technical support"})
        return dot_source({"nodes": list(nodes.values()), "connections": connections}).encode()

    def primary_page(self, node):
        model = self.doc["developer_maintenance"]
        scope = [Link(row["page"], row["name"]) for row in self.modules]
        synthesis = defaultdict(list)
        for row in self.by_section["overview"] + self.by_section["architecture"]:
            key = (row.get("detail") or {}).get("site_topic", "")
            if key and key.startswith("primary_"):
                synthesis[key.removeprefix("primary_")].append(row)
        data = {
            "overview": "",
            "scope": list_items(scope) + self.picture("component-boundaries", "Source-observed component boundaries"),
            "workflow": self.picture("processing", "Observed program and job relationships")
                        + rows(["Wrapper", "Source order", "Target", "Evidence"],
                            ([self.member(row["path"]), index, self.member(step["target"]), self.cite(row["path"], step["line"])]
                             for row in model["batch_flows"] for index, step in enumerate(row["steps"], 1))),
            "behaviour": list_items(scope),
            "summary": "",
        }
        for key, title in CONTRACT["primary"]:
            narrative = synthesis[key] or (synthesis["workflow"] if key == "workflow" else [])
            anchor = "primary_" + key
            if key == "workflow" and self.functional_workflows:
                prose = list_items([Link("functional_workflows.html", "Application entry paths and shared workflows")])
                data[key] = self.workflow_links(self.workflows_by_operation[None])
            else:
                prose = self.findings(narrative, node)
            self.assess(node, key, title, anchor, narrative, bool(data[key]))
            if key == "workflow" and self.workflows_by_operation[None]:
                self.assess_workflow_graphs(self.workflows_by_operation[None])
            node.add(anchor, title, prose + data[key] or paragraph(UNAVAILABLE))

    def references(self, node):
        model = self.doc["developer_maintenance"]
        paths = set(model["programs"])
        security = self.findings(self.by_section["security"], node)
        security += rows(["Directive", "Context", "Evidence"],
                         ([row["operation"], row["area"], self.cite(row["path"], row["line"])]
                          for row in self.doc["maintenance"]["runbook"] if row["area"] in {
                              "Configuration and authorities", "Library lists and overrides", "Commit and recovery"}))
        mapping = self.edge_list(edge for edge in self.doc["edges"] if edge["category"] in {
            "program invocation", "program call", "external procedure prototype", "program prototype"})
        source_counts = Counter(row["kind"] for row in self.doc["inventory"])
        overview = rows(["Exported source type", "Count"], sorted(source_counts.items()))
        diagnostics = self.page("maintenance_guidance", "Diagnostics and Recovery", node)
        diagnostics.add("operational_notes", "Operational Notes", rows(["Instruction", "Source"],
                        ([row["instruction"], self.cite(row["path"], row["line"])] for row in model["operations_notes"])))
        scenarios = model["troubleshooting"]
        diagnostics.add("outcomes", "Observed Outcomes and Diagnostic Checks", table(
                        ["Result", "Condition", "Branch diagnostics and recovery", "Related guidance to verify", "Evidence"],
                        ([row["code"], row["condition"], " · ".join(row["guidance"]["diagnostics"] + row["guidance"]["recovery"]),
                          " · ".join(row.get("contextual_guidance", {}).get("diagnostics", []) +
                                     row.get("contextual_guidance", {}).get("recovery", [])),
                          self.cite(row["path"], row["result_line"])] for row in scenarios), [row["id"] for row in scenarios]) if scenarios else "")
        diagnostics.add("reconciliation", "Reconciliation", list_items(self.cite(row["path"], row["line"])
                        for row in model["reconciliation_queries"]))
        diagnostics.add("gaps", "Unresolved Findings", list_items(self.doc["gaps"]))
        findings = self.findings(self.by_section["rules"] + self.by_section["structures"] + self.by_section["database"], node)
        signatures = rows(["Caller", "Callee", "Arguments supplied", "Parameters declared", "Status", "Evidence"],
                          ([self.member(row["caller"]), self.member(row["callee"]), row["supplied"], row["declared"],
                            row["status"], self.cite(row["caller"], row["line"])] for row in self.doc["maintenance"]["interface_findings"]))
        transaction_sites = [(path, site) for path, member in sorted(model["programs"].items())
                             for site in member["transaction_sites"]]
        maintenance = (
            paragraph("Before changing a callable interface, compare the call arguments with the receiver declaration "
                      "and inspect each caller. Trace result codes to the producing condition before changing recovery behavior.")
            + signatures + rows(["Member", "Transaction statement", "Source"],
                                  ([self.member(path), site["operation"], self.cite(path, site["line"])]
                                   for path, site in transaction_sites))
            + paragraph("Use the transaction statements to identify where a job can commit or roll back work. "
                        "Verify the active commitment context and retry behavior on IBM i before replaying a failed job.")
            + list_items([Link(diagnostics.url, diagnostics.title)])
        )
        if "source_coverage_ledger" in self.doc:
            maintenance += list_items([Link("source-coverage-ledger.json", "Program coverage ledger")])
        data = {"global": overview + self.picture("logical-data", "Logical data relationships"),
                "programs": self.object_list(paths) + signatures, "routines": self.contracts(self.members),
                "mapping": signatures + mapping,
                "summary": findings + self.record_listing(self.doc["record_layouts"]) + rows(
                    ["Business rule", "Program behavior", "Direct source"],
                    ([self.finding_link(row["rule"]), self.finding_link(row["program"]),
                      self.cite(row["source"][0]["path"], row["source"][0]["start"])] for row in self.doc["feature_associations"])),
                "maintenance": maintenance,
                "integration": self.findings(self.by_section["interfaces"], node) + self.picture("integration", "Integration relationships"),
                "naming": rows(["Source member", "Intended object", "Intended library", "Declaration"],
                               ([row["member"], row["object"], row["library"], self.cite(row["path"], row["line"])]
                                for row in model["runtime_settings"])),
                "security": security or paragraph(UNAVAILABLE),
                "conclusion": paragraph(f"This export contains {len(paths)} executable members and "
                                        f"{len(self.doc['record_layouts'])} declared layouts. Start with the business operation "
                                        "or implementing program, then use the linked rules, call sites, and data definitions "
                                        "to check change impact. Native behavior and semantic accuracy require independent verification.")
                               + list_items([Link("site-model.json", "Documentation structure and coverage"),
                                             Link("documentation.json", "Structured evidence and quality report"),
                                             Link("dependency-reconciliation.json", "Dependency reconciliation audit"),
                                             Link("maintenance-journeys.json", "Maintenance path audit")])}
        if self.canonical:
            data["programs"] += rows(["Executable member", "Responsibility", "Source"],
                ([self.member(row["path"]), row["component"]["role"] + ": " + row["component"]["responsibility"],
                  self.cite(row["path"], row["component"]["line"])] for row in self.canonical["components"] if row["component"]))
            data["programs"] += list_items([Link("operation-ownership.json", "Executable responsibility and operation ownership")])
        reference_claims = {"security": self.by_section["security"], "integration": self.by_section["interfaces"],
                            "summary": self.by_section["rules"] + self.by_section["database"],
                            "programs": self.by_section["programs"],
                            "global": self.by_section["architecture"]}
        for key, title in CONTRACT["reference"]:
            self.assess(node, key, title, key, reference_claims.get(key, []),
                        bool(data[key] and data[key] != paragraph(UNAVAILABLE)))
            node.add(key, title, data[key] or paragraph(UNAVAILABLE))
        if self.supporting_definitions:
            node.add("supporting_sql_views", "Supporting SQL view definitions", rows(["View", "File Reference", "Source"],
                ([Link(view["reference"], view["name"]), self.member(path), self.cite(path, view["start"])]
                 for path, definitions in self.supporting_definitions.items() for view in definitions)))

    def libraries(self, node):
        groups = defaultdict(list)
        for row in self.doc["inventory"]:
            if row["library"]:
                key = f'Library {row["library"]}'
            elif row["source_file"] or row["source_area"]:
                key = f'Export source area {row["source_area"] or row["source_file"]}'
            else:
                key = "Unassigned export members"
            groups[key].append(row)
        listing = []
        for label, members in sorted(groups.items()):
            key = "package_" + digest(label.encode())[:16]
            child = self.page(key, label, node)
            paths = {row["path"] for row in members}
            child.add(key + "_modules", "Related Business Modules",
                      list_items(Link(module["page"], module["name"]) for module in self.modules
                                 if paths.intersection(module["programs"])))
            child.add(key + "_members", "Package Members", rows(["Member", "Source file", "Kind", "Path"],
                      ([self.member(row["path"]), row["source_file"], row["kind"], row["path"]] for row in members)))
            self.source_contract(child, key + "_members", "library_member_inventory", available=True,
                                 reason="Reconciled to discovered export members.")
            dependencies = [edge for path in sorted(paths) for edge in self.edges[path]
                            if edge.get("resolved") and edge["resolved"] not in paths]
            child.add(key + "_dependencies", "References to Other Export Areas", self.edge_list(dependencies))
            listing.append([Link(child.url, label), len(members)])
        node.add("package_list", "Package List", paragraph("Libraries reflect export metadata. Source areas group unassigned members in the reference.")
                 + rows(["Library or source area", "Export members"], listing))
        self.assess(node, "package_list", "Library and Package List", "package_list", [], bool(listing))
        node.add("package_member_index", "Package Members Index",
                 rows(["Member", "Library or source area", "Kind"], (
                     [self.member(member["path"]), label, member["kind"]]
                     for label, member in sorted(((label, member) for label, items in groups.items() for member in items),
                                                 key=lambda record: (record[1]["member"].casefold(), record[1]["path"])))))
        self.source_contract(node, "package_member_index", "package_member_index", available=bool(listing),
                             reason="Alphabetical index of all discovered package members.")

    def structures(self, node):
        layouts = sorted(self.doc["record_layouts"], key=lambda row: (row["name"].casefold(), row["path"]))
        node.add("structure_list", "Data Structure List", self.record_listing(layouts) or paragraph(UNAVAILABLE))
        dsi_links = [Link("dsi_data_dictionary.html", "Data Dictionary"),
                     Link("dsi_interfaces.html", "Program and File Interface Reference"),
                     Link("dsi_field_lineage.html", "Field-Level Lineage Explorer"),
                     Link("data-structure-catalog.json", "Canonical data structure catalog"),
                     Link("interface-catalog.json", "Canonical interface catalog"),
                     Link("field-lineage.json", "Canonical field lineage"),
                     Link("data-relationship-validation.json", "DSI validation and unresolved items")]
        node.add("dsi_navigation", "Data and Interface Analysis", list_items(dsi_links))
        dictionary = self.page("dsi_data_dictionary", "Data Dictionary", node)
        structures = self.doc.get("data_structure_catalog", {}).get("structures", [])
        dictionary.add("dsi_structures", "Declared Structures and Fields",
                       rows(["Structure", "Kind", "Field", "Type", "Length", "Scale", "Declaration"],
                            ([Link(f'{file_key(row["path"])}.html', row["name"]), row["kind"], field["name"],
                              field.get("type") or "Not declared", field.get("length") or "Not declared",
                              field.get("scale") or "—", self.cite(row["path"], field["evidence"]["line"])]
                             for row in structures for field in row["fields"])))
        dictionary.add("dsi_structures_without_fields", "Structures Without Extracted Fields",
                       rows(["Structure", "Kind", "Source"],
                            ([Link(f'{file_key(row["path"])}.html', row["name"]), row["kind"],
                              self.cite(row["path"], row["line"])] for row in structures if not row["fields"])))
        dictionary.add("dsi_data_graph", "Data Structure Relationships",
                       self.picture("data-structures", "Declared data structure relationships"))
        interfaces_page = self.page("dsi_interfaces", "Program and File Interface Reference", node)
        interfaces = self.doc.get("interface_catalog", {}).get("interfaces", [])
        interfaces_page.add("dsi_interface_rows", "Discovered Interfaces",
                            rows(["Type", "Direction", "Caller / producer", "Target / structure", "Operation", "Mapping status", "Source"],
                                 ([row.get("type"), row.get("direction") or "Unspecified",
                                   self.member(row["caller"]) if row.get("caller") else ", ".join(
                                       self.members[p]["member"] for p in row.get("producer_consumers", []) if p in self.members),
                                   Link(f'{file_key(row.get("target_path", row.get("path")))}.html',
                                        row.get("structure_name") or row.get("target_path") or row.get("path"))
                                   if row.get("target_path", row.get("path")) in self.members else
                                   row.get("structure_name") or row.get("target_name") or "Unresolved",
                                   row.get("operation") or row.get("mechanism") or "—",
                                   row.get("mapping_status") or "Structure declared; runtime mapping not established",
                                   self.cite(row["path"], row["line"]) if row.get("path") else "Unavailable"]
                                  for row in interfaces)))
        interfaces_page.add("dsi_interface_limits", "Evidence and Runtime Limits",
                             paragraph("Declarations and deterministic source references do not prove runtime execution. "
                                       "Parameter mappings remain unresolved unless caller arguments and receiver declarations "
                                       "can be structurally matched; field-name similarity is not used."))
        lineage_page = self.page("dsi_field_lineage", "Field-Level Lineage Explorer", node)
        mappings = self.doc.get("field_lineage", {}).get("mappings", [])
        lineage_page.add("dsi_lineage_rows", "Source-Backed Field Uses",
                         rows(["Field", "Structure", "Program", "Variable", "Flow", "Qualification", "Evidence"],
                              ([Link(f'{file_key(row["source_member"])}.html', row["field"]),
                                row["source_member"], self.member(row["program"]), row.get("variable") or "Not resolved",
                                row["flow"], row["mapping_status"], self.cite(row["program"], row["program_line"])]
                               for row in mappings)))
        lineage_page.add("dsi_lineage_notice", "Lineage Scope",
                         paragraph("Mappings represent explicit extracted field references. They are partial unless each "
                                   "intermediate assignment, branch, interface boundary and destination is source-established."))
        self.assess(node, "structure_list", "Data Structure List", "structure_list", [], bool(layouts))
        index = self.page("structure_index", "Data Structure Index", node)
        index.add("alphabetical_structures", "Alphabetical Index", self.record_listing(layouts) or paragraph(UNAVAILABLE))
        hierarchy = self.page("structure_hierarchy", "Data Structure Hierarchy", node)
        nested = []
        for row in layouts:
            if row.get("parent"):
                nested.append([row["parent"], row["parent"], row["name"], self.cite(row["path"], row["line"])])
            for column in row["fields"]:
                parent = column.get("parent") or column.get("parent_field")
                if parent:
                    nested.append([row["name"], parent, column["name"], self.cite(row["path"], column["line"])])
        hierarchy.add("declared_hierarchy", "Declared Containment", rows(["Record", "Parent", "Field", "Source"], nested)
                      or paragraph("The export establishes record and field definitions. No further declared hierarchy was identified."))
        hierarchy.add("copybook_layouts", "Record Layout Dependencies", self.edge_list(edge for edge in self.doc["edges"]
                      if edge["category"] in {"copybook", "logical file base"}))

    def files(self, node):
        catalogue = self.page("file_list", "File List", node)
        file_members = self.page("file_members", "File Members", node)
        node.add("exported_sources", "Source Export", paragraph("File references identify declarations, usage, related business modules, and available original source."))
        catalogue.add("all_files", "Exported File List", rows(["Member", "Path", "Source area", "Type", "CCSID", "Source"],
                      ([self.member(row["path"]), row["path"], row["source_area"], row["kind"], row["ccsid"],
                        Link(f'{source_key(row["path"])}.html', "Source") if row["path"] in self.sources else "Unavailable"]
                       for row in self.doc["inventory"])))
        self.assess(catalogue, "all_files", "Exported File List", "all_files", [], bool(self.doc["inventory"]))
        all_symbols = [(path, symbol) for path, member in self.members.items() for symbol in member["symbols"]]
        for key, title, predicate in (
                ("all", "All", lambda row: True),
                ("functions", "Functions / Callable Entries", lambda row: row["kind"] in {
                    "Procedure", "Procedure interface", "Procedure division", "Program entry", "Prototype"}),
                ("variables", "Variables and Constants", lambda row: row["kind"] in {"Variable", "Constant", "Data item"}
                    or row["kind"].startswith("Field in "))):
            child = self.page("file_members_" + key, title, file_members)
            child.add("symbols_" + key, title, rows(["Name", "Type", "Source member", "Declaration"],
                      ([Link(f'{file_key(path)}.html#{symbol["id"]}', symbol["name"]), symbol["kind"],
                        self.member(path), self.cite(path, symbol["line"])] for path, symbol in sorted(
                            all_symbols, key=lambda item: (item[1]["name"].casefold(), item[0])) if predicate(symbol))))
        directories = {(): catalogue}
        directory_members = defaultdict(list)
        for row in self.doc["inventory"]:
            parts = PurePosixPath(row["path"]).parts[:-1]
            for depth in range(1, len(parts) + 1):
                prefix = parts[:depth]
                if prefix not in directories:
                    heading = "/".join(prefix)
                    directories[prefix] = self.page("directory_" + digest(heading.encode())[:24],
                                                     "Directory · " + heading, directories[prefix[:-1]])
            directory_members[parts].append(row)
            self.file(row, directories[parts])
        for parts, members in directory_members.items():
            if parts:
                page = directories[parts]
                page.add(page.key + "_members", "Export Contents", rows(["Member", "Type", "Repository path"],
                         ([self.member(row["path"]), row["kind"], row["path"]] for row in members)))

    def file(self, row, parent):
        path = row["path"]
        key = file_key(path)
        member = self.members[path]
        node = self.page(key, f'{row["member"]} File Reference', parent)
        source = None
        symbols = member["symbols"]
        if path in self.sources:
            source = self.page(source_key(path), f'{row["member"]} Source Code', node)
            declarations = defaultdict(dict)
            for symbol in symbols:
                declarations[symbol["line"]][symbol["id"]] = Link(f'{node.url}#{symbol["id"]}', symbol["name"]).html()
            lines = "\n".join(f'<div id="L{number}"><a class="lineno" href="#L{number}">{number}</a> {highlighted(line)} '
                            + " ".join(declarations[number].values()) + "</div>" for number, line in self.sources[path].items())
            source.add(source.key + "_listing", "Source Listing", paragraph(path) + list_items([Link(node.url, "File reference")])
                       + f'<div class="fragment ibmi-code">{lines}</div>')
        self.source_contract(node, key + "_header", "file_reference_identity", available=True,
                             reason="Reconciled to the source export inventory.")
        node.add(key + "_header", "File Reference Header", paragraph(path) + rows(
                 ["Member", "Kind", "Declared library", "Source file", "Encoding", "CCSID", "Lines", "Source hash"],
                 [[row["member"], row["kind"], row["library"], row["source_file"], row["encoding"], row["ccsid"],
                   row["line_count"], row["sha256"]]]) + rows(
                 ["Intended object", "Intended library", "Declaration"],
                 ([entry["object"], entry["library"], self.cite(entry["path"], entry["line"])]
                  for entry in self.build_targets[path])))
        if source:
            self.source_contract(source, source.key + "_listing", "authorized_source_browsing", available=True,
                                 reason="Original source identity with policy-projected line anchors.")
        else:
            self.source_contract(node, key + "_source", "authorized_source_browsing", available=False,
                                 reason="This file has no browsable text in the approved source projection.")
        found = [self.claims[item["id"]] for item in member["claims"] if item["id"] in self.claims
                 and self.claims[item["id"]].get("origin") != "dependency index"]
        node.add(key + "_description", "Detailed Description", self.findings(
                 [item for item in found if item["section"] not in {"inventory", "rules", "programs"}], node) or paragraph(UNAVAILABLE))
        if self.calculation_sites[path]:
            node.add(key + "_calculations", "Business Logic and Calculations",
                     self.calculation_content({path}, self.calculation_notes[path]))
        out, incoming = self.edges[path], self.incoming[path]
        includes = [edge for edge in out if edge["category"] == "copybook"]
        node.add(key + "_includes", "Includes and Copybooks", self.edge_list(includes))
        if includes:
            self.module_diagrams[key + "_includes_graph"] = self.graph(includes)
            node.add(key + "_include_diagram", "Include Dependency Graph", self.picture(key + "_includes_graph", "Include dependencies"))
        included_by = [edge for edge in incoming if edge["category"] == "copybook"]
        if included_by:
            self.module_diagrams[key + "_included_by"] = self.graph(included_by)
            node.add(key + "_included_by_diagram", "Included By Dependency Graph", self.picture(key + "_included_by", "Including members"))
        node.add(key + "_symbols", "Programs, Functions, Variables and Constants", rows(
                 ["Name", "Declaration type", "Evidence"], ([row["name"], row["kind"], self.cite(path, row["line"])] for row in symbols))
                 + "".join(f'<span id="{esc(ident)}"></span>' for ident in dict.fromkeys(s["id"] for s in symbols)) + self.contracts([path]))
        node.add(key + "_parameters", "Callable Parameters", rows(
                 ["Entry", "Position", "Parameter", "Declared type", "Passing", "Direction", "Declaration"],
                 ([contract["name"], number, param["name"], param.get("type"), param.get("passing"),
                   param.get("direction") or param.get("direction_evidence"),
                   self.cite(param.get("declaration_path", path), param.get("declaration_line", param["line"]))]
                  for contract in member["contracts"] for number, param in enumerate(contract["parameters"], 1))))
        node.add(key + "_impact", "Change Impact and Callers", self.object_list(member["impact"]))
        for layout in self.layouts[path]:
            detail = rows(["Field", "Type", "Declared size", "Scale", "Screen position", "Attributes", "Source"],
                          ([field["name"], field.get("type"), field.get("length") or field.get("size"), field.get("scale"),
                            field.get("position"), field.get("attributes") or field.get("direction"),
                            self.cite(path, field["line"])] for field in layout["fields"]))
            used = self.field_table(self.usage_by_layout[layout["id"]])
            keys = list_items(key["name"] for key in layout.get("keys", []) if isinstance(key, dict) and key.get("name"))
            if keys:
                detail += "<h4>Declared access keys</h4>" + keys
            self.source_contract(node, layout["id"], layout["id"], available=True,
                                 reason="Declared structure and field rows are indexed with original source positions.")
            node.add(layout["id"], f'Data Structure or Record Definition · {layout["name"]}',
                     (detail or paragraph(UNAVAILABLE)) + used)
        for topic, kind, title in (("processing", "programs", "Functional Processing"), ("rules", "rules", "Business Rules")):
            semantic = [item for item in found if item["section"] == kind]
            anchor = f"{key}_{topic}"
            if row["kind"] in PROGRAMS:
                self.assess(node, topic, title, anchor, semantic)
            node.add(anchor, title, self.findings(semantic, node))
        node.add(key + "_database", "Database Dependencies", self.access_table(self.access[path]))
        for view in self.supporting_definitions.get(path, []):
            node.add(view["id"], f'SQL view definition · {view["name"]}',
                     paragraph(view["qualification"]) + rows(["Projection", "Filter"],
                        [[view["projection"] or "See source", view["predicate"] or "No top-level WHERE clause"]])
                     + list_items([self.cite(path, view["start"]), self.cite(path, view["end"])])
                     + (list_items([Link(f'{node.url}#{key}_calculations', "Calculation documentation")])
                        if view["calculation_sites"] else ""))
        program = self.doc["developer_maintenance"]["programs"].get(path, {})
        node.add(key + "_transactions", "Source-observed transaction control",
                 rows(["Statement", "Evidence"], ([site["operation"], self.cite(path, site["line"])]
                                                 for site in program.get("transaction_sites", []))))
        node.add(key + "_dependencies", "Program Dependencies", self.edge_list([*out, *incoming]))
        for direction, edges in (("call", out), ("caller", incoming)):
            calls = [edge for edge in edges if edge["category"] in {"program call", "program invocation"}]
            if calls:
                graph = key + "_" + direction + "_graph"
                self.module_diagrams[graph] = self.graph(calls)
                node.add(graph, direction.capitalize() + " Graph", self.picture(graph, direction.capitalize() + " relationships"))
        node.add(key + "_modules", "Related Business Modules", list_items(Link(module["page"], module["name"])
                 for module in self.modules if path in module["programs"]))
        node.add(key + "_source", "Source Code", list_items([Link(source.url, "Browse source lines")]) if source else
                 paragraph("No browsable text is available for this exported member under the source evidence policy."))

    def graph(self, edges):
        from .assembly import dot_source

        connections = {(row["path"], row.get("resolved") or row.get("target"), row["category"]) for row in edges}
        connections = {(left, right, kind) for left, right, kind in connections if left and right}
        nodes = {name: "n" + digest(name.encode())[:20] for name in sorted({name for e in connections for name in e[:2]})}
        return dot_source({"nodes": [{"id": key, "member": Path(name).name, "path": name, "kind": "", "library": "",
                                      "url": f"{file_key(name)}.html" if name in self.members else None}
                                     for name, key in nodes.items()],
                           "connections": [{"source": nodes[a], "target": nodes[b], "type": kind}
                                           for a, b, kind in sorted(connections)]}).encode()


def render_doxygen(site, root, doxygen, dot, assets, *, prepare_only=False, approved_dox=None):
    pages = site.build()
    staging = root / "doxygen-input"
    staging.mkdir()
    for name, raw in site.module_diagrams.items():
        assets[f"{name}.dot"] = raw
        if dot:
            (root / f"{name}.dot").write_bytes(raw)
            run_renderer([dot, "-Tsvg", f"{name}.dot", "-o", f"{name}.svg"], root)
            assets[f"{name}.svg"] = (root / f"{name}.svg").read_bytes()
    def doxygen_title(value):
        return esc(" ".join(value.split())).replace("*/", "*&#47;").replace("@", "&#64;").replace("\\", "&#92;")

    dox_parts = []
    for page in pages.values():
        title = doxygen_title(page.title)
        # Escape an initial section number so Doxygen renders it as heading text.
        title = re.sub(r"^(\d+)\.(?= )", r"\1\\.", title)
        heading = f"@mainpage {title}" if page.key == "index" else f"@page {page.key} {title}"
        lines = ["/**", heading, ""]
        if page.key == "index" and getattr(site, "readiness", None):
            label = "Partial documentation" if site.readiness == "PARTIAL_ONLY" else "Operationally complete with limitations"
            lines.extend([f"@note {label}. Semantic accuracy requires review. See pre-a3-completeness.json.", ""])
        for key, title, body, level in page.sections:
            command = "section" if level == 1 else "subsection"
            safe_body = body.replace("*/", "*&#47;").replace("@", "&#64;").replace("\\", "&#92;")
            lines.extend([f'@{command} {key} {doxygen_title(title)}', "@htmlonly", safe_body, "@endhtmlonly", ""])
        relation = "ref" if page.key == "index" else "subpage"
        lines.extend(f"- @{relation} {child.key}" for child in page.children)
        lines.append("*/")
        dox_parts.append("\n".join(lines))
    dox_path = staging / "documentation.dox"
    generated_dox = "\n\n".join(dox_parts).encode("utf-8")
    dox_bytes = generated_dox if approved_dox is None else approved_dox
    if not isinstance(dox_bytes, bytes) or not dox_bytes or len(dox_bytes) > 8_000_000:
        raise ValueError("The reviewed Doxygen source must be a non-empty file no larger than 8 MB.")
    try:
        dox_text = dox_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError("The reviewed Doxygen source must be valid UTF-8.") from exc
    if "@mainpage" not in dox_text or "\x00" in dox_text:
        raise ValueError("The reviewed Doxygen source must contain the generated @mainpage and no NUL bytes.")
    dox_path.write_bytes(dox_bytes)
    assets["doxygen-page-map.json"] = encode({
        "schema": "doxygen-page-map/v1",
        "pages": [{"page_key": page.key, "title": page.title,
                   "dox": "doxygen-input/documentation.dox",
                   "html": page.url,
                   "sections": [{"anchor": key, "title": title} for key, title, _, _ in page.sections]}
                  for page in pages.values()],
    })
    style = b".ibmi-code{overflow:auto;white-space:pre;font-family:monospace} .ibmi-code .lineno{display:inline-block;min-width:4em;text-align:right} article{margin-bottom:1.5em} .source-citations{font-size:.9em} .ibmi-diagram{width:100%;min-height:18rem;border:0}"
    (root / "ibmi.css").write_bytes(style)
    layout = ElementTree.Element("doxygenlayout", version="1.0")
    navigation = ElementTree.SubElement(layout, "navindex")
    ElementTree.SubElement(navigation, "tab", type="mainpage", visible="yes", title=pages["index"].title)

    def add_branch(parent, page):
        tab = ElementTree.SubElement(parent, "tab", type="usergroup" if page.children or page.sections else "user",
                                     visible="yes", url=page.url, title=page.title)
        section = tab
        for key, title, _, level in page.sections:
            if level == 1:
                section = ElementTree.SubElement(tab, "tab", type="usergroup", visible="yes",
                                                 url=f"{page.url}#{key}", title=title)
            else:
                ElementTree.SubElement(section, "tab", type="user", visible="yes", url=f"{page.url}#{key}", title=title)
        for child in page.children:
            add_branch(tab, child)

    for page in pages["index"].children:
        add_branch(navigation, page)
    assets["DoxygenLayout.xml"] = ElementTree.tostring(layout, encoding="utf-8", xml_declaration=True)
    (root / "DoxygenLayout.xml").write_bytes(assets["DoxygenLayout.xml"])
    project_title = " ".join(site.application_name.split()).translate(str.maketrans({'"': "'", "\\": "/", "<": "", ">": ""}))
    config = f'''PROJECT_NAME = "{project_title}"
INPUT = doxygen-input
FILE_PATTERNS = *.dox
GENERATE_HTML = YES
HTML_OUTPUT = site
GENERATE_LATEX = NO
GENERATE_TREEVIEW = YES
FULL_SIDEBAR = YES
HTML_COLORSTYLE = LIGHT
HTML_EXTRA_STYLESHEET = ibmi.css
LAYOUT_FILE = DoxygenLayout.xml
SEARCHENGINE = YES
SERVER_BASED_SEARCH = NO
QUIET = YES
WARN_IF_UNDOCUMENTED = NO
'''
    (root / "Doxyfile").write_text(config, encoding="utf-8")
    assets["Doxyfile"] = config.encode()
    if prepare_only:
        return {"dox_path": str(dox_path.resolve()), "dox_sha256": digest(dox_bytes),
                "dox_bytes": dox_bytes, "dox_relative_path": "doxygen-input/documentation.dox"}
    run_renderer([doxygen, "Doxyfile"], root)
    html = root / "site"
    assets.update((file.relative_to(html).as_posix(), file.read_bytes()) for file in html.rglob("*") if file.is_file())
    assets.update({f"doxygen-input/{file.name}": file.read_bytes() for file in staging.glob("*.dox")})
    site_model = {"schema": CONTRACT["schema"], "entry": "index.html", "application_title": site.application_name,
        "modules": [{**row, "operations": site.operations_by_module[row["id"]]} for row in site.modules],
        "pages": [{"title": p.title, "path": p.url, "children": [child.url for child in p.children],
                   "sections": [{"anchor": key, "title": title} for key, title, _, _ in p.sections]} for p in pages.values()],
        "files": [{"path": path, "reference": f"{file_key(path)}.html",
                   "source": f"{source_key(path)}.html" if path in site.sources else None} for path in site.members]}
    definitions = [view for group in site.supporting_definitions.values() for view in group]
    if site.canonical:
        site_model["executable_responsibilities"] = site.canonical["components"]
        site_model["operation_aliases"] = site.operation_aliases
        site_model["supporting_definitions"] = definitions
    if site.rule_catalog["rules"] or site.rule_catalog["program_observations"]:
        from .business_rules import validate_catalog

        assets["business-rule-catalog.json"] = encode(site.rule_catalog)
        assets["application-agnostic-audit.json"] = (ROOT / "blueprints/golden/application-agnostic-audit.json").read_bytes()
        assets["business-rule-validation.json"] = encode(validate_catalog(
            site.rule_catalog, site.doc["rules"], assets, site.sources, {m["id"] for m in site.modules},
            {o["id"] for o in site.operation_records.values() if "module_id" in o}, site.functional_workflows,
            lambda path, line: f"{source_key(path)}.html#L{line}"))
        site_model["business_rule_index"] = site.rule_catalog["entry"]
    if site.functional_workflows:
        from .workflow_prerequisites import validate_publication

        site_model["functional_workflows"] = [{"id": row["id"], "page": f'{row["id"]}.html',
                                              "operation": row["operation"], "module": row["module"],
                                              **site.workflow_publication[row["id"]]}
                                             for row in site.functional_workflows]
        contracts = {
            "application": [{"id": row["id"], "status": row["status"]} for row in site.workflows_by_operation[None]],
            "modules": [{"id": module["id"], "workflow_ids": [row["id"] for row in site.functional_workflows
                         if row["module"] == module["id"]],
                         "applicability": "applicable" if any(row["module"] == module["id"] for row in site.functional_workflows)
                         else "applicability undetermined",
                         "status": next(row["status"] for row in site.contracts_assessed if row["id"] == module["id"] + ":workflow")}
                        for module in site.modules],
            "operations": [{"id": record["id"], "workflow_ids": record["workflow_ids"],
                            "status": "evidence qualified" if record["workflow_ids"] and all(
                                site.workflows_by_id[ident]["status"] == "evidence qualified" for ident in record["workflow_ids"])
                            else "applicable but incomplete" if record["workflow_ids"] else "applicable with missing authored content"}
                           for record in site.operation_records.values()],
            "workflows": [{**row, "page": f'{row["id"]}.html', **site.workflow_publication[row["id"]],
                            **({"triggers": [note["trigger"]], "outcome": " ".join(item["text"] for item in note["outcomes"]
                                                                                   if item["kind"] in {"success", "query result"}),
                                "narrative": note} if (note := site.workflow_narratives.get(row["id"])) else {})}
                           for row in site.functional_workflows],
            "narrative_coverage": [{"id": row["id"], "status": "evidence qualified" if row["id"] in site.workflow_narratives
                                    else "applicable with missing authored content" if row["graph"] else "applicability undetermined"}
                                   for row in site.functional_workflows],
            "supporting_definitions": [{"id": view["id"], "reference": view["reference"], "status": "not applicable",
                                        "basis": "A SQL view definition provides no runtime entry trigger."} for view in definitions],
            "validation": "Source control structure and coordinates; independent semantic validation is benchmark-scoped.",
        }
        assets["workflow-contracts.json"] = encode(contracts)
        validation = validate_publication(site.workflow_projection, contracts["workflows"], site_model["functional_workflows"],
                                          assets, lambda path, line: f'{source_key(path)}.html#L{line}'
                                          if line in site.sources.get(path, {}) else None,
                                          source_lines=site.sources)
        assets["workflow-prerequisite-validation.json"] = encode(validation)
    assets["site-model.json"] = encode(site_model)
    assets["site-contract.json"] = encode(CONTRACT)
    assets["output-contract-completeness.json"] = encode({
        "schema": CONTRACT["schema"], "contracts": site.contracts_assessed,
        "counts": dict(Counter(row["status"] for row in site.contracts_assessed)),
        "independent_semantic_validation": "not validated",
    })
    per_site = defaultdict(list)
    for notes in site.calculation_notes.values():
        for note in notes:
            for ident in note["sites"]:
                per_site[ident].append(note)
    calculation_ownership = {}
    if site.canonical:
        for entries in site.calculation_sites.values():
            for entry in entries:
                ident = entry["id"]
                operations = [op["id"] for op in site.operation_records.values()
                              if any(note["id"] in op["calculations"] for note in per_site[ident])]
                definitions_for_site = [view["id"] for view in definitions if ident in view["calculation_sites"]] if not operations else []
                classification = ("operation" if operations else "supporting SQL definition" if definitions_for_site else "unresolved")
                calculation_ownership[ident] = {"operation_owners": operations, "supporting_owners": definitions_for_site,
                    "ownership_status": classification,
                    **({"ownership_limitation": "The source expression is indexed, but no unique canonical operation or supporting definition was established."}
                       if classification == "unresolved" else {})}
    assets["calculation-contracts.json"] = encode({
        "modules": [row for row in site.contracts_assessed if row["topic"] == "calculations"],
        **({"supporting_definitions": [{**view, "applicability": "source evidenced" if view["calculation_sites"] else "not applicable",
                                        "uncovered_sites": [ident for ident in view["calculation_sites"]
                                                            if not any(not note["missing_detail"] for note in per_site[ident])]}
                                       for view in definitions]} if site.canonical else {}),
        "sites": [{**entry, "status": "evidence qualified" if any(not note["missing_detail"] for note in per_site[entry["id"]])
                   else "incomplete" if per_site[entry["id"]] else "missing authored documentation",
                   "documentation": [note["id"] for note in per_site[entry["id"]]],
                   **calculation_ownership.get(entry["id"], {}),
                   "control_validation": "source checked" if any(note.get("source_control") for note in per_site[entry["id"]])
                   else "not independently validated",
                   "reference": f'{file_key(entry["path"])}.html#{file_key(entry["path"])}_calculations',
                   "source": f'{source_key(entry["path"])}.html#L{entry["line"]}'}
                  for entries in site.calculation_sites.values() for entry in entries],
        "limitations": site.doc.get("calculation_gaps", []),
        "control_validation_scope": "Exact control structures and citations are checked for targeted notes.",
        "independent_semantic_validation": "not validated",
    })
    assets["maintenance-journeys.json"] = encode({
        "entries": [{**journey, "structural_path_present": complete_journey(journey)} for journey in site.journeys],
        "end_to_end": "not validated",
    })
    assets["operation-ownership.json"] = encode({
        "modules": [{"id": module["id"], "name": module["name"], "operations": module["operations"]}
                    for module in site_model["modules"]],
        **({"executable_responsibilities": site.canonical["components"], "operation_aliases": site.operation_aliases,
            "supporting_definitions": definitions,
            "consolidated_proposals": site.canonical.get("merged", []),
            "unmapped_conditional_calls": site.canonical["unmapped_dispatch"], "ownership_issues": site.canonical["issues"]}
           if site.canonical else {}),
        "independent_semantic_validation": "not validated",
    })
    if not all(page.url in assets for page in pages.values()) or "navtreedata.js" not in assets:
        raise RuntimeError("Doxygen output is missing a page or the native navigation tree.")
    validate_navigation(assets, site_model)
    validate_diagram_links(assets)


def validate_diagram_links(assets):
    from .assembly import AssetLinks

    checked = 0
    pages = {}
    for name, data in assets.items():
        if not name.endswith(".svg"):
            continue
        for node in ElementTree.fromstring(data).iter("{http://www.w3.org/2000/svg}a"):
            link = node.get("{http://www.w3.org/1999/xlink}href") or node.get("href")
            if not link:
                continue
            path, _, anchor = link.partition("#")
            if path not in assets or not path.endswith(".html"):
                raise ValueError(f"Invalid diagram link in {name}: {link}")
            if anchor:
                if path not in pages:
                    pages[path] = AssetLinks(assets[path]).ids
                if anchor not in pages[path]:
                    raise ValueError(f"Invalid diagram anchor in {name}: {link}")
            checked += 1
    assets["diagram-links.json"] = encode({"verified_links": checked})


def validate_navigation(assets, site_model):
    from .assembly import AssetLinks

    def array(asset, variable):
        text = assets[asset].decode("utf-8")
        match = re.search(r"\b(?:var|let|const)\s+" + re.escape(variable) + r"\s*=\s*(?=\[)", text)
        if not match:
            raise ValueError("Doxygen navigation is missing an expected entry array.")
        return json.JSONDecoder().raw_decode(text[match.end():])[0]

    targets, branches = set(), set()

    def visit(nodes):
        for _, target, children in nodes:
            if target:
                targets.add(target)
            if isinstance(children, list):
                visit(children)
            elif isinstance(children, str) and children not in branches:
                branches.add(children)
                visit(array(f"{children}.js", children))

    tree = array("navtreedata.js", "NAVTREE")
    root_order = [target for _, target, _ in tree[0][2]]
    if root_order != [site_model["entry"], *site_model["pages"][0]["children"]]:
        raise ValueError("The rendered navigation does not expose all primary categories at the project root.")
    visit(tree)
    expected = {page["path"] for page in site_model["pages"]}
    if expected - targets or not any(name.startswith("search/all_") for name in assets):
        raise ValueError("A business reference page or the native search index is missing from navigation.")
    anchors = {name: AssetLinks(assets[name]).ids for name in expected}
    sections = {f'{page["path"]}#{section["anchor"]}' for page in site_model["pages"] for section in page["sections"]}
    contract_locations = {row["location"] for row in json.loads(assets["output-contract-completeness.json"])["contracts"]
                          if row["location"]}
    journeys = json.loads(assets["maintenance-journeys.json"])["entries"]
    journey_locations = {row[key] for row in journeys for key in
                         ("entry", "module", "operation", "workflow", "rule", "processing_block", "program", "source") if row.get(key)}
    journey_locations.update(target for row in journeys for target in row.get("data", []))
    calculations = json.loads(assets["calculation-contracts.json"])["sites"]
    calculation_targets = {row[key] for row in calculations for key in ("reference", "source")}
    for target in sections | targets | contract_locations | journey_locations | calculation_targets:
        path, _, fragment = target.partition("#")
        if path not in assets or fragment and path in anchors and fragment not in anchors[path]:
            raise ValueError(f"Doxygen navigation has an invalid destination: {target}")
    assets["reference-conformance.json"] = encode({"schema": CONTRACT["schema"], "verified_pages": len(expected),
        "verified_section_anchors": len(sections), "navigation_destinations": len(targets), "lazy_branches": len(branches),
        "search_index": True, "root_order": root_order,
        "source_references": len(site_model["files"]),
        "browsable_source_members": sum(bool(row["source"]) for row in site_model["files"])})
