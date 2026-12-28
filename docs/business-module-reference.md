# IBM i business-module documentation

The active site contract is `blueprints/golden/business-site.json`. The A3 blueprint in `blueprints/golden/business-site-authoring.md` defines the application and module writing tasks. `blueprints/ibmi/finding-kinds.json` provides internal workflow and feedback categories. The generated navigation is driven by the business-site contract and source-backed modules.

## Reference mapping

The supplied home page introduces the application with background, key features, authorization, primary workflow, documentation purpose, product hierarchy and personas. The supplied navigation has 14 entries below its root. It contains the overview, a primary module, nine individual business modules, packages, classes and files. Its navigation script loads child arrays and synchronizes the selected item with the page or anchor. A read-only recursive inspection resolved 2,264 lazy branch files and 63,996 distinct page or anchor destinations. All referenced HTML pages were present in the supplied export.

The IBM i adapter generates the equivalent hierarchy from the approved export. A3 synthesizes application-level capabilities and authors functional and technical descriptions with source references. A capability requires an explicit business classification and a cited executable member before it receives a module page. Visible module topics adapt to the available findings, display controls, source relationships, database access and contracts. The file tree includes every archived file, with source pages for eligible readable members and availability information for other files. Packages use declared libraries or export source areas. Data structures and callable entries use original IBM i meanings.

The generated site uses native Doxygen navigation, search and styling. Graphviz draws source-observed relationships. The local host currently provides Doxygen 1.18.0. The supplied site is a reference for hierarchy and presentation. Its application names, native navigation destinations and proprietary content are excluded from authoring and assembly.

## Output and validation

- `index.html`, `navtreedata.js`, generated lazy branches and the native `search/` index are the public site.
- `site-model.json` describes the page tree, modules, topics and file-to-source paths. `site-contract.json` describes the applicable topic families.
- `documentation.json` contains structured workflow findings, source evidence, and quality metrics for existing validation tools.
- `Doxyfile`, `doxygen-input/`, and DOT and SVG files document how the site was built. Doxygen input files are generated documentation adapters.
- `reference-conformance.json` records navigation coverage, anchors, search assets and source mappings. `bundle-manifest.json` records the immutable source hash and asset hashes.
- A1, A2 and A3 use Azure OpenAI in direct mode. A3 provides the semantic documentation. The evidence phase performs deterministic checks and records zero model requests. Publication requires the current revision’s SME approval.

Install Doxygen and Graphviz locally, then use the existing `run`, `export` and `serve` commands. The Azure rendering job installs both tools. The output is suitable for offline viewing through the local HTTP viewer. Native IBM i behavior, effective authorities and semantic completeness need separate verification.

The warehouse validation exercised all three Azure roles on a separate synthetic application. A3 discovered its stock reservation capability, and its generated site passed both targeted source-anchored maintenance scenarios. A headless Edge check loaded the module index, native tree, search assets and Doxygen stylesheet over loopback.

The expanded contract generates peer business-module pages, a hierarchical File List, clickable module and dependency diagrams, and separate applicability, diagram-link and maintenance-journey artifacts. The diagram validator resolves every generated SVG link against the bundled site. The topic report distinguishes retained direct evidence from completeness and independent accuracy. `maintenance-journeys.json` records operation and workflow links only when supported by the available relationship evidence.

Use the [comprehensive enhancement matrix](comprehensive-enhancement-matrix.md) for requirement-by-requirement verification and evidence limitations. Run `scripts/compare_reference_quality.py` on two bundles from the same approved export, and `scripts/check_reference_browser.py` against the loopback viewer for navigation, search and source checks.
