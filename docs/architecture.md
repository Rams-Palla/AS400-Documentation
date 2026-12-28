# Revised AS400 documentation architecture

This implementation follows `AS400_Architecture_AI_First_Revision.pptx` and `Change in approach.docx`. The CLI POC generates source-backed HTML and supports structured review. The customer target stages an approved export on a VM or VDI before ingestion.

```mermaid
flowchart LR
    SSH["Approved SSH/SFTP export"] --> Mapped["Read-only mapped VM/VDI folder"]
    ZIP["Local ZIP or folder"] --> CLI["CLI operator / job trigger"]
    Mapped --> CLI
    CLI --> Controller["Local checkpoints or Azure Durable Functions"]
    Controller --> Discovery["Deterministic source inventory and preservation"]
    Discovery --> A1
    Discovery --> A2
    subgraph Roles["Microsoft Agent Framework roles"]
      A1["A1 Program Analyst"] --> A3["A3 Consolidated data points"]
      A2["A2 Data and Integration"] --> A3
    end
    Roles --> Model["Azure OpenAI Responses API"]
    A3 --> Evidence["Deterministic evidence validation"]
    Evidence --> Assembly["Python + Golden Templates + Doxygen + Graphviz"]
    Assembly --> SME["Version-specific SME review"]
    SME -->|Approved| Release["Searchable HTML, JSON and ZIP"]
    SME -->|Structured items| Controller
```

## Source and agents

The CLI stores an immutable ZIP snapshot with a digest. Discovery indexes paths, manifest metadata, member encodings, line counts and hashes. A1 and A2 run concurrently and receive bounded original source spans, including members with no parser matches. Parser facts and related paths are supplementary hints. A1 focuses on program behavior, while A2 also examines DDS and discovers dependencies. A1 and A2 can read a limited number of related spans by an exact export path or a unique member name.

A3 applies the business-module authoring contract to members, the application and discovered capabilities. It preserves observed, inferred and unresolved certainty. The evidence phase makes zero model calls. Python checks member hashes and ranges, excludes blocking claims, and builds the native Doxygen site and Graphviz diagrams. The generated navigation links business modules to technical references, libraries, layouts, files and original source. Runtime bindings and unknown record attributes remain gaps for SME review. [Business-module site contract](business-module-reference.md)

The interactive CLI calls the same local or Durable workflow actions as the separate commands. A revision-specific review gate precedes publication. Section rework uses an earlier authored artifact as its base, runs A3 for the selected section, and revalidates citations across the full revised draft. Assembly and publication always operate on the complete revised document.

## Manager review coverage

| Requirements | Implementation and validation |
| --- | --- |
| IMP-01–08 | A1 identifies functional units and capability names. A3 writes named, evidence-linked paragraphs and rules. The HTML indexes features and links rule groups, technical units, and cited source lines. The simulated Responses integration exercises this navigation and section rework. |
| IMP-09–13 | The record catalog extracts DDS and SQL declarations. The graph consolidates evidence for directed relationships on unique nodes and retains cyclic and multi-hop connections. Tests cover same-name members across libraries and distinct SQL tables in one member. |
| IMP-14 | The SVG and accompanying relationship table use the consolidated graph. Visual comparison with the manager's referenced example requires that example. |
| IMP-15–18 | A3 uses the 15 versioned content contracts and illustrative examples, with an evidence-checked revision path for an individual authored section. The contracts are ready for SME review. |
| IMP-19–20 | The published HTML supports searching for features and fields, navigation to source excerpts, and inspection of section gaps, coverage, and validated links. |

For the same `sourcefiles.zip` digest as the earlier direct draft, the refreshed full local run published 15 sections with 62 record layouts, 334 field declarations, and 12,161 checked links. The earlier draft did not have structured functional indexes, record catalogs or consolidated relationship views. The refreshed local run verifies structural changes and the approval flow. Live model validation returned HTTP 401, so semantic comparison of two live runs remains pending.

New direct-mode runs use source-first analysis. Existing runs retain their original analysis input and can complete review or publication without recomputing earlier artifacts. Deterministic mode remains available for offline tests.

Source and processing reuse is explicit. The discovery checkpoint is keyed by project, source archive SHA-256, and the discovery implementation hash. A per-member decoded-source cache is keyed by project, source SHA-256, source inventory, evidence/redaction policy, parser implementation, and dependency lock file. The cache stores compressed decoded lines so later activities can avoid downloading and unpacking the original archive. These entries contain source text and remain in the same project-scoped artifact store as the original export; they are not shared across projects. Workers also keep one decoded snapshot in process memory while warm.

Whole-agent phase checkpoints reuse A1, A2, or A3 output only when the source, discovery result, evidence policy, runtime, model endpoint/deployment, feedback, section, prior authoring input, application name, validation profile, application code, versioned blueprints, and dependency lock all match. A checkpoint hit reports zero new model requests and records how many requests the saved result avoids. The existing per-request Azure response cache remains available for partial matches. A changed fingerprint causes recomputation. Durable task artifacts and job receipts still protect retries after a phase has started.

## Review and ownership

Feedback packets reference a draft revision and can contain multiple anchored items, line-numbered source references, and attachments. Agent items may be routed from the comment or assigned a restart phase by the operator. Engineering items require a change reference and regeneration from the required phase or earlier before approval. The feedback attachments are stored by digest and can be retrieved by an operator. Agents receive the structured text and references. Files stay in the evidence store.

The CLI is the local checkpoint controller. Its Windows/Linux lock limits concurrent local CLI workers per state directory. In Azure, Durable Functions owns workflow state and uses Container Apps Jobs for discovery and rendering. The workflow worker runs A1–A3 and sends structured inference requests directly to Azure OpenAI Responses with Entra authentication. Evidence lookup reads the current invocation payload. Workflow rules route clear feedback and can ask A3 to interpret ambiguous comments. Each workflow pins its runtime and model configuration and retains authoritative approvals and versioned artifacts. [Azure OpenAI Responses API](https://learn.microsoft.com/azure/foundry/openai/how-to/responses)

The loopback viewer reads one generated bundle for testing and review. The deployment pipeline builds the workflow and processing images. Live inference and Azure workflow validation require an authorized Azure environment.

