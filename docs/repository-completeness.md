# Repository completeness, validation, and limits

## Persisted inventory and dependency artifacts

After discovery, each run persists `repository-manifest.json` and `dependency-graph.json` in its discovery artifacts. Explicit ZIP directories and inferred parent directories are included. Every source file retains its relative path, extension, byte count, SHA-256, detected type, classification state, analysis disposition, primary analyst, cross-agent access, stable evidence-span IDs, per-span processing states, and source-located dependencies. Unknown source types remain visible as unresolved classifications; they are not silently discarded. Export manifest files are retained as excluded control metadata.

`Interface sample` files are now part of the source-evidence set. A1 and A2 receive a bounded `list_repository` tool for paging through the complete inventory. Primary ownership guides routing; it does not prevent cross-agent evidence retrieval.

The dependency graph preserves unresolved target names and source coordinates. A resolved export candidate is a static source match, not proof of runtime binding. After analysis, the graph reconciles discovery with accepted A1 and A2 relationships. Each relationship retains its origins, evidence and binding status. Conflicting targets block progression.

## Agent evidence and pre-A3 validation

Each A1/A2 source ledger records expected evidence spans, successful submitted spans, missing spans, failed spans, file outcomes and batch IDs. A failed invocation is not counted as successful submission. If a failed oversized request is split and its child requests complete, the spans count as processed.

Each A1, A2 and A3 result receives deterministic structural validation of required collections and source references. Before A3, the workflow writes a completeness report separating inventory accounting, evidence submission, citation-based file coverage, dependency matches, validation status and limitations. A missing manifest or failed structural validation blocks A3. Incomplete evidence is reported as `INCOMPLETE`; unresolved classifications or dependencies and unmeasured evidence coverage produce `PARTIAL`. These labels are not semantic-accuracy certifications.

A complete operational assessment yields `READY_WITH_LIMITATIONS` while semantic assurance requires review. Missing required spans produce `INCOMPLETE` and require `--allow-partial` to generate a draft. Unresolved duties, missing processing measurements or internal binding gaps yield `PARTIAL_ONLY`. A missing or inconsistent inventory, missing owners, unusable agent output or conflicting targets blocks generation. Publishing a partial draft requires explicit `approve PROJECT --revision N --accept-partial` after the separate Doxygen-input review.

The packaged outputs retain the inventory, graph and coverage report for review. Agent telemetry remains structured execution metadata and evidence references; prompt text, source payloads, and private reasoning are not logged.

## Operational and scale limits

Remote ingestion uses the system OpenSSH client on the application machine and runs `tar` on the remote Linux VM. Host-key verification is strict and uses the configured pinned `known_hosts`; private-key contents are never logged. The SSH source is snapshotted into the project artifact store before pipeline processing, so subsequent phases do not need network access to the VM.

### Configuring limits

Set integer values in the environment or ignored config/.env before starting the CLI. Restart workers after changes.

| Setting | Default | Effect |
|---|---:|---|
| SOURCE_MAX_FILES | 4000 | Regular file limit. ZIP entries including directories have a separate ceiling of twice this count. |
| SOURCE_MAX_EXPANDED_BYTES | 104857600 | Total source bytes before compression |
| SOURCE_MAX_MEMBER_BYTES | Smaller of 33554432 and SOURCE_MAX_EXPANDED_BYTES | Maximum expanded size of one member. Discovery rejects oversized members explicitly. |
| SOURCE_MAX_ARCHIVE_BYTES | 26214400 | Maximum ZIP size including its directory |
| SOURCE_SSH_TIMEOUT | 240 | Seconds for the SSH process, including streaming |
| SOURCE_EXTRACT_TIMEOUT | 240 | Seconds allowed while extracting the stream |
| SOURCE_MIN_FREE_BYTES | 0 | Free space reserve checked before staging and each TAR file |
| SOURCE_BATCH_BYTES | 8000 | Target for grouped analyst spans, minimum 1024. Supplemental context and individual spans can exceed this target. |
| SOURCE_RETENTION_SECONDS | 0 | Age before closed staging directories qualify for removal. Zero means immediate cleanup. |

The CLI builds ZIPs on disk with 256 KiB chunks. Local storage atomically installs the validated snapshot. Discovery reads ZIP members on demand. The decoded cache retains up to 16 members per view. The legacy Python snapshot(source) call returns bytes for compatibility. Use snapshot(source, workspace=private_directory) for the file-backed form. The caller owns that directory.

SSH checks remote tar availability and source permissions, then streams directly into private extraction. The transfer timeout terminates the client. INFO diagnostics include the executable, endpoint, user, port, remote directory and destination.

### Storage and recovery

APP_DATA/source-work contains random staging identifiers, OS-locked companion lease files and cleanup.jsonl. A failure before run creation has a staging identifier only. Entry and exit sweep expired leases. Crashed processes release OS locks. Positive retention requires a subsequent staging operation or explicit cleanup after expiry. Canonical source blobs and releases are outside the cleanup root. Preview cleanup from the repository root with the following command.

~~~powershell
.\.venv\Scripts\python.exe -c "from app.config import DATA; from app.staging_lifecycle import cleanup; print(cleanup(DATA / 'source-work', dry_run=True))"
~~~

Phase checkpoints include source, discovery, code, blueprints, deployment, policy, feedback, section and upstream data. Corrupt checksums fail closed. Independent A3 selects successful analyst overrides from the same revision and source and records input references. Independent runs preserve the main workflow and approvals. Use `promote PROJECT EXECUTION --revision N --reason TEXT` to select a successful independent result for a new draft revision. The workflow repeats the affected validation and approvals. Trace output flags stale independent executions. Use `abandon PROJECT EXECUTION --revision N --reason TEXT` to close an interrupted attempt before retrying.

### Reading results

The release includes repository-manifest.json, dependency-graph.json, pre-a3-completeness.json and documentation.json. Static dependency matches are candidates. Dynamic calls, external streams and unresolved bindings remain separate. Semantic correctness remains unverified. Structural failures block documentation. Missing sections, components and upstream citation gaps require review. Offline runs use deterministic facts and have no model submission counts.

The workflow downloads Azure source blobs in chunks into run-scoped temporary storage and checks their digest. It packages releases into file-backed ZIPs. Large rendered assets are spooled to disk. The member limit bounds individual decodes. Repository-wide facts, indexes and the structured documentation still grow with the repository. See the [engineering validation report](engineering-validation.md) for measured scale and execution results.

### Reproduction

Use Python 3.12, requirements.txt, pytest, Doxygen and Graphviz dot on PATH. The suite uses the bundled synthetic CLMAPP ZIP. It isolates local deployment settings and uses a mock HTTP transport for direct model scenarios.

~~~powershell
$env:SAVE_SYNTHETIC_REPORT = '1'
.\.venv\Scripts\python.exe -m pytest -p no:cacheprovider -q --tb=short --show-capture=no --durations=5
~~~

The optional export writes .runtime/gap-validation/release.zip and trace.json. The test injects a first-attempt A2 timeout, exercises recovery and both review gates, publishes in a temporary local store and checks the results against known source facts.
