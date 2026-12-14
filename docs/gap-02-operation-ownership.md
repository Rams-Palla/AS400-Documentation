# GAP-02 business-module and operation ownership

Revision 28 grouped operations by authored `subfunction` labels after grouping findings by feature. It derived module program assignments from directly cited members. A program cited for authorization, a dependency, or an individual validation could therefore become a primary owner. Related findings could create several operation headings, while different request actions in a single program could collapse into one heading.

The scoped `operation-ownership` rerun uses A3 to synthesize one application-wide catalogue from original IBM i source, observed call and dispatch relationships, and saved findings. The deterministic model checks implementation coordinates, verifies referenced calls, records component responsibilities and links the existing rules, functional blocks and calculations to their source-backed operations. Module and operation identities derive from application scope and semantic labels. Previous operation anchors lead to the corresponding canonical entries or their retained findings.

- `app/operation_model.py`, `app/agents.py`, and `app/agent_runner.py` implement source projection, canonical A3 authoring, and ownership qualification.
- `app/workflow.py`, `app/cli.py`, `app/assembly.py`, and `app/module_site.py` connect the scoped rerun, existing review stages, canonical catalogue, Doxygen pages, and Graphviz hierarchy.
- `tests/test_operation_model.py` verifies role boundaries, distinct actions in a single member, consolidation and stable identifiers. `tests/test_direct_model.py` exercises the structured A3 response through the existing Azure routing and review flow. The benchmark fixture and `scripts/evaluate_operation_ownership.py` check CLMAPP-specific expectations independently of the production prompt.

The structured operation record identifies evidence-backed primary owners and observed supporting calls. Conditional call observations outside the material operation catalogue remain visible for review. Source coordinates and structural checks establish the documented evidence scope. Runtime IBM i behavior and semantic correctness outside the benchmark require further verification.

## Benchmark results in revision 34

| Measure | Revision 28 | Revision 34 |
| --- | ---: | ---: |
| Business modules | 7 | 9 |
| Business operations | 45 finding-derived entries | 19 canonical operations |
| Executable members with primary operation ownership | 17 members appeared in module program assignments | 15 primary owners |
| Executable responsibility assessment | 8 of 25 members were absent from module program assignments | 25 of 25 assessed, with roles for all 10 members outside primary ownership |

| Canonical module | Operations |
| --- | --- |
| Assessment and reserves | Assess coverage payable, adjust reserve |
| Authorization | Authorize action |
| Claim lifecycle | Register claim, close claim, reopen claim |
| Import and staging | Import inbound records, export outbound records |
| Inquiry and reporting | Claim inquiry, reconciliation checks |
| Payments | Create pending payment, issue payment, void payment |
| Recovery and ledger | Apply recovery |
| Request intake | Enter request |
| Work, notes and diary | Add note, open diary entry, close diary entry, print diary due list |

The independent fixture verified the 12 transaction dispatch branches, the distinct lifecycle and diary effects, module boundaries, and supporting relationships for authorization, policy-term validation, net calculation, and inbound validation. All 45 previous operation anchors resolve to canonical operations or retained findings. The request-context lookup was kept as a processing block. No executable role or observed conditional call was unresolved in this benchmark.

The bundle retained all 15 passing release gates and every previously complete maintenance journey. All 26 calculation sites across 10 source members were preserved, with ownership reassessed against the new modules. The 11 GAP-01 calculation scenarios passed against revision 34. The full regression suite passed 96 tests. [Full before-and-after catalogue and acceptance checks](../.runtime/targeted-evidence-8030/gap-02-assessment-v34.json)

GAP-02 initiated seven A3 invocations and zero new A1 or A2 invocations. Four A3 completions recorded 43,034 input tokens and 30,137 output tokens. Three earlier responses hit a result-handling error before token usage was saved. The final revision qualified and rendered a cached A3 result with zero new calls.

[Revision 34 ZIP](../.runtime/targeted-evidence-8030/targeted-evidence-v34.zip)

## Final relationship and reporting correction

Revision 34 expanded supporting relationships by caller and callee, so it attached all call sites for a shared program to each operation. The discovery index also marked some `EXTPGM` declarations as calls before dependency reconciliation identified them as prototypes. `app/operation_model.py` now scopes executable evidence by the selected dispatch or implementing source range. It lists declarations and program dependencies separately, and preserves the source-backed, shared authorization prerequisite.

| Operation | Action | Previous supporting lines in CLMPROC | Operation invocation in revision 35 | Interface declaration |
| --- | --- | --- | --- | --- |
| Add note | `NT` | 34, 73–75 | 73 | 34 |
| Open diary entry | `DO` | 34, 73–75 | 74 | 34 |
| Close diary entry | `DC` | 34, 73–75 | 75 | 34 |
| Close claim | `CL` | 13, 76–77 | 76 | 13 |
| Reopen claim | `RO` | 13, 76–77 | 77 | 13 |

The calculation contract previously had room only for canonical operation owners. The technical ownership catalogue now identifies `CLMSYN/CLMFINV` as the SQL view defining `OPENRES` and `NETLOSS`. The same File Reference identifies `CLMSYN/CLMREJV` as the view selecting request receipts whose result differs from `OK`. Their definitions, linked source ranges, and applicability are visible in the technical reference and calculation contracts. Report execution, consumers, and schedules remain unverified.

`app/assembly.py` applies the projection from saved semantic findings, and `app/module_site.py` renders it in the operation tables, hierarchy, technical reference, and exported models. `app/calculation_control.py` shares its SQL token traversal with the view index. The updated fixture and tests in `tests/test_operation_model.py` exercise separate routes into one program, copied prototypes, shared dependencies, and SQL statement boundaries. `scripts/evaluate_operation_ownership.py` verifies the before-and-after records, unchanged primary ownership, the reporting definitions, and the GAP-01 regressions.

Revision 35 retains the nine modules, 19 operations, 25 executable assessments, 45 prior operation mappings, and all 15 passing release gates. All 26 calculation sites have an evidenced operation or supporting definition, all 52 calculation source and reference anchors resolve, and all 11 GAP-01 scenarios pass. The correction ran only deterministic assembly and made zero A1, A2, or A3 calls. [Final benchmark assessment](../.runtime/targeted-evidence-8030/gap-02-final-assessment-v35.json)

The revised relationship tables and technical references changed the internal-link population from 23,134 to 23,192 and added one diagram link, bringing the diagram total to 651. Every checked link passed. The source coverage, material block, critical journey, and direct-evidence populations retained their revision 34 counts. The full regression suite passed 99 tests, and the targeted ownership and calculation suite passed 15 tests.

[Local revision 35](http://127.0.0.1:8030/) · [Application hierarchy](http://127.0.0.1:8030/application_hierarchy.svg) · [Site model](http://127.0.0.1:8030/site-model.json) · [Operation ownership](http://127.0.0.1:8030/operation-ownership.json) · [Calculation contracts](http://127.0.0.1:8030/calculation-contracts.json) · [Revision 35 ZIP](../.runtime/targeted-evidence-8030/targeted-evidence-v35.zip)
