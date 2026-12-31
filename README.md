# AS400 Documentation CLI

The CLI snapshots an approved IBM i source export and generates a searchable Doxygen business reference with Graphviz diagrams, source links and a downloadable ZIP. A3 first writes one consolidated `.dox` file and waits for SME review before Doxygen runs; the rendered draft then uses the existing version-specific review gate. CLMAPP is the supplied synthetic benchmark. [Business-module site contract](docs/business-module-reference.md)

## Current local review draft

[Open the published AS400Documentation revision 2 on port 8030](http://127.0.0.1:8030/). This direct-mode release was generated from the VM folder `/home/azureuser/AS400-Documentation/sourcefiles`, streamed by remote `tar` over verified OpenSSH, with A1/A2/A3 on Azure OpenAI `gpt-5-mini`.

To reopen the saved draft when the viewer is stopped, run:

```powershell
$env:APP_MODE = 'local'
$env:AGENT_RUNTIME = 'direct'
$env:APP_DATA = '.runtime/hybrid-reconciliation-eadeb7e3fa9d4ba0adbe30664ae75d7b'
$project = '5e02e369072d400da61d49782e5cb2d9'
$viewerPort = 8030
# Source snapshot, checkpoints, run state and saved bundles for this run are under this APP_DATA directory.
.\.venv\Scripts\python.exe -m app.cli serve $project --port $viewerPort
```

Run `18da10777f49467fad1acb7a3b60f42d` contains 134 source files. Discovery, A1/A2 analysis, A3 documentation, evidence validation and assembly completed. Revision 2 was approved and published. Quality summary: 98.1% source coverage, 100% verified citations, score 95.5%; some quality gates still report unmet findings.

The pipeline now keeps project-scoped, compressed decoded source-member caches and exact-input A1/A2/A3 phase checkpoints in the artifact store. Cache identities include source and implementation fingerprints, evidence policy, model deployment and prompt/template inputs; cache hits are visible in phase metrics. Source cache entries contain source text and have the same project-scoped access boundary as the original export. Per-run Doxygen workspaces are retained at `.runtime/package-work/run-<run-id>-revision-<revision>` and include the `.dox` inputs and renderer outputs. Starting a subsequent CLI run removes retained workspaces for runs that are no longer active. [Checkpoint and cache design](docs/architecture.md)

Discovery persists `repository-manifest.json` and `dependency-graph.json` with file and inferred-directory inventory, content hashes, classifications, explicit ownership/exclusion dispositions, evidence-span IDs, and source-backed dependency locations. A1 and A2 can page through the complete inventory with the read-only `list_repository` tool and retrieve supporting source through `read_source`. For each A1/A2 source batch, the analysis output includes a per-agent file ledger with evidence-span outcomes, submitted line ranges and batch identifiers; failed spans do not count as processed, while a successful split/retry does. The read-only execution trace joins these records to phase artifact references without storing prompts or private reasoning. A deterministic pre-A3 report separates inventory, evidence submission, citation-based file coverage, dependency resolution and structural output validation; missing required batches require explicit partial mode, and partial publication requires recorded approval. The final bundle includes the manifest and dependency graph alongside the coverage ledgers. A3 reads reusable section-specific instructions and acceptance criteria from `blueprints/agents/A3/section-prompts.json`. Doxygen consumes one `doxygen-input/documentation.dox` file containing the complete page set. The generated `doxygen-page-map.json` maps every documentation page back to that file. See [repository completeness and limits](docs/repository-completeness.md).

Inspect a saved run's execution metadata with `trace`. Compare candidate and reference bundles only when their embedded source hashes match using `compare-docs`; its report measures coverage overlap and does not certify semantic correctness.

```powershell
.\.venv\Scripts\python.exe -m app.cli trace $project
.\.venv\Scripts\python.exe -m app.cli compare-docs candidate.zip reference.zip --output comparison.json
.\.venv\Scripts\python.exe -m app.cli agent-run $project --agent A1 --reason 'Recheck program analysis after a parser fix.'
.\.venv\Scripts\python.exe -m app.cli agent-run $project --agent A3 --reason 'Review documentation synthesis against the saved A1/A2 outputs.'
```

`agent-run` writes a separate, traceable result and does not advance or replace the main workflow artifacts. A3 requires the current run's completed, structurally valid A1/A2 outputs. Independent A3 uses the latest successful A1 and A2 overrides for the same revision and source. Use `promote PROJECT EXECUTION --revision N --reason TEXT` to create a draft revision from a validated result. Use `abandon` to close an interrupted independent execution. See [limits, cleanup, checkpoints and validation](docs/repository-completeness.md).

## Local POC

New to the project? Follow the [Windows PowerShell setup and run guide](RUN_PROJECT.md) for a first run, review, resume and export.

Use Python 3.12. Install Doxygen to render the website and Graphviz to render the diagrams. Set `DOXYGEN_PATH` and `GRAPHVIZ_DOT` if they are outside PATH.

Stop the current viewer before using port 8030 for a separate run, or choose a free port and use it in the URL.

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
$env:APP_MODE = 'local'
$env:APP_DATA = '.runtime/headless'
$viewerPort = 8030
.\.venv\Scripts\python.exe -m app.cli run tests/fixtures/AS400_CLMAPP_Synthetic_Source.zip --name 'CLMAPP' --interactive --port $viewerPort --timeout 14400
```

### Ingest a source folder from a remote VM

The CLI fetches a configured remote folder through an OpenSSH connection: it runs remote `tar` over SSH and streams the archive to the operator machine, then validates and snapshots the extracted files before starting the normal pipeline. Set `SOURCE_SSH_HOST`, `SOURCE_SSH_PORT`, `SOURCE_SSH_USER`, `SOURCE_SSH_REMOTE_PATH`, `SOURCE_SSH_IDENTITY_FILE`, and `SOURCE_SSH_KNOWN_HOSTS` in ignored `config/.env` (see `config/.env.example`). Existing `SOURCE_SFTP_*` names remain accepted for compatibility. On the application machine, install the system OpenSSH client, make the private identity and independently verified `known_hosts` file readable, and allow outbound TCP to the VM SSH port. On the remote Linux VM, enable the SSH server, install `tar`, and grant the account read/traverse permission on the approved source directory. Strict host-key checking stays enabled; password authentication is not used. Local staging storage must be writable and large enough for extraction and the immutable project snapshot. `python -m app.cli stage --help` shows the standalone staging preflight interface; the staging operation fails early when the client, identity, known-hosts file, path or port is unavailable.

For this workstation, the current SSH source root is `/home/azureuser/AS400-Documentation` on port `443`. The optional `SOURCE_SSH_EXCLUDE_ROOT` setting in `config/.env` accepts a JSON list of top-level names or shell-style patterns. The remote tar process skips matching entries before transfer. For example, `SOURCE_SSH_EXCLUDE_ROOT='[".venv",".git",".runtime"]'` skips those directories while keeping sibling source folders. An empty list transfers the entire root. Use the public VM address when running from this workstation, and set the identity path to `C:/AS400/brandnew-AS400_key.pem`. After adding a verified known-hosts file path, run:

```powershell
.\.venv\Scripts\python.exe -m app.cli run-remote --name 'IBM i Documentation' --interactive --port 8030 --timeout 14400
```

The SSH key is used only by the CLI to stream the folder. The pipeline snapshots it into the project artifact store before processing, so the worker does not need a live SSH connection.

After A3, the CLI prints the consolidated `.dox` path and SHA-256 and pauses with `approve / leave`. Review or edit that file, then enter `approve` (or use `approve $project --revision <revision> --dox-file <path>` in a separate terminal). Doxygen then runs from those exact approved bytes, without rerunning A1, A2 or A3. After the HTML draft is ready, open it at [http://127.0.0.1:8030/](http://127.0.0.1:8030/) and enter `approve` for the existing rendered-draft gate, then `proceed` to publish. The same URL serves the release while the command remains open. Other choices include `reject` with a reason, `revise rules` to rewrite and review only Business rules and processing logic, `rerun discovery` to rerun an earlier phase, and `leave` to save the checkpoint. Continue a saved run with `resume $project --interactive --port $viewerPort --timeout 14400`. An interrupted or timed-out wait retains its project and artifacts.

The manual includes a feature index, linked functional units and rules, field-level DDS and SQL declarations, consolidated relationship views, and archived source excerpts at cited lines. The ZIP contains those excerpts, so distribute it with the same access controls as the export. Each Golden Template includes a content contract and an illustrative sample as input to A3.

Open **Developer maintenance** on the generated home page for the searchable object and symbol reference, per-object change impact, signature and file contracts, and the IBM i operations guide. Object and source pages link both ways. The same maintenance data is available under `maintenance` in `documentation.json`.

Use the **Coverage and quality report** to distinguish verified source citations, model review, and SME acceptance. It reports unavailable reference-based measures as `NOT VALIDATED`. The bundle manifest lists sizes and hashes for the generated assets. Source excerpts redact recognized credentials and SQL seed payloads while keeping original line coordinates and snapshot hashes. Keep the original export in controlled storage.

To use a local or mapped folder, pass its root in place of the ZIP. The CLI preserves relative member paths and the export manifest in the snapshot. It prints the project and run IDs as soon as the run is registered. Use the project ID with `status` in a second terminal while the run is processing. The original command writes its JSON report to standard output when it reaches a review gate, a terminal state, or its wait limit.

Omit `--interactive` to keep the separate commands and machine-readable output.

```powershell
$project = '<project-id-from-run>'
.\.venv\Scripts\python.exe -m app.cli status $project
.\.venv\Scripts\python.exe -m app.cli approve $project --revision 1 --dox-file .runtime\package-work\run-<run-id>-revision-1\doxygen-input\documentation.dox
.\.venv\Scripts\python.exe -m app.cli export $project draft-v1.zip --draft 1
.\.venv\Scripts\python.exe -m app.cli approve $project --revision 1
.\.venv\Scripts\python.exe -m app.cli publish $project
.\.venv\Scripts\python.exe -m app.cli serve $project --port $viewerPort
```

Open [http://127.0.0.1:8030/](http://127.0.0.1:8030/) when using the port above. The viewer serves one selected bundle on loopback. To preview a draft, launch `serve` with `--draft <revision>`. Restart the viewer after publishing a new version to switch the displayed bundle.

## Structured review and refinement

Provide feedback as a JSON file with a `draft_revision` and one or more items. Identify the section, give a comment, and choose `agent` or `engineering`. You can include a claim ID, source path and line, HTML fragment, and attachments relative to the feedback file. Use a required restart phase on engineering items. The CLI returns an ID for each item. [Example packet](samples/clmapp-review.json)

Feedback also accepts a stable `rule_id` in the Rules section and a `severity` of `note`, `minor`, `major`, or `critical`. For critical agent feedback, rerun with the finding ID and use `address` on the revised draft before approval. The project history retains the finding and disposition.

```powershell
.\.venv\Scripts\python.exe -m app.cli feedback $project review.json
.\.venv\Scripts\python.exe -m app.cli rerun $project --automatic --item '<agent-item-id>'
.\.venv\Scripts\python.exe -m app.cli attachment $project review-copy.pdf '<engineering-item-id>'
.\.venv\Scripts\python.exe -m app.cli address $project '<engineering-item-id>' --change-ref '<commit, work item, or review record>'
.\.venv\Scripts\python.exe -m app.cli rerun $project --phase discovery --item '<engineering-item-id>'
.\.venv\Scripts\python.exe -m app.cli rerun $project --phase documentation --section database --comment 'Clarify the declared relationships.'
```

Engineers can change the versioned [blueprints](blueprints), [IBM i parser](app/discovery.py), or [assembly engine](app/assembly.py), then record the change and regenerate. Open engineering items and fixes without a regenerated draft block approval. A manual rerun can also accept a comment via `--comment`. The run preserves earlier drafts for comparison.

The manual includes a searchable symptom and result-code catalogue, member walkthroughs, source-ordered CL workflows, and a logical data model. Follow these views to the original source and exported object references. Coverage and citation checks appear separately from semantic accuracy, native runtime behavior, and IBM i maintenance acceptance.

Use `rerun $project --phase documentation --section calculation-gaps` to refine business calculations in a saved direct-mode draft. The pipeline reuses accepted findings and targets members with uncovered calculation expressions. [GAP-01 calculation documentation](docs/gap-01-calculations.md)

## Validated CLMAPP walkthrough

With the renderers configured, generate a synthetic example that submits inventory feedback, reruns Discovery, approves v2, and publishes the ZIP:

```powershell
.\.venv\Scripts\python.exe -m scripts.headless_demo
$demoProject = (Get-Content samples/execution-results.json -Raw | ConvertFrom-Json).project_id
.\.venv\Scripts\python.exe -m app.cli serve $demoProject --port 8030
```

- [Generated CLMAPP release ZIP](samples/clmapp-documentation.zip)
- [Structured CLMAPP documentation](samples/clmapp-documentation.json)
- [Validation report](samples/validation.md)
- [Revised architecture](docs/architecture.md)
- [SSH staging and Azure target](docs/azure.md)

## Enable Azure model execution

Three code-first MAF agents call Azure OpenAI directly. A1 and A2 interpret original source spans, and A3 authors the documentation. To enable them locally, copy the settings from `config/.env.example`, set the model endpoint and deployment names, and sign in with Azure CLI or set a local API key. Run `python -m app.cli check-model` before selecting your ZIP. Local deterministic mode remains available for testing. [Azure setup and verification](docs/azure.md#direct-azure-openai)

Hybrid bundles include `member-coverage-ledger.json` and `source-coverage-ledger.json` for source and program review. See the implementation matrix for the maintenance benchmark, evidence policy and native verification requirements. [Semantic maintenance validation](docs/semantic-maintenance-closure.md)

The evidence phase checks citations deterministically and makes zero model requests. Semantic acceptance remains part of SME review before publication.

