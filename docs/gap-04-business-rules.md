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


## Complete SQL path coverage and prerequisite recognition

Revision 73 extends SQL provenance validation from origin collection to entry-to-diagnostic graph-state coverage. It records each reaching path state as an SQL origin, a path without an applicable SQL operation, or an unresolved path. Paths that end before the diagnostic and cycle edges are reported separately. The finite worklist converges repeated graph states; the analyzer conservatively treats represented control-flow edges as feasible and does not use an expression solver. A diagnostic is PASS only when each analyzed workflow graph has at least one reaching path and all reaching states have verified SQL origins.

The prerequisite recognizer now inventories source-discovered authorization and supporting-validation relationships. Its registered actor-lookup/action/amount recognizer and caller-side record-control matcher mark supported and partial matches. Other linked patterns are retained as unresolved recognition records with caller/target coordinates and observed conditions/results; the report distinguishes these from no discovered relationships. These records do not assert a prerequisite interpretation where no registered recognizer matched.

Revision 73 retained 71 canonical rules and 175 decisions. SQL association covers 77 of 77 diagnostics (75 single-origin and 2 multi-origin), with zero paths lacking applicable origins, zero unresolved paths, and zero cross-associated outcomes. The prerequisite report recorded one discovered and recognized relationship with no unresolved patterns. All 15 release gates passed. GAP-01 through GAP-03 regression reports are retained and were rerun against revision 73. The package-workdir ACL workaround is a separate assembly/runtime change; its rationale and cleanup test are documented in [package-workdir runtime notes](package-workdir-runtime.md). The SQL path report, prerequisite report and revision 73 bundle are linked from the repository README.

No second IBM i application was available for end-to-end validation. This fixture and generic synthetic tests are not cross-application certification.


## v75 source-coordinate correction and sign-off evidence

Revision 77 carries prerequisite coordinates as distinct `caller_path`/`caller_line`, `target_path`, and `condition_path`/`condition_line` fields. Evidence references remain path/line pairs where both values refer to that same member. The deterministic validator checks source inventory membership, line bounds, target references, condition references, shared relationship consistency, canonical JSON parity, and rendered source links. It reports 12 consistent shared authorization relationships and fails a caller-line reference bound to a shorter unrelated target. The corrected output no longer attributes the caller call-site line to the operation member.

SQL path counters use distinct populations and must not be summed together. `paths_examined` counts unique finite worklist states dequeued per diagnostic instance, including terminal and guard-reaching states. `reaching_path_states` counts distinct states reaching a diagnostic guard, with or without an origin. `paths_with_verified_origins` counts the subset of reaching states with a parsed source-backed SQL origin. `excluded_terminating_paths` counts terminal states ending before a diagnostic guard. These counters are aggregated per diagnostic instance; one source/control state can appear in several instances, and each metric has a different population. The graph edges remain conservatively feasible; no path-condition solver is used.

Revision 77 retains 89 SQL statements, 77 diagnostics, 77 fully covered diagnostics, 75 single-origin and two multi-origin path-conditioned associations, zero no-origin paths, zero unresolved paths, and zero incorrect/cross-associated outcomes. All 15 existing global quality gates pass. The separate source review package includes source hashes, the v75-base diff, genericity findings and actual test output. No second IBM i application was available for end-to-end validation.
