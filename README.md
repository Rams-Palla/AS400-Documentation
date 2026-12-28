# AS400 Documentation CLI

The CLI snapshots an approved IBM i source export and generates a searchable Doxygen business reference with Graphviz diagrams, source links and a downloadable ZIP. It stops at a version-specific SME review gate. CLMAPP is the supplied synthetic benchmark. [Business-module site contract](docs/business-module-reference.md)

## Current local review draft

[Open CLMAPP revision 81 on port 8030](http://127.0.0.1:8030/). This direct-mode review draft uses `AS400_CLMAPP_Synthetic_Source.zip`, preserves the A1/A2/A3 Azure OpenAI `gpt-5-mini` assignments, and adds DSI-01 data structure, interface, field-lineage and validation catalogs. [Revision 81 ZIP](.runtime/gap-05-dsi-01/targeted-evidence-v81.zip) · [DSI-01 status](docs/gap-05-dsi-01.md) · [Data Structure Catalog](http://127.0.0.1:8030/data-structure-catalog.json) · [Interface Catalog](http://127.0.0.1:8030/interface-catalog.json) · [Field Lineage](http://127.0.0.1:8030/field-lineage.json) · [DSI Validation](http://127.0.0.1:8030/data-relationship-validation.json) · [DSI relationship diagram](http://127.0.0.1:8030/data-structures.svg) · [Business Rule Index](http://127.0.0.1:8030/business_rule_index.html)

To reopen the saved draft when the viewer is stopped, run:

```powershell
$env:APP_MODE = 'local'
$env:AGENT_RUNTIME = 'direct'
$env:APP_DATA = '.runtime/gap-04-path-sensitive'
$project = 'c7b640ffb25f4205ab1f272735243264'
$revision = 81
$viewerPort = 8030
# Source, checkpoint, run state and saved bundles are under .runtime/gap-04-path-sensitive.
.\.venv\Scripts\python.exe -m app.cli serve $project --draft $revision --port $viewerPort
```

The v81 export is also saved at `.runtime/gap-05-dsi-01/targeted-evidence-v81.zip`. The current run reuses the v77 analysis and documentation checkpoints; the assembly rebuild made no A1, A2 or A3 model requests.

The pipeline now keeps project-scoped, compressed decoded source-member caches and exact-input A1/A2/A3 phase checkpoints in the artifact store. Cache identities include source and implementation fingerprints, evidence policy, model deployment and prompt/template inputs; cache hits are visible in phase metrics. Source cache entries contain source text and have the same project-scoped access boundary as the original export. [Checkpoint and cache design](docs/architecture.md)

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
.\.venv\Scripts\python.exe -m app.cli run AS400_CLMAPP_Synthetic_Source.zip --name 'CLMAPP' --interactive --port $viewerPort --timeout 14400
```

At the review prompt, open the draft at [http://127.0.0.1:8030/](http://127.0.0.1:8030/). Enter `approve` after reviewing the draft and `proceed` to publish it. The same URL serves the release while the command remains open. Other choices include `reject` with a reason, `revise rules` to rewrite and review only Business rules and processing logic, `rerun discovery` to rerun an earlier phase, and `leave` to save the checkpoint. Continue a saved run with `resume $project --interactive --port $viewerPort --timeout 14400`. An interrupted or timed-out wait retains its project and artifacts.

The manual includes a feature index, linked functional units and rules, field-level DDS and SQL declarations, consolidated relationship views, and archived source excerpts at cited lines. The ZIP contains those excerpts, so distribute it with the same access controls as the export. Each Golden Template includes a content contract and an illustrative sample as input to A3.

Open **Developer maintenance** on the generated home page for the searchable object and symbol reference, per-object change impact, signature and file contracts, and the IBM i operations guide. Object and source pages link both ways. The same maintenance data is available under `maintenance` in `documentation.json`.

Use the **Coverage and quality report** to distinguish verified source citations, model review, and SME acceptance. It reports unavailable reference-based measures as `NOT VALIDATED`. The bundle manifest lists sizes and hashes for the generated assets. Source excerpts redact recognized credentials and SQL seed payloads while keeping original line coordinates and snapshot hashes. Keep the original export in controlled storage.

To use a local or mapped folder, pass its root in place of the ZIP. The CLI preserves relative member paths and the export manifest in the snapshot. It prints the project and run IDs as soon as the run is registered. Use the project ID with `status` in a second terminal while the run is processing. The original command writes its JSON report to standard output when it reaches a review gate, a terminal state, or its wait limit.

Omit `--interactive` to keep the separate commands and machine-readable output.

```powershell
$project = '<project-id-from-run>'
.\.venv\Scripts\python.exe -m app.cli status $project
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

