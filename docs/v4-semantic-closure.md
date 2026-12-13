# V4 semantic closure implementation matrix

The comparison baseline is `enterprise-maintenance-draft-v4.zip`. The previous broader implementation matrix is [AS400-IMP-01 through AS400-IMP-30](comprehensive-enhancement-matrix.md). Source-based checks and independent semantic validation have separate results.

| Improvement and prior work | Confirmed gap | Implementation and generated evidence | Closure and limitations |
|---|---|---|---|
| V4-IMP-01 · AS400-IMP-02, 04, 07, 10 | Taxonomy and operation labels did not persist a link to their contributing findings. | `app/agents.py` and the authoring blueprint supply broader inventory context and explicit ownership. `app/module_site.py` publishes stable module and operation IDs, finding references and operation anchors in `site-model.json`. | Partial. Definitive business taxonomy and shared ownership require independent validation. |
| V4-IMP-02 · AS400-IMP-03–06, 08–09 | Candidate-first ranking often consumed the budget before README and operational evidence. | `application_context` allocates evidence for notes before candidate findings and supplies a bounded inventory. Overview rendering suppresses repetitive detail fields. | Partial. Export identity, application authority and workflow coverage must be checked in generated findings. |
| V4-IMP-03 · AS400-IMP-10, 29–30 | The contract ledger inferred applicability from rendered presence. Global reference assessment used no findings. | `app/completeness.py` and `app/module_site.py` record applicability signals, missing fields, references and verification status. `app/agents.py` creates bounded A3 requests based on source signals and unresolved contract fields. Operation contract anchors are checked during assembly. | Partial. Evidence-qualified items are separate from independent validation. Applicability can remain undetermined. |
| V4-IMP-04 · AS400-IMP-12, 21–22, 29 | Any overlapping program citation could satisfy an unrelated responsibility. Long members were truncated to the first 16 outstanding locations. | Responsibility-aware location checks, exposed criticality reasons and bounded gap-driven A1/A2 reanalysis followed by A3. Inspect `source-coverage-ledger.json` and the targeted request metrics. | Partial. Ledger scope and remaining unresolved responsibilities are explicit. |
| V4-IMP-05 · AS400-IMP-17–18, 29 | Calculations used generic narrative fields without a structured formula. | Typed formula and precision fields in `app/agents.py`, the business-site contract and authoring blueprint. The rendered finding links its cited source and contract obligations. | Partial. Worked examples and calculation behavior require independent checking. |
| V4-IMP-06 · AS400-IMP-06, 09, 11–12 | Workflows and operation-level semantic relationships were incomplete. | `app/module_site.py` publishes operations and workflow links under stable IDs, and validates linked maintenance path destinations. | Partial. An available path does not prove correct business sequencing. |
| V4-IMP-07 · AS400-IMP-11, 13, 19, 25 | Structural SQL lineage lacked SET assignments to existing fields. | `app/manual.py` records source-observed update columns, host bindings and exact locations, visible through field and module references. | Partial. COBOL/RPG cross-member transforms, external data representation and arbitrary SQL still require semantic evidence. |
| V4-IMP-08 · AS400-IMP-15, 19, 27, 29 | File declarations ignored qualified build aliases, RPG I/O extracted key operands, and format names were compared only to object names. | The reconciler handles typed identities, declared DDS formats, qualified builds, exact paths, source-site verification and duplicate sites. `dependency-reconciliation.json` retains ambiguity, unchecked agent relationships and candidate targets. | Partial. Genuine unresolved dependencies and explanatory references remain visible. |
| V4-IMP-09 · AS400-IMP-13, 16, 25 | Field mutations and transaction boundaries were hard to find together. | SQL mutation mappings, structured transaction narratives and source-observed transaction locations in module and file references. | Partial. Structural mutations and transaction statements do not establish production transaction ownership. |
| V4-IMP-10 · AS400-IMP-10, 19, 23, 27 | An exported member identity alone could appear to substantiate an actual invocation. | Typed category matching and source-site verification complement existing prototype, invocation, binder and signature references. | Partial. Dynamic binding, native resolution and external contracts require verification. |
| V4-IMP-11 · AS400-IMP-20–21, 23 | Batch counters and transaction locations were available in JSON but difficult to access in the published manual. | Module operations and transaction tables link the recorded counter and commit/rollback lines. A3 receives source-specific recovery instructions. | Partial. External scheduler, rollback impact and retry eligibility remain evidence-dependent. |
| V4-IMP-12 · AS400-IMP-04, 11, 17, 27, 29 | Broad same-feature overlap could create a weak link and journey entries were not directly checked against rendered destinations. | `app/catalog.py` uses narrow overlap with an explicit heading, identical branch or shared operation. Package validation resolves all reported operation, workflow, rule, program, data and source destinations. | Partial. End-to-end semantic correctness requires independent confirmation. |
| V4-IMP-13 · AS400-IMP-23–27 | Some declared widths were omitted in HTML and global reference contracts ignored authoritative findings. | Structured field widths and keys, transaction and dependency audit links, and reference ledger entries use the existing source indices. | Partial. Evidence-supported interpretation remains incomplete for unanalysed technical behaviors. |
| V4-IMP-14 · AS400-IMP-01, 07, 14–15, 26, 28 | Operations and maintenance links lacked independent structured audit coverage. | Existing native Doxygen root, Graphviz, search and source indexes remain, with operation and journey link validation in addition to ordinary HTML and SVG checks. | Structural validation, with browser execution reported per draft. |
| V4-IMP-15 · AS400-IMP-17, 22, 29–30 | Missing responsibilities were only recorded or sent directly to the author. | Responsibility and direct-citation matching, bounded analyst reanalysis and A3 refinement. The independent evaluator is kept outside authoring inputs. | Partial. Independent business-rule and program semantic accuracy remain unverified. |
| V4-IMP-16 · AS400-IMP-29–30 | Author refinement requests and structured retries were not visible separately. | Existing MAF and Azure model routing retained. `app/workflow.py`, `app/agents.py` and `app/agent_runner.py` record orchestration, provider, role, cache, targeted requests and reported response usage. | Partial. Usage unavailable on certain failed transport attempts remains outside measured tokens. |

