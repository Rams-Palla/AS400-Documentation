# GAP-05 — DSI-01 implementation status

The generated DSI-01 package reuses the existing source inventory, `record_layouts`, `data_access`, `field_usage`, `screen_formats`, dependency reconciliation and relationship views. It publishes `data-structure-catalog.json`, `interface-catalog.json`, `field-lineage.json` and `data-relationship-validation.json`, plus connected Data Dictionary, Interface Reference and Field-Level Lineage pages.

The catalog records source-declared field attributes and source coordinates; data access and call relationships are deterministic source inferences. It does not equate a declaration with runtime execution, or match fields by name alone. The DSI diagram is generated from the same canonical relationships and navigates to member pages.

## Current validation scope

The v80 validation found 62 extracted structures, 79 interfaces, 176 explicit field-use mappings, 376 resolved dependency candidates, 68 unresolved dependencies and 2 runtime bindings requiring IBM i verification. Its mechanical source-coordinate and relationship checks pass. Twenty-seven layouts have no extracted fields, 34 interfaces lack matched parameter maps, and no interface is represented as fully mapped.

DSI-01 acceptance remains **partial**. The validator does not certify complete COBOL/RPG hierarchy coverage, parameter-by-parameter caller/callee agreement, complete SQL host-variable mapping, semantic inbound/outbound direction, or source-to-sink lineage across every transformation and branch. Those gaps are retained as limitations; no runtime execution was verified. Only the CLMAPP synthetic fixture was tested, so this is not cross-application certification.

The source export is preserved unchanged. Existing GAP-01 through GAP-04 artifacts and their release checks are carried forward from v77.
