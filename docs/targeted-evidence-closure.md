# IBM i targeted evidence closure

The comparison uses the saved v8 hybrid draft as the immediate baseline and v4 as the historical relationship baseline. Both drafts reconcile to the synthetic benchmark source archive. The suite also replays the consistently renamed export and the separate capacity application fixture. These fixture checks assess structural behavior and traceability. The program and rule accuracy, native IBM i behavior, and SME approval gates remain separate.

## CAL-IMP closure matrix

| Improvement | Confirmed cause | Implementation and evidence | Limitation |
| --- | --- | --- | --- |
| CAL-IMP-01 Direct evidence | The gate relied on the authored role of a citation. The caller's invocation and immediate result handling were labeled contextual to the callee, even in assertions about the caller. Exact-text repairs also required a pre-existing structured detail object. | `app/source_evidence.py`, `app/agents.py`, `app/semantic_recovery.py` and `app/assembly.py` match the quoted invocation against discovery, preserve the original caller citation, and add a narrow executable location. The evidence queue carries assertion IDs and can accept scoped source-backed replacements. `direct-evidence-gaps.json` records dispositions and remaining gaps. | Wider assertions still require complete evidence for their own conditions and outcomes. |
| CAL-IMP-02 Maintenance journeys | Journey assembly required paired program findings, operation ownership and workflows even for technical entry points. Historical associations were reconsidered from scratch after claim IDs changed. | `app/module_site.py`, `app/catalog.py` and `app/semantic_recovery.py` resolve stable assertions against verified coordinates and construct technical journeys from directly cited material blocks. `maintenance-journeys.json` records entries, requirements and rule-level traceability. | Structural journeys require separate scenario and semantic verification. |
| CAL-IMP-03 Operation ownership | A direct rule could establish the implementing decision, but ownership was limited to program walkthroughs with ordered steps or an existing association. | `app/module_site.py` records direct rule implementation candidates, purpose, triggers, workflows, linked data and ownership evidence. The comparison report records before and after owners and flags removed or renamed operations for review. | A source-supported candidate does not settle ambiguous business taxonomy or external ownership. |
| CAL-IMP-04 Documentation content | Missing direct evidence competed with content refinement, and the report page separated input and print events without showing their source order. | `app/agents.py` targets applicable contract gaps with a bounded existing authoring path. `app/module_site.py` surfaces arithmetic comparisons and ordered report positioning, reads, output fields and printer writes. The module assessment keeps authored content and source signals distinct. | Consolidated global and module contracts still need source-backed authoring wherever the report marks them incomplete. |
| CAL-IMP-05 Regression protection | Exact evidence or a shared location could cause previous occurrences to be skipped without reconciling the relationship they supported. | `app/semantic_recovery.py` and `app/workflow.py` recover historical pairs using unchanged source, compatible assertions and verified locations. `semantic-regression.json` records the fate of earlier associations. `scripts/compare_reference_quality.py` compares evidence and ownership dispositions. | Unmatched assertions and removals remain visible for review. |
| CAL-IMP-06 Navigation and release checks | The native Doxygen project root contained one branch for the application overview. Release reporting also repeated the same missing-journey failure. | `app/module_site.py` supplies a Doxygen layout from the site model and validates actual generated root order. `scripts/check_reference_browser.py` checks root order, search, navigation synchronization, source anchors and diagrams in Edge. `app/assembly.py` records the rendered reference, browsing, diagram and contract gates. | Independent scenario, runtime and SME requirements remain in the quality report. |

The historical comparison accounts for the five Authorization and Approval operations that disappeared between v4 and v8. The recovered operation records are authorization gating, financial authorization and escalation, input validation and read, request authorization, and user lookup. Pending payment creation and payment void still appear under Authorization and Approval and require further business-ownership reconciliation.

## Source-checked critical cases

- `A3-00026` describes an inferred security observation about the import member. The 38-line `CLMIMPORT` member contains SQL, record validation and parsing, duplicate handling and transaction statements. The observed call delegates record validation. The supplied member and exported invocation evidence do not establish effective IBM i object authorities, identities or application-wide access control.
- `A3-00260` grouped payment, assessment and void result paths. In queueing, `amt+pend+paid>reserve` leads to `NORESERVE` before `amt+pend+paid>net` leads to `ASSESSCAP`. In issuance, the two comparisons use `paid+amt` and occur before the `IFLIMIT` guard. Queueing reaches its pending insert after both comparisons. Issuance proceeds through payment status, paid amount, ledger and outbound updates. The benchmark source and generated evidence report identify the exact branches.
- `A3-00276` concerns the registration member's call and immediate return at lines 29–30. The COBOL member owns the internal policy state and term checks. The validator keeps these evidence roles distinct.