The evaluator-only benchmark ZIP is read locally by `python -m scripts.evaluate_reference_inventory`. The program call score uses distinct resolved calls between reference members. DDS field checks compare declared type, width and scale. These scoped measures do not certify all dependency types or application behavior. The answer key never enters the authoring pipeline.


## Independently checked interim artifacts

The live overview preview is separate from the fresh benchmark run. It uses the verified source and saved prior A1/A2 findings with new A3 overview authoring. Browser checks verified its CLMAPP title, real search, expand and collapse, module links, exact source anchors and Graphviz link behavior.

The capacity application and renamed variant each executed all three roles against Azure using the same generator. Both passed their single independently specified capacity outcome and source anchor check. Neither fixture proves native IBM i behavior. All 57 local regressions passed in the full suite.

The evaluator-only key matched 22 of 22 scoped direct-call pairs and 88 of 88 DDS declarations for the baseline and structural replay. The replay verified the three display formats and qualified CLMSYN build identities. It retained 112 unresolved relationships and nine runtime-unverified relationships under stricter origin rules, including 43 narrative or composite target values. This exposes the remaining dependency-quality work without hiding older unresolved entries or counting identity resolution as execution. The structural replay is not a fresh semantic run.


## Resumed fresh benchmark

The fresh CLMAPP project resumed its interrupted analysis and reached the review gate. Its verified viewer is [port 8024](http://127.0.0.1:8024/). The emitted ZIP matches the served manifest and documentation assets. The latest regression suite passed all 58 tests. Headless Edge verified the search result, module navigation, tree controls, diagram links and exact source anchors.

| Measure | Prior Draft 4 | Resumed draft |
|---|---:|---:|
| Documented eligible source coverage | 100% | 100% |
| File References / browsable exports | 102 / 81 | 102 / 81 |
| Program and rule claims with direct source coordinates | 98 / 138 | 109 / 140 |
| Structurally complete walkthroughs under the revised measure | 7 / 25 on replay | 5 / 25 |
| Complete critical walkthroughs under the revised measure | 0 / 4 on replay | 0 / 4 |
| Unresolved dependency references | 105 | 68 |
| Runtime-unverified dependency references | Not separately tracked | 2 |
| Strict maintenance scenarios | 4 / 20 | 1 / 20 |
| Browser-clickable diagram links validated | 643 | 690 |
| Scoped direct call pairs matched | 22 / 22 | 22 / 22 |
| Independently listed DDS fields matched | 88 / 88 | 88 / 88 |

The fresh run executed all three Azure roles on `gpt-5-mini`. The project retained 49 A1, 91 A2 and 84 A3 response checkpoints, including four A1 reanalysis calls, four A3 contract refinement requests and eight A3 walkthrough refinement requests. The usage report separates returned token measurements from earlier interrupted calls whose billing data are unavailable.

Financial authorization and approval, closure and reopening, and batch interruption and recovery fell from pass to partial in the strict scenario comparison. This draft has zero complete reported maintenance paths. The increased number of evidence-qualified contracts and the recovered reference identities do not close these semantic or maintenance gaps. Independent business-rule accuracy, program semantics, native behavior and SME acceptance remain unverified.

