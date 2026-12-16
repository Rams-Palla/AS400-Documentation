# GAP-04 Business Rule Index

Revision 52 projects the accepted A3 rule findings into one catalog. Module and operation navigation uses canonical operation ownership and verified shared relationships. The index groups rules under functional capabilities and operations, with reverse links from modules, operations, workflows, and implementing members. The rule records show authored business intent, the available condition/action/outcome detail, classified controls, operational scope, source excerpts and exact lines, downstream calls, database entities, and workflow transaction ownership. Fields without supporting evidence and ownership without a verified operation have explicit status.

Each existing rule ID remains addressable. When single-decision findings describe the same result assignment at the same verified location, with the same title, classification and operation scope, the catalog combines their findings and evidence under one record and publishes the previous ID as an alias. Other overlapping findings are retained for editorial review. Multiple decisions within a finding have individual anchors and evidence from their verified source spans.

The dedicated release check compares published titles, classifications, decision text and evidence links with the catalog. It also checks reverse links, operation and module relationships, alias anchors, direct evidence and source bounds. The report counts unresolved classifications, missing details and unassigned operations separately from documented business decisions. An evidence status confirms coordinate and link validation. Business interpretation still comes from the accepted findings and remains subject to SME review. [Live catalog](http://127.0.0.1:8030/business-rule-catalog.json) · [Live validation](http://127.0.0.1:8030/business-rule-validation.json)

| Benchmark measure | Revision 52 |
| --- | ---: |
| Previous stable rule IDs | 99 |
| Canonical rules after consolidation | 97 |
| Previous IDs available as aliases | 2 |
| Directly evidenced records | 93 |
| Documented business decisions | 61 |
| Technical and operational records | 27 |
| Unresolved classifications | 7 |
| Records without a canonical operation | 14 |
| Records with missing detail or ownership | 16 |
| Overlapping pairs retained for review | 14 |

The open items include findings without a direct executable range, findings whose source does not establish a classification, and controls without an evidenced canonical operation. Some business findings still lack a separately documented condition and action. The validation report lists the affected IDs and review reasons.

## Genericity audit

| Location | Scope and result |
| --- | --- |
| [Catalog projection](../app/business_rules.py) | GAP-04 takes program names, literal values, field names, operation links, and business explanations from the ingested document and verified workflow/source models. Classification uses broad rule types and IBM i or SQL syntax such as `SQLCODE`, plus accepted authoring metadata. Deduplication uses an exact verified result assignment and evidenced operation scope. |
| [Existing GAP-03 prerequisites](../app/workflow_prerequisites.py#L81) | The pre-existing authorization recognizer and prose assume the result names `NOUSER`, `INACTIVE`, `SQLERROR`, `FINAUTH`, and `APPROVAL`. GAP-04 consumes verified prerequisite coordinates and does not use those literals to identify or classify rules. |
| [Existing GAP-03 claim controls](../app/workflow_prerequisites.py#L148) and [state context](../app/workflow_prerequisites.py#L247) | GAP-03 still recognizes `NOCLAIM`, `VERSION`, `NOTOPEN`, and `NOTCLOSED` and uses claim-specific explanations. Those production assumptions were preserved to keep the existing prerequisite contract stable. |
| [Existing GAP-03 invocation recognition](../app/workflow_prerequisites.py#L281) | The prior projection matches documentation wording about a production scheduler. GAP-04 does not use that phrase to generate rule records. |
| [Source discovery](../app/discovery.py#L140) and [maintenance classification](../app/maintenance.py#L10) | The matching `CLMOD` tokens in the audit are IBM i command patterns. No CLMAPP program, table, or operation identifier was found in the new rule-generation logic. |
| [CLMAPP acceptance examples](../tests/fixtures/business-rule-examples.json) and [warehouse test](../tests/test_business_rules.py) | The benchmark names and results are isolated to the fixtures. The warehouse example tests a structurally different rule shape in isolation. A second full application was not run. |

## Verification

The benchmark audit checks the net-payable bounds, assessment floor, pending-payment validation, issuance effects, authorization escalation, registration, and closure and reopening. It compares accepted claims, traceability, maintenance journeys, and the GAP-01, GAP-02, and GAP-03 contracts with revision 49, as well as the workflow DOT and SVG assets. [GAP-04 benchmark comparison](../.runtime/targeted-evidence-8030/gap-04-assessment-v52.json) · [Revision 52 ZIP](../.runtime/targeted-evidence-8030/targeted-evidence-v52.zip)

The assembly reused the existing A1, A2, and A3 checkpoints and made no new model requests. Revision 52 remains a draft pending SME approval. Native IBM i execution and full validation against another application remain open.

## Final correction

Revision 54 preserves all 226 revision 52 decision IDs. It documents 232 decisions after reconstructing source-backed structures, including the recovery capacity rejection and the two guarded write effects in the recovery handler. Revision 52 had 77 null outcomes. Revision 54 has zero null outcomes, with 154 source-verified immediate outcomes, 75 outcomes from accepted findings, and three explicitly marked as not evidenced. The catalog records caller control transfer separately from unverified downstream business consequences.

The catalog now has 93 canonical rules, down from 97 in revision 52. Four additional consolidations bring the total to six aliases. The report resolves candidate pairs through those aliases and identifies six pairs with distinct verified effects or scope and four pairs for SME review. It also accounts for all 14 records without an operation. Ten are application, technical, or interface controls, and four are unresolved findings. There are no unexplained business-operation orphans.

Sixty of 61 business-family rules have a confirmed capability. The shared pre-dispatch rule remains explicitly under capability review because its verified caller scope spans multiple operations and no single accepted feature identifies it. Structural validation passed. Acceptance remains open for the three not-evidenced outcomes, the unresolved capability, and the four duplicate reviews. [Validation and dispositions](http://127.0.0.1:8030/business-rule-validation.json) · [Genericity audit](http://127.0.0.1:8030/application-agnostic-audit.json) · [v52 comparison](../.runtime/targeted-evidence-8030/gap-04-final-assessment-v54.json) · [Revision 54 ZIP](../.runtime/targeted-evidence-8030/targeted-evidence-v54.zip)

## Evidence accuracy and generic prerequisites

Revision 59 replays decision paths against the workflow graph. It verifies the specific database operation ahead of a repeated SQL status condition and checks that the outcome and citations belong to that branch. It also resolves evidence across linked RPG, COBOL, DDS, and callable-program members. The three outcomes marked not evidenced in revision 54 now have source-backed explanations.

The catalog contains 79 rules, including 53 business-family and 26 technical or control rules. Twelve new consolidations preserve the previous IDs as aliases. Two program responsibility observations moved out of the canonical rule count. Nine of the ten prior duplicate pairs consolidated. The remaining pair distinguishes a request lookup failure from a payment lookup with its own missing-record decision. There are no unresolved classifications, capability assignments, operation orphans, or unresolved duplicate pairs in this fixture. The shared pre-dispatch control appears once in the index and links to its affected operations.

The validation reports 236 decisions. It replayed 138 branches, verified 25 additional outcomes through connected statements, cross-member evidence, or exact local actions, and retains 73 outcomes from accepted findings. The dedicated report distinguishes these levels of evidence. It does not assert runtime validation of the IBM i application.

The prerequisite refactor derives result values and field comparisons from inspected source. It derives schedule evidence from static CL commands and leaves runtime scheduling unverified. Calculation and ownership contracts, workflow graphs and diagram assets, and the prerequisite behavior checks pass against the regression baseline. Workflow prerequisite descriptions and their citations changed where the generalized projection uses different evidence. Structural and content checks passed. GAP-04 remains open for independent review. Another complete IBM i application has not been run. [Validation](http://127.0.0.1:8030/business-rule-validation.json) · [Genericity audit](http://127.0.0.1:8030/application-agnostic-audit.json) · [v54 comparison](../.runtime/targeted-evidence-8030/gap-04-evidence-assessment-v59.json)

## SQL provenance and canonical decisions

Embedded SQL diagnostics now follow the exact SQL statement through the verified control graph, including an ELSEIF that evaluates the same statement status. The replay check validates the SQL source, diagnostic predicate, immediate effects, and evidence anchors. The SQL inventory also reports statements without an associated diagnostic and checks without a unique source statement.

The catalog preserves earlier decision anchors as aliases. Rule summaries link to shared decisions when the executable signatures and operation scope agree. The keyed-file rule verifies the file declaration, DDS key, positioning and initial read, repeated read, EOF exit, and loop output against source.

In shared workflow prerequisites, consumers should read `record_control`. The same value remains available through the deprecated `claim_control` alias. Workflow graphs and diagram assets retain their existing structure. [Live validation](http://127.0.0.1:8030/business-rule-validation.json) · [Genericity audit](http://127.0.0.1:8030/application-agnostic-audit.json)
