# Repository completeness, validation, and limits

## Persisted inventory and dependency artifacts

After discovery, each run persists `repository-manifest.json` and `dependency-graph.json` in its discovery artifacts. Explicit ZIP directories and inferred parent directories are included. Every source file retains its relative path, extension, byte count, SHA-256, detected type, classification state, analysis disposition, primary analyst, cross-agent access, stable evidence-span IDs, per-span processing states, and source-located dependencies. Unknown source types remain visible as unresolved classifications; they are not silently discarded. Export manifest files are retained as excluded control metadata.

`Interface sample` files are now part of the source-evidence set. A1 and A2 receive a bounded `list_repository` tool for paging through the complete inventory. Primary ownership guides routing; it does not prevent cross-agent evidence retrieval.

The dependency graph preserves unresolved target names and source coordinates. A resolved export candidate is a static source match, not proof of runtime binding. The graph is deterministic and does not infer relationships that are absent from discovery evidence.

## Agent evidence and pre-A3 validation

Each A1/A2 source ledger records expected evidence spans, successful submitted spans, missing spans, failed spans, file outcomes and batch IDs. A failed invocation is not counted as successful submission. If a failed oversized request is split and its child requests complete, the spans count as processed.

Each A1, A2 and A3 result receives deterministic structural validation of required collections and source references. Before A3, the workflow writes a completeness report separating inventory accounting, evidence submission, citation-based file coverage, dependency matches, validation status and limitations. A missing manifest or failed structural validation blocks A3. Incomplete evidence is reported as `INCOMPLETE`; unresolved classifications or dependencies and unmeasured evidence coverage produce `PARTIAL`. These labels are not semantic-accuracy certifications.

The packaged outputs retain the inventory, graph and coverage report for review. Agent telemetry remains structured execution metadata and evidence references; prompt text, source payloads, and private reasoning are not logged.

## Operational and scale limits

Remote ingestion uses the system OpenSSH client on the application machine and runs `tar` on the remote Linux VM. Host-key verification is strict and uses the configured pinned `known_hosts`; private-key contents are never logged. The SSH source is snapshotted into the project artifact store before pipeline processing, so subsequent phases do not need network access to the VM.

The current snapshot/discovery implementation still reads ZIP payloads and decoded file content into process memory. The archive and expanded-size limits are fixed in `app/config.py`, and the SSH staging timeout is currently fixed in `app/stage.py`. This checkout has not been validated for multi-gigabyte repositories. Raising those limits alone would not provide bounded-memory processing; a streaming snapshot, discovery, evidence, and blob-storage design remains necessary.

The repository includes existing phase checkpoints, content-addressed agent results, exact-input cache keys, manual phase/section reruns, and durable execution traces. `agent-run` now executes A1, A2, or A3 separately, stores the result outside the main workflow artifacts, and records status, reason, validation, and metrics in `trace`. A3 is refused unless the current run has passing A1/A2 structural validations. Retention cleanup is implemented for Doxygen package workspaces; a general configurable retention policy for all temporary source staging and failed-run artifacts is not implemented. Completed source snapshots remain available for reproducibility.

No additional end-to-end VM/Azure run was performed for this change. Synthetic/local regression tests do not certify a second IBM i application or production runtime behavior.
