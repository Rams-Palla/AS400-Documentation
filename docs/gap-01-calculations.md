# GAP-01 calculation documentation

## Root cause

The old calculation section selected findings by their assigned module and topic. A formula attached to a differently labeled operation could therefore be absent from its implementing module. The renderer also extracted isolated comparisons as display rows without indexing the complete calculation sequence. The generic contract could qualify a module from one complete finding or classify absent authored content as missing evidence without first establishing applicability.

## Implementation

- `app/calculations.py` indexes numeric source expressions using RPG, fixed-format RPG, COBOL and SQL syntax. It checks expressions against original source spans, links supported declarations and verifies illustrative arithmetic with bounded decimal evaluation.
- `app/agents.py`, `app/cli.py` and `app/workflow.py` add a scoped `calculation-gaps` refinement. A3 receives the affected member, related source and accepted findings. Calculation notes are stored alongside the existing authored findings.
- `app/assembly.py`, `app/module_site.py` and `blueprints/golden/business-site.json` publish distinct calculation narratives with input tables, ordered source statements, business outcomes, numeric declarations, verified examples, File Reference links and source anchors. The calculation-specific assessment accounts for each indexed expression and identifies source limits, missing authorship and applicability.
- `tests/test_calculations.py` covers the two benchmark payment calculations, exact guard order and result codes, fixed and free form syntax, SQL expressions, numeric declarations and decimal examples. `scripts/evaluate_calculations.py` checks the packaged revision against the original source, prior release gates and an independent fixture.

Run the scoped refinement on a saved direct-mode draft with:

```powershell
.\.venv\Scripts\python.exe -m app.cli rerun $project --phase documentation --section calculation-gaps
```

The resulting bundle contains `calculation-contracts.json` and an updated calculation assessment in `output-contract-completeness.json`. Candidate recognition is structural and bounded to the supported syntax. Unrecognized forms, runtime decimal behavior and application-wide semantic accuracy still require verification.

## Before and after

| Calculation contract | Revision 17 | Revision 22 |
| --- | --- | --- |
| Payment Processing | Incomplete | Evidence qualified |
| Reserve and Recovery Management | Incomplete | Evidence qualified |
| Authorization and Approval | Applicability undetermined | Evidence qualified |
| Calculate Net Claim Amount | Evidence qualified | Evidence qualified against the expanded contract |
| Diary and Notes Management, Inquiry and User Interface, Intake and Queueing | Applicability undetermined | No material calculation candidates in the attributed module source |

Revision 22 covers all 26 detected calculation expressions. The payment fixture checks queueing and issuance separately, verifies ordered operators and result codes, checks the rendered expressions and source links, and confirms each worked example. Inbound record conversion and application-wide SQL reporting calculations also appear on their implementing File References. [Calculation assessment](../.runtime/targeted-evidence-8030/gap-01-assessment-v22.json)

The scoped execution made 19 completed A3 requests and recorded nine cache hits. The model returned 132,452 input tokens and 96,082 output tokens, totaling 228,534. The final assembly used saved findings and made zero inference requests. The source archive, prior claims and traceability, and all 15 passing structural release gates were verified.

## Calculation control accuracy

Revision 22 checked whether each indexed expression appeared in a complete, cited calculation note. It could accept a note that rearranged guards, treated a branch as a return, or inferred a query result from one comparison.

| Calculation | Revision 22 description | Source-backed correction |
| --- | --- | --- |
| Payment issuance | The interface amount check came before the reserve and net checks. | The reserve guard returns `NORESERVE` first. The net guard then returns `ASSESSCAP` when exceeded. The interface cap returns `IFLIMIT` after both pass. Passing all three proceeds to the payment update. Queueing still has its own calculation. |
| Authorization | Exceeding the actor limit meant the request returned `APPROVAL`. | For the applicable actions, exceeding the actor limit triggers an independent approver check. A missing or self approver and a failed lookup return `APPROVAL` immediately. An inactive, nonfinancial, or insufficiently authorized approver causes `APPROVAL` to be assigned before the final return. A valid approver leaves `OK` intact. |
| Reconciliation | A matching paid total excluded the claim. | A paid mismatch, a reserve below the paid amount, or a recovered amount above the paid amount each qualifies the row. When the paid amount matches, either of the other two conditions can still return the claim. |

`app/calculation_control.py` projects supported RPG guards and complete Db2 `WHERE` predicates from the original source. `app/agent_runner.py` and `app/agents.py` keep the scoped narrative with A3 and validate its authored control and citations before replacing a note. `app/module_site.py` renders the source-checked sequence or full predicate and records the scope of that check separately from structural coverage in `calculation-contracts.json`. The scenario fixture and evaluator exercise the benchmark values and screen the remaining notes for equivalent contradictions. The checks cover the specified controls and previously validated arithmetic. They do not execute the legacy application or independently review every calculation.

Revision 28 passed all 11 scenarios in `tests/fixtures/calculation-accuracy-scenarios.json`, plus the existing payment scenarios and example checks. All 26 indexed sites retained structural coverage. Eight sites belong to the three source-checked notes. The other 11 notes were preserved and screened for the same contradiction patterns. The source hash, existing claims and traceability, and all 15 previously passing quality gates were verified. The full regression suite passed 93 tests, and the final targeted suite passed nine tests, including `tests/test_calculation_control.py`. [Revision 28 assessment](../.runtime/targeted-evidence-8030/gap-01-accuracy-assessment-v28.json) · [Revision 28 ZIP](../.runtime/targeted-evidence-8030/targeted-evidence-v28.zip)

The correction used 15 completed Azure model invocations across the scoped passes, all by A3 with `gpt-5-mini`. A1 and A2 reused the saved analysis and made zero new calls. A3 used 46,688 input and 57,816 output tokens, with zero cache hits. The last pass used one invocation to replace the authorization note. Assembly and serving used the stored output. [Local revision 28 viewer](http://127.0.0.1:8030/)
