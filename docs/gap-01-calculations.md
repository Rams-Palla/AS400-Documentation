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
