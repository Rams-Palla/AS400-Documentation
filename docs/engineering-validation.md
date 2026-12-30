# Engineering and quality gap closure

The implementation builds on Git baseline `335fe89`. The validation runs below used isolated local stores and synthetic IBM i source. They exercised the existing three agents, versioned review, and Doxygen and Graphviz publication. The live run used the configured Azure OpenAI `gpt-5-mini` deployment through Microsoft Agent Framework.

## Requirements and verification

| Gap | Original defect | Implementation and source | Verification | Final status |
| --- | --- | --- | --- | --- |
| R01 | Valid citations and valid structure could hide missing analysis. | `validate_agent_output()` separates reference checks, applicable sections, per-component responsibilities, relationship consistency, and upstream finding preservation. Semantic assurance remains explicit. Existing evidence checks qualify claims in assembly. | `test_unverified_and_omitted`, `test_invalid_claim_and_relationship`, and the live A1 and A3 incomplete results. | PARTIALLY IMPLEMENTED |
| R02 | The pre-A3 result could neither express operational completeness nor enforce the distinction at release. | `completeness_gate()`, workflow dispatch, approval and publication checks, and the rendered notice distinguish `BLOCKED`, `PARTIAL_ONLY`, and `READY_WITH_LIMITATIONS`. | `test_gate_ready_missing_and_failure`, `test_pre_a3_gate_blocks_missing_or_invalid_agent_validation`, version-gated publication tests, and two explicitly accepted partial test releases. | IMPLEMENTED AND TESTED |
| R03 | Discovery edges and analyst relationships were evaluated separately. | `dependency_graph()` associates supported A1/A2 findings with static relationships and stores origins, evidence, resolution and conflict status. `collect_dependencies()` repairs caller attribution when the citations identify a unique caller. The release includes the pre-A3 graph. Assembly applies an additional evidence review to the edges used by diagrams. The two views can have different counts. | `test_conflicts_and_impact`, `test_reverse_order_citations_preserve_caller`, and source comparisons on both runs. | PARTIALLY IMPLEMENTED |
| R04 | Eligibility and ownership were inconsistent with analyst scheduling. | `responsibilities()`, `assigned()`, and `source_contexts()` schedule eligible members by applicable responsibility while retaining cross-repository retrieval. The manifest records exclusions and unresolved classifications. Coverage ledgers track submissions separately from cited responsibilities. | `test_responsibilities`, manifest accounting and persistence tests, and live analyst processing ledgers. | PARTIALLY IMPLEMENTED |
| R05 | Independent reruns lacked promotion and stale-run recovery. | `run_agent_independently()`, `execution_trace()`, and `command()` expose attempt history and version-gated abandonment and promotion. Promotion revalidates the selected result, invalidates downstream artifacts and returns the draft to review. | `test_promote_abandon_and_reapproval`, `test_publish_and_resume` with a first-attempt A2 timeout, and the isolated assembly retry from saved analysis. | PARTIALLY IMPLEMENTED |
| R06 | Archive retrieval, source decoding, and packaging could accumulate large buffers. | `download_scope()` and `source_data()` retrieve Azure payloads in chunks and verify hashes. `unpack()` enforces the member limit. `package()` supports file-backed ZIP output, spills larger rendered assets, and bounds the redacted source cache by member count. | `test_azure_chunk_download`, `test_asset_spooling`, snapshot limit and retention tests, and a 2 GiB snapshot benchmark. | PARTIALLY IMPLEMENTED |
| R07 | A source change could invalidate whole-snapshot analysis even for independent components. | `source_changes()` compares file hashes and graph edges and propagates changes to dependent components. `component_signature()` and `remote_analysis()` allow reuse of validated compatible responses for conservatively identified components. | `test_source_version_impacts`, copybook impact in `test_conflicts_and_impact`, `test_checkpoint_tampering_and_upstream_change`, and mocked model-request counts in `test_component_reuse_across_snapshots`. | PARTIALLY IMPLEMENTED |
| R08 | Regression tests and generated outputs did not establish live hybrid behavior. | Ran the configured hybrid pipeline on Stock and deterministic publication on SSH-staged CLMAPP. Checked source-to-graph examples and output links. | Run IDs, test counts, source checks, and publication records below. | PARTIALLY IMPLEMENTED |

The operational gate blocks absent or inconsistent inventory, missing ownership, unusable validation results, and conflicting dependency bindings. Missing analyst span processing yields `INCOMPLETE` and requires `--allow-partial` before A3. Unresolved responsibilities, classifications, dependencies, or unavailable processing measurements leave the result `PARTIAL_ONLY`. Operationally complete inputs can reach `READY_WITH_LIMITATIONS` while broader semantic assurance remains `UNVERIFIED`. Final assembly approval of partial documentation requires explicit acceptance. Publication validates that approval against the current assembly revision.

The resumed review also moved final A3 validation after the selective section merge so retained findings participate in validation. Both Doxygen-input preparation and final packaging spool large assets. The published test artifacts below predate these final changes.

