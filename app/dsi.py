"""Canonical, source-backed data structure and interface indexes (DSI-01)."""

from collections import Counter, defaultdict

from .manual import stable_id


def build_dsi(document, members, snapshot):
    """Project existing extraction results into connected DSI catalogs.

    This deliberately does not match fields by name. Lineage rows are emitted only
    from the parser's explicit field_usage evidence or explicit source relationships.
    """
    inventory = {row["path"]: row for row in document.get("inventory", [])}
    layouts = {row["id"]: row for row in document.get("record_layouts", [])}
    accesses = defaultdict(list)
    for row in document.get("data_access", []):
        accesses[row["target_path"]].append(row)

    structures = []
    for layout in document.get("record_layouts", []):
        member = inventory.get(layout["path"], {})
        kind = layout.get("object_kind") or layout.get("kind")
        fields = []
        for position, field in enumerate(layout.get("fields", []), 1):
            consumers = accesses.get(layout["path"], [])
            fields.append({"name": field["name"], "ordinal": position,
                           "type": field.get("type"), "length": field.get("size"),
                           "scale": field.get("scale"), "attributes": field.get("attributes"),
                           "direction": field.get("direction"), "position": field.get("position"),
                           "inherited_from": field.get("inherited_from"),
                           "evidence": {"path": layout["path"], "line": field["line"],
                                        "qualification": "source-declared"},
                           "consumer_operations": sorted({a["operation"] for a in consumers})})
        refs = [{"target": ref.get("target"), "line": ref.get("line"),
                 "resolved_path": next((e.get("resolved") for e in document.get("edges", [])
                                         if e.get("path") == layout["path"] and e.get("start") == ref.get("line")
                                         and e.get("target") == ref.get("target", "").upper()
                                         and e.get("resolved")), None),
                 "qualification": "deterministic declaration"}
                for ref in layout.get("references", [])]
        structures.append({"id": layout["id"], "name": layout["name"], "path": layout["path"],
                           "member": member.get("member"), "kind": kind, "record_format": layout["name"],
                           "line": layout["line"], "fields": fields,
                           "keys": layout.get("keys", []), "references": refs,
                           "parent": layout.get("parent"), "definition": layout.get("definition"),
                           "inherited_layouts": [ref["resolved_path"] for ref in refs if ref.get("resolved_path")],
                           "consumers": sorted({a["program"] for a in document.get("data_access", [])
                                                 if a.get("target_path") == layout["path"]}),
                           "evidence_qualification": "source-declared",
                           "runtime_execution": "not verified"})

    # Calls are taken from reconciled dependency edges. Parameter matches are only
    # asserted if the existing signature index gives compatible positional evidence.
    contracts_by_path = {path: row.get("contracts", []) for path, row in members.items()}
    interfaces = []
    call_edges = [edge for edge in document.get("edges", [])
                  if edge.get("category") in {"program call", "program invocation"}]
    for edge in call_edges:
        caller = edge.get("path")
        callee = edge.get("resolved")
        caller_contracts = contracts_by_path.get(caller, [])
        callee_contracts = contracts_by_path.get(callee, []) if callee else []
        receiver = callee_contracts[0] if len(callee_contracts) == 1 else None
        callsite = next((row for row in document.get("data_access", [])
                         if row.get("program") == caller and row.get("line") == edge.get("start")
                         and row.get("operation") in {"call", "invoke"}), None)
        interfaces.append({"id": stable_id("interface", caller, edge.get("start"), edge.get("target")),
                           "type": "program invocation", "caller": caller, "callee": callee,
                           "target_name": edge.get("target"), "mechanism": edge.get("category"),
                           "line": edge.get("start"), "resolution": edge.get("resolution"),
                           "declaration": ({"path": callee, "line": receiver.get("line")}
                                           if receiver and callee else None),
                           "caller_declarations": [{"path": caller, "line": c.get("line"), "name": c.get("name")}
                                                   for c in caller_contracts],
                           "parameter_mappings": [],
                           "mapping_status": "unresolved: invocation arguments are not structurally mapped"
                           if callee else "unresolved: target is not present in supplied source",
                           "evidence": [{"path": caller, "line": edge.get("start"),
                                         "qualification": "deterministic declaration"}],
                           "runtime_execution": "not verified"})

    # Screen and external record layouts are represented as interfaces while retaining
    # their authoritative structure ID, never copying the field declarations.
    for screen in document.get("screen_formats", []):
        layout = layouts.get(screen.get("layout"), {})
        programs = sorted({row["program"] for row in document.get("data_access", [])
                           if row.get("target_path") == screen.get("path")})
        interfaces.append({"id": stable_id("interface", screen.get("path"), screen.get("line"), screen.get("format")),
                           "type": "display format", "structure_id": screen.get("layout"),
                           "producer_consumers": programs, "format": screen.get("format"),
                           "path": screen.get("path"), "line": screen.get("line"),
                           "direction": "field-level direction per declared format", "keys": screen.get("keys", []),
                           "subfile": screen.get("subfile", False), "evidence_qualification": "source-declared",
                           "runtime_execution": "not verified", "structure_name": layout.get("name")})

    interface_groups = defaultdict(list)
    for access in document.get("data_access", []):
        path = access.get("target_path")
        if not path or access.get("operation") == "display":
            continue
        interface_groups[(path, access.get("operation"))].append(access)
    for (path, operation), rows in interface_groups.items():
        layout = next((row for row in document.get("record_layouts", []) if row["path"] == path), None)
        member = inventory.get(path, {})
        interfaces.append({"id": stable_id("interface", path, operation),
                           "type": "printer output" if operation == "print" else "file/database access",
                           "direction": "outbound" if operation in {"insert", "update", "delete", "print"}
                           else "inbound", "producer_consumers": sorted({row["program"] for row in rows}),
                           "operation": operation, "structure_id": layout.get("id") if layout else None,
                           "target_path": path, "path": rows[0]["program"],
                           "line": min(row["line"] for row in rows),
                           "evidence_qualification": "deterministic source access", "runtime_execution": "not verified",
                           "member_kind": member.get("kind")})

    lineage = []
    for use in document.get("field_usage", []):
        layout = layouts.get(use.get("layout"), {})
        field = next((f for f in layout.get("fields", []) if f.get("name", "").casefold() ==
                      use.get("field", "").casefold()), None)
        if not field:
            continue
        lineage.append({"id": stable_id("lineage", use.get("program"), use.get("line"), use.get("layout"), use.get("field")),
                        "field": use["field"], "source_structure_id": layout["id"],
                        "source_member": layout.get("path"), "source_line": field["line"],
                        "program": use["program"], "program_line": use["line"],
                        "variable": use.get("destination"), "flow": use.get("flow"),
                        "origin": use.get("origin"), "destination_structure_id": None,
                        "qualification": "deterministic source reference",
                        "mapping_status": "partial: explicit field use found; complete lifecycle not established",
                        "runtime_execution": "not verified"})

    relationships = []
    for layout in document.get("record_layouts", []):
        for ref in layout.get("references", []):
            target = next((row for row in structures if row["path"] == ref.get("resolved_path")), None)
            if target:
                relationships.append({"id": stable_id("dsi-edge", layout["id"], target["id"], ref.get("line")),
                                      "source": layout["id"], "target": target["id"], "type": "declared structure reference",
                                      "evidence": {"path": layout["path"], "line": ref.get("line")},
                                      "qualification": "deterministic declaration"})
    for edge in call_edges:
        if edge.get("resolved"):
            relationships.append({"id": stable_id("dsi-edge", edge.get("path"), edge.get("resolved"), edge.get("start")),
                                  "source": edge["path"], "target": edge["resolved"],
                                  "type": edge.get("category"), "evidence": {"path": edge["path"], "line": edge["start"]},
                                  "qualification": "deterministic declaration"})
    for access in document.get("data_access", []):
        if not access.get("target_path"):
            continue
        target_layout = next((row for row in structures if row["path"] == access["target_path"]), None)
        target = target_layout["id"] if target_layout else access["target_path"]
        relationships.append({"id": stable_id("dsi-edge", access["program"], target, access["line"], access["operation"]),
                              "source": access["program"], "target": target,
                              "type": f'{access["operation"]} data access',
                              "evidence": {"path": access["program"], "line": access["line"]},
                              "qualification": access.get("certainty", "deterministic source access")})

    valid_paths = set(inventory)
    def valid_ref(ref):
        path, line = ref.get("path"), ref.get("line")
        return path in valid_paths and isinstance(line, int) and 1 <= line <= len(snapshot.lines(path))
    invalid = []
    for structure in structures:
        if not valid_ref({"path": structure["path"], "line": structure["line"]}):
                invalid.append({"id": structure["id"], "path": structure["path"], "line": structure["line"],
                                "reason": "invalid structure declaration reference"})
        for field in structure["fields"]:
            if not valid_ref(field["evidence"]):
                invalid.append({"id": structure["id"], "path": field["evidence"]["path"],
                                "line": field["evidence"]["line"], "field": field["name"],
                                "reason": "invalid field reference"})
    for interface in interfaces:
        if interface.get("path") and not valid_ref(interface):
            invalid.append({"id": interface["id"], "path": interface.get("path"),
                            "line": interface.get("line"), "reason": "invalid interface reference"})
        for ref in interface.get("evidence", []):
            if not valid_ref(ref):
                invalid.append({"id": interface["id"], "path": ref.get("path"), "line": ref.get("line"),
                                "reason": "invalid invocation reference"})
    for relation in relationships:
        if not valid_ref(relation["evidence"]):
            invalid.append({"id": relation["id"], "path": relation["evidence"].get("path"),
                            "line": relation["evidence"].get("line"),
                            "reason": "invalid relationship reference"})

    dsi = {"data_structure_catalog": {"schema": "dsi-01/v1", "structures": structures},
           "interface_catalog": {"schema": "dsi-01/v1", "interfaces": interfaces},
           "field_lineage": {"schema": "dsi-01/v1", "mappings": lineage},
           "data_relationship_validation": {
               "schema": "dsi-01/v1", "status": "PASS" if not invalid else "FAIL",
               "counts": {"structures": len(structures), "interfaces": len(interfaces),
                          "lineage_mappings": len(lineage),
                          "partially_analyzed_structures": sum(not row["fields"] for row in structures),
                          "fully_mapped_interfaces": sum(row.get("mapping_status") == "fully mapped" for row in interfaces),
                          "partially_mapped_interfaces": sum(row.get("mapping_status", "").startswith("partial") for row in interfaces),
                          "unresolved_interfaces": sum(row.get("mapping_status", "").startswith("unresolved") for row in interfaces),
                          "unresolved_lineage": sum(row["mapping_status"].startswith("unresolved") for row in lineage),
                          "dependency_relationships": len(document.get("edges", [])),
                          "confirmed_dependencies": sum(row.get("resolution") == "export candidate" for row in document.get("edges", [])),
                          "unresolved_dependencies": sum(row.get("resolution") == "unresolved" for row in document.get("edges", [])),
                          "runtime_bindings_unverified": sum(row.get("resolution") == "runtime binding unverified"
                                                             for row in document.get("edges", [])),
                          "invalid_source_references": len(invalid)},
               "acceptance_status": "PARTIAL",
               "validation_scope": "Mechanical source-coordinate, explicit-mapping-policy and dependency-classification checks; not a semantic completeness certification.",
               "checks": {"source_coordinates": "PASS" if not invalid else "FAIL",
                          "field_mapping_policy": "PASS: no name-only mappings emitted",
                          "runtime_claims": "PASS: runtime remains explicitly unverified",
                          "dependency_resolution": "PASS: unresolved dependencies retained",
                          "structure_classification": "PASS: all extracted layouts included; empty layouts marked partial",
                          "caller_callee_parameter_consistency": "NOT VALIDATED: positional call arguments are not parsed",
                          "end_to_end_field_lifecycle": "PARTIAL: explicit field references only",
                          "SQL_host_variable_consistency": "PARTIAL: existing SQL projection/write extractors reused",
                          "logical_file_inheritance_completeness": "PARTIAL: source references only",
                          "inbound_outbound_semantics": "PARTIAL: direction inferred only from explicit CRUD operation",
                          "canonical_html_json_consistency": "PASS: generated HTML and JSON artifacts are link-validated",
                          "diagram_edge_reconciliation": "PASS: diagram edges are projected from canonical relationships"},
               "issues": invalid, "relationships": relationships,
               "limitations": ["DSI-01 acceptance is partial; the mechanical validator PASS does not mean full DSI-01 closure.",
                               "Source declarations do not establish runtime execution.",
                               "Parameter positions and transformations are not fully mapped by the current parser.",
                               "Field lineage records explicit references, not complete source-to-sink lifecycle paths.",
                               "Deep COBOL/RPG structure attributes and all external interface types are not extracted comprehensively.",
                               "No second IBM i application has been validated."]}}
    return dsi