## Baseline and final review draft

| Measure | v8 | v16 |
| --- | ---: | ---: |
| Eligible source members documented | 81/81 | 81/81 |
| Complete programs | 25/25 | 25/25 |
| Complete maintenance-critical programs | 17/17 | 17/17 |
| Covered material and critical material blocks | 381/381 and 129/129 | 381/381 and 129/129 |
| Direct program and rule evidence | 141/172 | 205/217 |
| Critical rule evidence | 57/60 | 88/88 |
| Critical rule maintenance journeys | 0/60 | 88/88 |
| Feature associations | 5 | 17 |
| Operations with implementation candidates | 16/42 | 42/45 |
| Evidence-qualified contracts | 142 | 148 |
| Incomplete or missing-evidence contracts | 172 | 169 |

The direct-evidence population grew from 172 to 217. It gained 29 historical claims and 23 incremental claims. Seven v8 claim IDs left the population. Five build assertions were replaced with precisely cited descriptions, the scoped import observation moved to Security, and the payment composite was replaced by ten member-specific, source-checked rules. The incremental duplicate of the payment composite was consolidated into those rules. The quality targets stayed fixed. The comparison records the original 31-gap queue, replacement IDs, and currently verified coordinates. Twelve assertions still lack sufficient direct support.

The updated documentation includes explicit build configuration, exact batch and payment citations, linked call signatures, source-ordered diary reporting, a global package member index, and transaction sites in the maintenance guidance. Business-module contracts marked incomplete or missing evidence fell from 159 of 238 to 157 of 241. The assessment still flags callable routine references, the program-to-routine mapping, maintenance guidelines, naming standards and the conclusion for further authored detail. Three operations have undetermined ownership. Seventy dependency records remain unresolved or runtime-dependent.

The troubleshooting index contains 104 source-linked outcomes. Nine have branch-specific recovery guidance. A total of 88 have branch-specific recovery or related recovery notes awaiting verification. The historical draft displayed recovery guidance on 91 outcomes without that branch qualification. Revision 16 adds 41 journeys from specific result codes to their exact producing statements and includes the source operands and comparison in arithmetic-guard diagnostic checks.

## Execution

The incremental authoring passes recorded 21 completed Azure requests, five cache hits, 127,098 input tokens and 120,686 output tokens. Their recorded documentation-stage time was 13 minutes 51 seconds. The cached reconciliation and final assembly made zero live inference requests. The separate deployment check verified A1, A2 and A3 through Microsoft Agent Framework using Azure OpenAI `gpt-5-mini`. The checkout exposes those three live roles and runs evidence validation deterministically. This run did not return provider usage for failed attempts or an estimated cost.

The final artifact is a structurally complete review draft. All 84 offline tests passed. Edge verified the actual project-root navigation, expand and collapse, search, module synchronization, original source anchors, File Reference navigation, outcome-to-source navigation and diagram links. The independent key matched 22 of 22 in-scope calls and 88 of 88 DDS field declarations. Seven of 21 source-checked maintenance scenarios passed, up from three. The final assembly added passing reserve rejection and assessment-cap rejection scenarios. Independent semantic accuracy, IBM i runtime behavior and SME approval remain pending.

## Reading the generated reports

- `direct-evidence-gaps.json` records remaining assertions, existing citations, source scope, evidence repairs and replacements. The comparison preserves the original v8 queue.
- `operation-ownership.json`, `maintenance-journeys.json` and `semantic-regression.json` record ownership candidates, linked paths and historical relationship reconciliation.
- `output-contract-completeness.json`, `dependency-reconciliation.json`, `release-quality.json` and `reference-conformance.json` contain content assessments, unresolved relationships, quality gates and rendering checks.
- `tests/test_pragmatic_validation.py` covers caller evidence, incomplete whole-member observations and technical-entry paths. The scenario fixture covers diary reporting in addition to the earlier payment, policy, registration, reserve, authorization, inbound and recovery cases.
- The renamed benchmark and separate capacity fixture each replayed five of six material blocks as covered. Their saved narratives still have incomplete program coverage.
