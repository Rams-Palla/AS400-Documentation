from io import BytesIO
from zipfile import ZipFile

from app.discovery import discover
from app.operation_model import (combine_proposals, dispatch_entries, member_aliases, reconcile_operation_relationships,
                                 supporting_sql_views, validate_synthesis)
from app.source_evidence import SourceEvidence


def example(worker):
    buffer = BytesIO()
    with ZipFile(buffer, "w") as archive:
        archive.writestr("DEMO/ROUTER.RPGLE", f"""**free
dcl-pr worker extpgm('{worker}');
end-pr;
dcl-pr gate extpgm('GATE');
end-pr;
if result='OK'; gate(); endif;
select;
when opt='A'; worker();
when opt='B'; worker();
endsl;
""")
        archive.writestr(f"DEMO/{worker}.SQLRPGLE", """**free
select;
when opt='A';
exec sql update T set STATUS='O';
when opt='B';
exec sql update T set STATUS='C';
endsl;
""")
        archive.writestr("DEMO/GATE.RPGLE", "**free\nif denied; return; endif;\n")
        archive.writestr("DEMO/COMPILE.CLLE", "PGM\nCRTRPGMOD MODULE(T) SRCFILE(QRPGLESRC)\nENDPGM\n")
    discovery = discover(buffer.getvalue())
    sources = SourceEvidence(buffer.getvalue(), discovery)
    aliases = {path.split("/")[-1].split(".")[0]: alias
               for alias, path in member_aliases(discovery["inventory"]).items()}
    entries = dispatch_entries(discovery["edges"], {path: sources.lines(path) for path in sources.paths})
    actions = {row["condition"][-2]: key for key, row in entries.items() if row["condition"].startswith("opt=")}
    assert set(actions) == {"A", "B"}
    opened = {"module": "Account lifecycle", "name": "Open account", "purpose": "Make account available",
              "trigger": "Request A", "outcome": "Account open", "dispatch": [actions["A"]],
              "implementation": [{"member": aliases[worker], "start": 3, "end": 4, "responsibility": "Update state"}],
              "supporting": [{"member": aliases["GATE"], "role": "authorization dependency"}]}
    closed = {**opened, "name": "Close account", "trigger": "Request B", "outcome": "Account closed",
              "dispatch": [actions["B"]], "implementation": [{**opened["implementation"][0], "start": 9, "end": 10}]}
    proposal = {"modules": [{"name": "Account lifecycle", "purpose": "Maintain account status", "domain": None}],
                "operations": [opened, closed, {**opened, "name": "Activate account"},
                    {**opened, "name": "Compile account", "implementation": [{**opened["implementation"][0],
                                                                            "member": aliases["COMPILE"], "start": 2, "end": 2}]}],
                "components": [{"member": aliases["ROUTER"], "role": "operational orchestration", "line": 7,
                                "responsibility": "Dispatch requests"}]}
    return validate_synthesis(proposal, discovery, sources, "demo")


def test_dispatch_dependencies_and_consolidation_are_bound_to_processing():
    model = example("WORKER")
    assert [op["title"] for op in model["operations"]] == ["Open account", "Close account"]
    assert len(model["components"]) == 4
    first, second = model["operations"]
    assert first["implementing_source_members"] == second["implementing_source_members"] == ["DEMO/WORKER.SQLRPGLE"]
    assert first["dispatch"][0]["line"] != second["dispatch"][0]["line"]
    branch, = second["ownership_evidence"]
    assert (branch["start"], branch["end"], branch["source_binding"]) == (5, 6, "matching action branch")
    assert any(relation["role"] == "authorization dependency" and relation["path"] == "DEMO/GATE.RPGLE"
               for relation in first["relationships"])
    assert model["merged"][0]["canonical_id"] == first["id"]
    assert model["issues"][0]["operation"] == "Compile account"
    assert next(row for row in model["components"] if row["path"].endswith("COMPILE.CLLE"))["component"]["role"] == "build and deployment"


