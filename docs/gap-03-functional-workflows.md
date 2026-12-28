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

## Final functional narratives and outcomes

Revision 38 rendered source-derived workflow graphs and technical step tables. The workflow overview reused the canonical operation’s short trigger and outcome. The absence of a functional narrative contract allowed those summaries to omit cases present in the graph, including rejection receipts and outbound payment records.

`app/workflow_narratives.py`, `app/agent_runner.py`, and `app/agents.py` use scoped A3 synthesis to group the saved workflow steps into functional stages with entry conditions, prerequisites, outcomes, and transaction explanations. The validator checks that citations resolve to the same workflow or a verified caller prerequisite. It checks coverage of consequential writes, invocations, result codes and transaction sites, and binds the accepted note to the current graph hash. `app/workflow.py`, `app/cli.py`, `app/assembly.py`, and `app/module_site.py` connect that authoring pass to the saved draft and publish the functional view alongside the technical evidence. `scripts/evaluate_workflow_narratives.py`, the narrative fixture, and `tests/test_workflow_narratives.py` exercise the new contract and check preservation.

| Workflow | Revision 38 | Final narrative |
| --- | --- | --- |
| Interactive request entry | The step table showed variable assignments, screen exchange, queue writes and calls. | The stages explain operator identification, screen input, required identifiers, persistence and commit, central processing and display of its result. Failed validation, writes and commits prevent the downstream invocation. |
| Shared request processing | The diagrams and transaction table showed separate commit, rollback and return sites. | The narrative distinguishes regular transaction completion, rollback followed by a rejection receipt, early fatal exits, and receipt-insert and commit errors. |
| Reconciliation | The catalogue trigger suggested ad-hoc or scheduled execution. | The workflow describes independent query results, including the grouped payment totals by currency. Runtime initiation is unverified. |
| Batch submission | Submission appeared as an invocation node in the technical graph. | The explanation identifies submission to the configured queue and asynchronous execution of the submitted program. Runtime scheduling is unverified. |
| Diary operations | The summaries emphasized creation and closure. | Open diary identifies `NOTEXT`, and close diary identifies `NODIARY`. Both identify the corresponding SQL failure paths. |
| Payment issuance | The summary omitted outbound-record creation. | The successful local path marks the payment issued, updates the paid amount, writes the ledger and creates the outbound record. Final transaction completion is attributed to the caller. |

Revision 44 contains functional narratives for all 30 applicable workflows. The seven source-checked narrative cases passed, along with 29 workflow paths, 16 transaction-ownership checks, 11 GAP-01 calculation scenarios and all 15 global quality gates. The full regression suite passed 113 tests, and the final focused run passed 25 tests. The 48 workflow diagrams match revision 38 byte for byte. All 25 executable assessments and 45 legacy operation mappings were retained. The revision has 29,055 verified internal links, up from 26,608 as a result of the new narrative and evidence links. Source coverage, critical journeys and other global evidence populations retain their previous counts. [Narrative assessment](../.runtime/targeted-evidence-8030/gap-03-narrative-assessment-v44.json) · [Workflow-path regression](../.runtime/targeted-evidence-8030/gap-03-workflow-regression-v44.json) · [GAP-01 and GAP-02 preservation](../.runtime/targeted-evidence-8030/gap-03-preservation-v44.json)

The final GAP-03 narrative correction made 18 completed A3 calls and zero new A1 or A2 calls. A3 used 81,596 input and 118,427 output tokens across initial authoring and focused corrections. The runs also recorded eight cache hits. [Live workflows](http://127.0.0.1:8030/functional_workflows.html) · [Live workflow contracts](http://127.0.0.1:8030/workflow-contracts.json) · [Revision 44 ZIP](../.runtime/targeted-evidence-8030/targeted-evidence-v44.zip)

## Caller-enforced preconditions and invocation

Revision 44 validated citations on authored prerequisites but allowed omissions. Issue Payment and Close Diary Entry each had a canonical caller relationship and no corresponding narrative entry. The launcher narrative classified invocation by an operator or scheduler as a local prerequisite.

Revision 49 publishes the same effective `preconditions` records in the workflow contracts, functional narratives and site model. The original `prerequisites` relationship field remains available for dispatch traceability. The operation pages link to the shared caller and Authorize Action pages. Claim records distinguish 11 applicable caller checks and the registration exception. The authorization records distinguish five financial actions and two actions subject to the additional amount-limit and approver check. CLMNIGHT shows the direct synchronous call and asynchronous submission via CLMSUBMIT to `QGPL/QBATCH` as invocation context.

| Workflow | v44 narrative prerequisites | v49 effective documentation |
| --- | ---: | --- |
| Issue Payment | 0 | Caller authorization and claim checks |
| Close Diary Entry | 0 | Caller authorization and claim checks |
| CLMNIGHT | 1 | Invocation context and zero prerequisites |

The dedicated prerequisite report compares the rendered wording and evidence links with the structured records. The benchmark audit compares the new bundle with v44 and verifies action applicability, graph and diagram preservation, calculation and operation ownership contracts, and the existing release gates. Assembly reused the saved A1, A2 and A3 outputs and made zero model requests. Native execution and production scheduler configuration remain unverified. The draft awaits SME approval. [Prerequisite validation](http://127.0.0.1:8030/workflow-prerequisite-validation.json) · [Revision 49 ZIP](../.runtime/targeted-evidence-8030/targeted-evidence-v49.zip)