## Run evidence

| Measure | Stock | CLMAPP |
| --- | --- | --- |
| Runtime | Live Azure hybrid | Offline deterministic |
| Project | `9f3344235e4341ecad6272a12b1f4293` | `4b6ea0b4255f422f8a7ca2207bbe54ef` |
| Run and revision | `fddc7ab4bc4a43bc843ca41050b5793c`, 2 | `87e79c307e284b02a8e52605d5358e6b`, 1 |
| Files discovered / classified / eligible | 5 / 5 / 5 | 102 / 102 / 101 |
| Files excluded / classification unresolved | 0 / 0 | 1 / 0 |
| Unique evidence spans indexed | 5 | 321 |
| A1 span submissions / expected, missing, failed | 3 / 3, 0, 0 | Model submissions unavailable in deterministic mode |
| A2 span submissions / expected, missing, failed | 3 / 3, 0, 0 | Model submissions unavailable in deterministic mode |
| A1 cited obligations / required | 4 / 5 | 51 / 62 |
| A2 cited obligations / required | 3 / 3 | 89 / 107 |
| A1 / A2 / A3 validation | `INCOMPLETE` / `PASSED_WITH_LIMITATIONS` / `INCOMPLETE` | `INCOMPLETE` / `INCOMPLETE` / `PASSED_WITH_LIMITATIONS` |
| A1 / A2 / A3 completed model requests | 4 / 3 / 18 | 0 / 0 / 0 |
| Graph edges / matched export targets / unresolved | 2 / 2 / 0 | 239 / 218 / 21 |
| Diagram and cross-reference edge records after assembly review | 3 | 252 |
| Published traceability entries / checked links / SVG assets | 42 / 1,505 / 19 | 1,266 / 21,949 / 51 |
| Readiness and release | `PARTIAL_ONLY`, published after explicit partial acceptance | `PARTIAL_ONLY`, published after explicit partial acceptance |

Stock made **25 completed model requests**. The analysis artifact records three A1 requests and three A2 requests. A later targeted A1 pass records one more request and A3 records 18. The separate `check-model` probe made three additional requests. These counts come from the runtime metrics and completed-request events in `.runtime/engineering/stock-log.txt`. Revision 2 reused saved model analysis. Both published bundles precede the final local code refinements and carry source identities in `.runtime/engineering/validation.json`. Citation coverage describes evidence linked to findings. Runtime binding and the completeness of discovered relationships remain unverified.

Open the published HTML from [Stock](../.runtime/engineering/stock-html/index.html) or [CLMAPP](../.runtime/engineering/clmapp-html/index.html). These are isolated validation artifacts. Each ZIP passed its CRC check and each landing page displays a partial-documentation notice. The existing review viewer and its contents were preserved.

Source spot checks found Stock's `CALL PGM(CHECKQTY)` at `START.CLLE:2` and its `SELECT QTY FROM STOCK` at `QUERY.SQL:1` in the graph. The published maintenance data flags the missing argument on the call to the RPG program. The quantity checks reject values below 0 and above 99. Stock's A1 omitted a dedicated rule deliverable and its A3 missed the inventory section and one upstream finding. CLMAPP's `CLMNIGHT.CLLE:3` call to CLMIMPORT, `CCLMPOL.LF:1` base file CCLAIM, and `CLMVALID.CBLLE:5` inclusion of INREC matched the source. The duplicate false self-references identified in the first Stock graph were resolved in revision 2.

The pinned SSH transfer used the Linux VM's `/home/azureuser/AS400-Documentation/CLMAPP` directory because the configured `sourcefiles` directory was absent. All 102 staged members matched the bundled CLMAPP fixture byte for byte. The normal CLI and its configured SSH path were preserved. That exercise covers Linux transport and staging. Native IBM i execution, deployed object binding and production permissions need separate verification.

The independent source check compared SHA-256 for all 107 inventoried files against the original Stock directory and bundled CLMAPP source. It verified the source text, resolved graph target and corresponding HTML line anchor for five relationships. The CLMAPP graph classifies 18 of its 21 unmatched bindings as ambiguous. See `.runtime/engineering/source-comparison.json`.

## Test execution

The test environment used Python 3.12.10, pytest 9.2.0, agent-framework-core 1.26.0, openai 3.61.0, azure-identity 1.27.0, and azure-storage-blob 12.31.1. The suite includes deterministic workflow and SSH staging tests, mocked direct model execution, retry and revision scenarios, and publication checks.

```powershell
.\.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider --tb=short
```

The baseline had 196 passing tests. The preceding full run collected 206 tests and finished with 205 passed, one failed and zero skipped in 341 seconds. The failure was a test double that lacked the `paths` attribute used by dependency collection. The resumed full suite passed all 206 tests in 567.27 seconds with zero failures and zero skips. The final selective-merge and prepare-only changes also passed four focused review, resume and publication test cases in 340.98 seconds. The test logs are `.runtime/engineering/resumed-suite.txt` and `.runtime/engineering/resumed-focused.txt`.