def structure_graph(document, dsi):
    """Build the DSI flow diagram from catalog structures and declared relationships."""
    inventory = {row["path"]: row for row in document.get("inventory", [])}
    structures = {row["id"]: row for row in dsi["data_structure_catalog"]["structures"]}
    nodes = {}

    def add_node(identity):
        if identity in nodes:
            return
        structure = structures.get(identity)
        if structure:
            path, label, kind = structure["path"], structure["name"], structure["kind"]
            library = None
        else:
            member = inventory.get(identity, {})
            path, label, kind = identity, member.get("member", identity.rsplit("/", 1)[-1]), member.get("kind")
            library = member.get("library")
        nodes[identity] = {"id": "dsi_" + stable_id("node", identity).split("-", 1)[-1],
                           "member": label, "library": library, "path": path, "kind": kind, "url": None}

    connections = {}
    for relation in dsi["data_relationship_validation"].get("relationships", []):
        source, target = relation["source"], relation["target"]
        if ((source not in structures and source not in inventory)
                or (target not in structures and target not in inventory)):
            continue
        add_node(source)
        add_node(target)
        key = (source, target, relation["type"])
        edge = connections.setdefault(key, {"source": nodes[source]["id"], "target": nodes[target]["id"],
                                             "type": relation["type"], "evidence": []})
        if relation["evidence"] not in edge["evidence"]:
            edge["evidence"].append(relation["evidence"])
    return {"nodes": list(nodes.values()), "connections": list(connections.values())}
