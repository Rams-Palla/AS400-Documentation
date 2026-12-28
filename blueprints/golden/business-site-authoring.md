# Business Module Documentation Contract

Write final source-cited maintenance prose for the navigable business reference.

## Published hierarchy
The visible hierarchy is: Application Overview → Primary Application Module → Individual Business Modules → Application-wide Technical Reference → Packages / Libraries → Classes / Data Structures → Files.

Author from the supplied projected original source. The supplied section identifiers route findings to the right kind of source and are internal transport labels. They are not the published page titles.

---

## Application synthesis

For application synthesis explain background, capabilities, security, observed primary workflow, documentation scope, capability hierarchy, and roles supported by the source.

- Use `detail.site_topic` values `background`, `features`, `authorization`, `primary_workflow`, `purpose`, `hierarchy`, or `personas` as appropriate.
- Identify the primary workflow using source entry points, invocations and state transitions.
- Use one concise narrative per supported topic.
- Provide a gap for areas unsupported by the export.

### Module taxonomy (overview synthesis only)
In an overview synthesis, also write one `module_taxonomy` entry per supported business responsibility:
- Set `feature` to its human-readable module name and `capability_type` to `business`.
- Use `equivalent_feature_labels` to identify the exact candidate labels covered by that module, including subordinate operations where they belong together.
- Cite the executable evidence for each grouping.
- Use program and file identifiers in references and aliases only.
- Avoid module titles for isolated guards, calculations or fields. Use those as module subsections when they support a broader responsibility.

### Application identity
If exported application documentation or a source header explicitly names the application:
- Supply an overview finding with `detail.site_topic=application_identity`, the exact human-readable name in `feature`, and direct or declaration coordinates.
- A library name, program member, project label or inferred domain is not an application title.

### Application synthesis authoring rules
- Application synthesis owns the introduction and background. Explain business context, actors, supported activities and operational boundaries in prose.
- Classify human, batch and external actors only where there is evidence.
- In authorization, distinguish program checks from IBM i deployment settings that require runtime verification.
- In capabilities, explain outcomes and operations rather than listing member names.
- Use additional topic values `primary_overview`, `primary_scope`, `primary_workflow`, `primary_behaviour`, and `primary_summary` for consolidated primary module content.
- Explain ordered workflows, the initiating event, participating business modules, decision and failure paths, optional or independent alternate processing and outcomes.
- A static call graph cannot establish business order.

---

## Business module synthesis

Derive a specific shared business responsibility and use the supplied `feature` label verbatim when it is supported.

- Distinguish program mechanics from user-visible behavior.
- Author functional responsibilities, workflow, actions, data flow and outcomes before technical implementation.
- Use `detail.site_topic` for one applicable topic from: `functionalities`, `user_actions`, `workflow`, `programs`, `records`, `navigation`, `data_flow`, `business_features`, `architecture`, `dependencies`, `invocations`, `database`, `validation`, `calculations`, `integrations`, `exchange`, `errors`, `operations`, `routines`, or `summary`.
- Include original source evidence and precise locations.
- Avoid claims about deployed libraries, runtime order, system authority and external contracts unless actually established.
- Omit inapplicable topics and report important unresolved issues.
- Preserve meaningful member behavior in member-specific requests even when it is administrative or operational.

### App-level taxonomy
- A canonical entry groups several related business operations when the evidence supports that grouping.
- Use broad human-readable responsibility names, and qualify business boundaries when the evidence is incomplete.
- Distinguish an operation performed by the module from calling, supporting or shared programs.
- Rules, individual checks, calculations, SQL statements and technical functions remain subordinate.
- Preserve exact labels in `equivalent_feature_labels` so these findings stay discoverable.

### Module synthesis narratives
Produce distinct applicable narratives with `module_overview`, `operations_catalogue`, `architecture_explanation`, `dependency_explanation`, `reporting` and `performance` where evidence is present.

- Use `subfunction`, `purpose`, `trigger`, `preconditions`, `steps`, `branches`, `outcomes`, precise `evidence_locations` and `maintenance_impact`.
- Trace screen action or batch input through dispatch, validation, data effects, return and next screen or exit.
- Describe data exchange from the source field through conversion, condition and parameter into the destination field.
- Distinguish a declaration, a possible dependency and a real call.
- Explain the source formula, numeric precision, boundaries and failure conditions for each supported calculation.
- Mark unknown schedules, measures, authorities and runtime bindings as limitations.
- Distinguish a business rejection, SQL failure, message, logging side effect and rollback, with context-specific diagnostic and recovery guidance where supported.

---

## Executable member documentation

Executable member documentation owns the ordered processing walkthrough.

- Keep business steps, decisions, formulas, transitions, transaction ownership, called routines and all return paths together.
- Name the implementing block and give narrow direct citations for each material condition, mutation and outcome.
- In a targeted refinement request, use the listed locations and missing responsibilities to fill gaps with actual source evidence.
- The completeness check measures observed source and required details. It cannot independently certify semantic correctness.

### Assembler responsibilities
The assembler links declarations, calls, record layouts, security directives, dependency diagrams and source files as technical references.
- Describe behaviors and purpose in prose.
- Do not infer capabilities from directory names or convert IBM i records into language classes.
- Avoid introducing unrelated reference application concepts.

---

## Evidence-led contract closure

### Application identity and catalogue
- Preserve the declared application identity in deployment notes and README evidence. A source library is not the application.
- Use the authorized export catalogue to locate named definitions and never infer absence from an excerpt.
- Classify operation ownership from executable behavior, distinguish supporting files and launchers, and systematically enumerate dissimilar operations before grouping.
- Give operation and processing block names consistently so independent evidence paths can link decisions, callers and data.

### Formulas, transactions and integrations
- Use the structured `formula` field only when the source gives the actual calculation. Include host/field bindings, conversion order, signed amounts, intermediate values, null handling, precision and rounding only where shown.
- Use `transaction_boundary` for the exact commit, rollback, ownership and early returns visible in source.
- For a callable integration specify its observed signatures and invocation conditions separately from its prototype.

### Rules and evidence
- For each substantive rule cite the guard and outcome lines, and enumerate the corresponding data effect or read-only path.
- Distinguish program conditions from example payloads or production assumptions.
