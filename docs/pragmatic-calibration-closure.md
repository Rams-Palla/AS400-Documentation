# IBM i validation calibration and maintenance documentation review

[Draft 6 review site](http://127.0.0.1:8028/) was assembled from existing hybrid checkpoints in a separate local runtime. The source archive reconciles to the same SHA-256 as Draft 4. A1, A2 and A3 remain on Azure OpenAI gpt-5-mini through Microsoft Agent Framework.

The installed portable Azure CLI can get an Entra token. The live model check reached Azure and returned HTTP 401 PermissionDenied for A1. No fresh completed agent responses or successful refinements were recorded. Assembly read the saved hybrid artifacts and made zero new model requests. Calibrated preview and failed inference attempts have separate execution records. No fresh input/output usage or cost was reported by Azure.

## PRAG-IMP closure matrix

| ID | Root cause and implementation | Files | Verified result and remaining gap |
|---|---|---|---|
| PRAG-IMP-01 | CL parameter lines were evaluated in isolation. Parse continued commands, distinguish executable commit and rollback, commitment control, journaling and build. | app/discovery.py, app/completeness.py, app/developer.py, tests/test_pragmatic_validation.py | Fixed the reported false transaction blocks. Build commands remain material. Dynamic CL, multiline embedded SQL and additional legacy fixed-format constructs remain outside the new regression scope. |
| PRAG-IMP-02 | Some retained claims lack verified direct coordinates. Export an evidence-gap audit and retrieve bounded source context for same-member citation repair. | app/assembly.py, app/agents.py, app/semantic_recovery.py, tests/test_pragmatic_validation.py | Partial. 161/192 remain directly supported. The audit lists the 31 gaps and existing citations. Their evidence sufficiency needs semantic review. |
| PRAG-IMP-03 | Operation labels and feature grouping left journeys disconnected. Join source-supported operation ownership, linked walkthroughs and applicable data. Audit structural and independent results separately. | app/module_site.py, app/assembly.py, scripts/check_reference_browser.py | Partial. 2 of 17 linked paths are structurally complete. Independent maintenance cases remain 4/20. |
| PRAG-IMP-04 | Label matches and scope alone left owners undetermined and could promote compilation sites. Record explicit walkthrough and rule/program ownership evidence and exclude build sites. | app/module_site.py | Partial. Supported ownership candidates increased from 17 to 21 of 47 operations. Semantic consolidation and 26 owners remain unresolved. |
| PRAG-IMP-05 | Existing formulas were filed under other topics and printer records were excluded from access resolution. Render source comparisons, formulas, printer writes and related input accesses in the existing module sections. | app/manual.py, app/module_site.py, tests/test_pragmatic_validation.py | Partial. Payment and reserve calculations and diary reporting now appear. Some applicable calculations, reporting details, integrations, workflows and global reference narratives remain incomplete. |
| PRAG-IMP-06 | Older and newer findings can disagree or represent partial source context. Preserve identity and qualifications, reject explicit conflicts in the bounded path and retain troubleshooting relationships. | app/agents.py, app/semantic_recovery.py | Partial. The incomplete payment INSERT explanation, branch-specific diagnostics and broader dependency semantics still need source-driven semantic review. |
| PRAG-IMP-07 | Existing static checks did not exercise navigation sync or the File Reference link. Extend Edge browser checks within the native Doxygen layout. | app/module_site.py, scripts/check_reference_browser.py | Navigation checks passed, including the source-to-file click. The 223 pages, 102 File References and 81 source browsing pages remain. Package and data structure narrative enhancements remain partial. |
| PRAG-IMP-08 | A single complete journey could mask gaps across critical rules. Check the critical rule and journey population explicitly, require every material block in a critical program, and expose sanitized inference diagnostics caught in task groups. | app/assembly.py, app/agents.py, app/config.py, app/direct.py, app/workflow.py, tests/test_pragmatic_validation.py | Partial. The calibrated gates are active. Azure denied live inference. Independent semantic validation, native runtime verification and SME approval remain pending. |

## Validation-only replay and generated output

| Measure | Draft 4 | Draft 6 | Attribution |
|---|---:|---:|---|
| Programs graded Complete | 24/25 | 25/25 | Same findings replayed under corrected validation |
| Maintenance-critical programs complete | 17/18 | 17/17 | False transaction classification corrected |
| Critical material blocks documented | 129/131 | 129/129 | Two false critical transaction blocks removed |
| Material blocks documented | 368/370 | 381/381 | Existing evidence covers the newly recognized deployment blocks |
| Direct program and rule evidence | 161/192 | 161/192 | No new direct evidence authored |
| Operations with an implementation candidate | 17/47 | 21/47 | Existing evidence supports additional associations |
| Structurally complete maintenance journeys | 0/17 | 2/17 | Source-backed links added from existing artifacts |
| Evidence-qualified output contracts | 145 | 147 | Existing evidence surfaced in the matching module sections |
| Incomplete output contracts | 102 | 104 | Applicability and available evidence made explicit |
| Missing-evidence output contracts | 72 | 68 | Source-backed sections added |
| Independent maintenance scenarios | 4/20 | 4/20 | No new independent scenario passes |
| Source members documented | 81/81 | 81/81 | Same source archive |

Draft 6 is **Not Ready** for final publication. Direct evidence remains below the 90% target. Critical-rule evidence is 72/75 and critical-rule journey coverage is 2/75. The population counts authored business policies and directly anchored critical processing rules. Structural journey completion does not certify business semantics.

**Tests:** All 77 regression tests passed. The independent reference verified 22/22 in-scope direct calls and 88/88 DDS field declarations. The corrected validator replayed the consistently renamed benchmark and the different-domain capacity fixture using saved outputs. Edge verified tree sync, expand and collapse, module selection, search, source anchors, File References and diagram links. The ZIP passed CRC validation and the key localhost responses match the ZIP bytes.

The versioned ZIP contains source, coverage, ownership, contract, journey, dependency and gate reports. The preview runtime also records the baseline comparison, independent structural fixture results, browser test, fixture replays and regression results.
