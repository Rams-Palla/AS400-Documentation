# GAP-03 functional workflows

Revision 35 generated workflow edges by linking consecutive prose steps in each accepted finding. It also associated operations with workflows only when an existing finding was tagged as a workflow. These two rules explained both the false sequencing of alternative actions and the missing associations for operations that already had source-backed implementation evidence.

`app/functional_workflows.py` projects statement coordinates, branches, loop exits, early returns, calls and local transaction statements from the original source. It uses the canonical operation purpose, trigger and outcome already authored by A3. Branches shared by several operations are specialized only when a stable source condition matches the operation dispatch. The full shared handler remains available for default or unsupported actions. Static dependencies supply context and do not create execution edges. A caller that contains its own commit or rollback is linked as a separate workflow.

`app/assembly.py` integrates source-derived workflows into incremental assembly. `app/module_site.py` publishes the application and module workflow indexes, operation associations, source-linked processing steps, decisions and diagrams. Large diagrams are split into linked sections of one workflow. Reporting view definitions retain technical ownership and are assessed as not applicable to runtime workflow execution. Reconciliation SQL is presented as independent queries with source-defined result sets.

`tests/test_functional_workflows.py` covers mutually exclusive dispatch, early return, loop exit, grouped COBOL alternatives, fixed RPG condition columns and invalid source or transaction claims. `scripts/evaluate_functional_workflows.py` runs source-checked path fixtures from `tests/fixtures/functional-workflows.json` against the packaged workflows. The fixture includes shared request processing, note and diary actions, payments, lifecycle, authorization, import, interactive intake and batch. Benchmark cases are kept outside production authoring context.

The supported control grammar covers the benchmark source and selected structured RPG, fixed RPG, COBOL, CL and Db2 SQL forms. Unsupported control constructs receive an explicit evidence limitation. Runtime schedules, deployment bindings and production execution remain unverified.

## Benchmark results in revision 38

| Measure | Revision 35 | Revision 38 |
| --- | ---: | ---: |
| Evidence-qualified module workflow contracts | 3 of 9 | 9 of 9 |
| Canonical operations with workflow associations | 4 of 19 | 19 of 19 |
| Dedicated workflow diagrams | 3 module diagrams and 1 application diagram | 48 diagrams across 30 operation and shared workflows |

The packaged benchmark passed 29 workflow paths and 16 transaction-ownership checks. This includes isolated note and diary actions, the default unsupported-action exit, early receipt return and rollback, ordered payment checks, independent approver success, record-by-record inbound commits, and termination after fatal batch failures. The full regression suite passed 105 tests. The final targeted run passed 18 tests, including an added negative test for unsupported invocation and transaction claims.

GAP-01 and GAP-02 regression checks passed. All 26 calculation sites, 52 calculation source and reference anchors, 19 canonical operations, 25 executable assessments, and 45 legacy operation mappings were preserved. All 15 prior global gates passed. Workflow pages and diagrams increased internal links from 23,192 to 26,608 and diagram targets from 651 to 1,517. Every checked link passed, and the underlying source coverage and critical maintenance populations retained their earlier counts.

Each GAP-03 revision reused the same saved analysis, documentation and evidence artifacts. The correction ran deterministic assembly and made zero new A1, A2 or A3 calls. New model token usage was zero.

[Live workflows](http://127.0.0.1:8030/functional_workflows.html) · [Workflow contracts](http://127.0.0.1:8030/workflow-contracts.json) · [Workflow benchmark results](../.runtime/targeted-evidence-8030/gap-03-assessment-v38.json) · [GAP-01 and GAP-02 preservation](../.runtime/targeted-evidence-8030/gap-03-preservation-v38.json) · [Revision 38 ZIP](../.runtime/targeted-evidence-8030/targeted-evidence-v38.zip)