def test_stable_operation_identity_survives_a_source_member_rename():
    assert [row["id"] for row in example("WORKER")["operations"]] == [row["id"] for row in example("POSTER")["operations"]]


def test_scoped_rewrite_retains_unselected_operations_and_rejects_foreign_output():
    previous = example("WORKER")
    aliases = {"M1": "DEMO/COMPILE.CLLE", "M2": "DEMO/GATE.RPGLE", "M3": "DEMO/ROUTER.RPGLE",
               "M4": "DEMO/WORKER.SQLRPGLE"}
    revision = {"modules": [], "operations": [{"implementation": [{"member": "M4"}]}], "components": []}
    merged = combine_proposals(previous, revision, {"DEMO/COMPILE.CLLE"}, aliases)
    assert [row["name"] for row in merged["operations"]] == ["Open account", "Close account"]
    assert all(row["member"] != "M1" for row in merged["components"])


def test_branch_mapping_keeps_distinct_calls_and_the_shared_program_dependency():
    first, second = example("WORKER")["operations"]
    assert [row["line"] for row in first["relationships"] if row["path"] == "DEMO/ROUTER.RPGLE"] == [8]
    assert [row["line"] for row in second["relationships"] if row["path"] == "DEMO/ROUTER.RPGLE"] == [9]
    for operation in (first, second):
        router, = [row for row in operation["program_dependencies"] if row["path"] == "DEMO/ROUTER.RPGLE"]
        assert router["declarations"] == [{"path": "DEMO/ROUTER.RPGLE", "line": 2}]
        assert any(row["scope"] == "shared prerequisite" for row in operation["relationships"])


def test_unassigned_branch_stays_at_program_scope_and_copybook_call_stays_executable():
    lines = {"caller": ["WHEN opt='A'; worker();", "WHEN opt='B'; worker();"], "worker": ["return;"],
             "include": ["dcl-pr worker extpgm('WORKER');"]}
    edges = [{"path": "caller", "start": line, "resolved": "worker", "category": "program invocation",
              "declaration": {"path": "include", "line": 1}} for line in (1, 2)]
    dispatch = list(dispatch_entries(edges, lines).values())
    assert len(dispatch) == 2
    operation = {"id": "operation_x", "dispatch": [dispatch[0]], "implementing_source_members": ["worker"],
                 "relationships": [], "ownership_evidence": []}
    raw = {"operations": [operation], "components": []}
    projected, = reconcile_operation_relationships(raw, edges, lines)["operations"]
    assert [row["line"] for row in projected["relationships"]] == [1]
    dependency, = projected["program_dependencies"]
    assert dependency["scope"] == "program dependency" and "line" not in dependency
    assert dependency["declarations"] == [{"path": "include", "line": 1}]


def test_view_definition_ownership_respects_source_statement_boundaries():
    path = "DEMO/summary.sql"
    lines = {path: ["-- CREATE VIEW COMMENT AS SELECT 1;", "CREATE VIEW LIB/FIN_SUM AS",
                    "SELECT amount - adjustment AS remaining, ';' AS flag", "FROM LIB/LEDGER;",
                    'CREATE VIEW "LIB"."OPEN ITEMS" AS', "SELECT id FROM LIB/QUEUE WHERE state = 'OPEN';",
                    "SELECT amount - adjustment FROM LIB/LEDGER;"]}
    sites = [{"id": "projected", "path": path, "line": 3}, {"id": "ordinary-select", "path": path, "line": 7}]
    financial, filtered = supporting_sql_views([{"path": path, "kind": "Db2 SQL"}], lines, sites)
    assert (financial["name"], financial["start"], financial["end"]) == ("LIB/FIN_SUM", 2, 4)
    assert financial["calculation_sites"] == ["projected"]
    assert filtered["calculation_sites"] == [] and filtered["predicate"] == "state = 'OPEN'"
    assert all(view["role"] == "supporting SQL view definition" for view in (financial, filtered))