## Scale and storage

The benchmark generated varied source text and measured file-backed snapshot creation and archive validation. Logical peak data bytes cover the generated sources plus the resulting archive. The working-set metric is the Python process peak.

| Expanded bytes | Archive bytes | Peak logical data bytes | Peak working set bytes | Snapshot and validation seconds | Cleanup |
| ---: | ---: | ---: | ---: | ---: | --- |
| 8,388,728 | 6,355,694 | 14,744,422 | 28,459,008 | 0.859 | Completed |
| 134,219,648 | 101,690,108 | 235,909,756 | 28,815,360 | 12.891 | Completed |
| 2,147,514,368 | 1,627,054,931 | 3,774,569,299 | 31,133,696 | 194.500 | Completed |

```powershell
$env:SOURCE_MAX_ARCHIVE_BYTES = '3500000000'
$env:SOURCE_MAX_EXPANDED_BYTES = '3500000000'
foreach ($sizeMiB in 8, 128, 2048) {
    .\.venv\Scripts\python.exe -m scripts.measure_snapshot $sizeMiB
}
```

Saved measurements are in `.runtime/engineering/scale.txt`. The snapshot benchmark leaves production limits unchanged. Discovery, decoded-member serialization and the evidence and document models still have size-dependent memory costs. Renderer memory and cumulative retention across repeated large runs were outside the benchmark.

## Change inventory

| File | Changed behavior |
| --- | --- |
| `app/agent_validation.py` | `validate_agent_output()` and `completeness_gate()` expose validation dimensions, responsibility gaps, and release readiness. |
| `app/agents.py` | `remote_analysis()`, `source_contexts()`, `collect_dependencies()`, and `run_agent()` apply responsibility scheduling, caller correction, and validated response reuse. |
| `app/assembly.py` | `assemble()` and `package()` use reconciled relationships and file-backed output with temporary asset and source-cache bounds. |
| `app/cli.py` | `show()`, `decision()`, `interactive_run()`, and `parser()` expose the readiness, partial acceptance, and rerun controls. |
| `app/config.py` and `app/discovery.py` | `MAX_MEMBER` and `unpack()` impose an explicit per-member source limit. |
| `app/module_site.py` | The Doxygen rendering path records partial status and reads generated HTML into packaging one file at a time. |
| `app/repository_manifest.py` | `responsibilities()`, `build_manifest()`, `with_processing()`, `dependency_graph()`, `source_changes()`, and `component_signature()` connect inventory, coverage, relationship reconciliation and invalidation. |
| `app/source_cache.py` and `app/source_evidence.py` | The cached evidence view retains the manifest and receives the source change plan. |
| `app/source_coverage.py` | `source_processing_report()` measures assignment and submission against manifest responsibilities. |
| `app/store.py` | `download_scope()` and `source_data()` spool and checksum Azure source and release artifacts within the execution scope. |
| `app/workflow.py` | `_execute()`, `execution_trace()`, `run_agent_independently()`, and `command()` integrate readiness, dependency graphs, checkpoint reuse, rerun controls, and release enforcement. |
| `tests/test_engineering.py` | Adds validation, responsibility, impact, caller, promotion, and spooling regressions. |
| `tests/test_direct_model.py` | Adds cross-snapshot cache verification with counted mock Azure calls. Updates direct-mode review expectations for partial releases. |
| `tests/test_gap_closure.py`, `tests/test_headless.py`, and `tests/test_repository_manifest.py` | Update regression expectations for readiness and explicit partial approval. |
| `scripts/measure_snapshot.py` | Records snapshot storage, duration, working set and cleanup under increasing source sizes. |
| `README.md` and `docs/repository-completeness.md` | Document readiness, partial approval, rerun controls, and storage behavior. |
| `AGENTS.md` | User-specified development delegation guidance. Pipeline runtime model routing remains fixed. |

## Remaining acceptance gaps

- **Semantic quality.** Validation catches missing content, conflicting relationships and certain evidence defects. Stock still demonstrates that an A1 or A3 response can omit required content. A source citation by itself cannot establish intent, deployment behavior, or full upstream finding preservation.
- **Relationship discovery and analyst responsibility.** The graph represents discovered and reconciled evidence. Coverage remains incomplete for dynamic bindings and unresolved external execution behavior. The tests do not establish exhaustive discovery across every supported IBM i source form.
- **Recovery.** Local timeout recovery, checkpoint reuse, stale-attempt abandonment and promotion were exercised. Concurrent process crash and recovery on the Azure orchestration infrastructure remain unverified.
- **Scalability and incremental execution.** End-to-end multi-gigabyte execution and live Azure blob throughput remain unmeasured. Tests cover representative edits, deletion, rename, impact, cache reuse and feedback invalidation. A live incremental run across the entire interface and policy change matrix remains outstanding.
- **Application breadth.** Two synthetic applications produced HTML, with live Azure inference on Stock and deterministic execution on CLMAPP. A second live hybrid application, native IBM i execution, and independent production semantic review remain outstanding.
