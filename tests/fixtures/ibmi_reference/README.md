# Independent IBM i source reference

This fixture is a small, synthetic source collection curated by reading the
versioned source members. `reference.json` records expected dependencies and
material assertions independently of discovery output and agent narratives.
The schema is application agnostic: each dependency has a stable ID, source
path and one-based inclusive line coordinates, category, stated target,
resolution disposition, resolved export member, and analyst roles. Each
business assertion has its own ID, coordinates, proposition, outcome, and
roles. Distinct IDs and one-to-one matching preserve multiple findings on a
shared line or evidence span.

The technical sample covers free-form RPGLE, CLLE, DDS physical and logical
files, a Db2 SQL member, a copybook, program calls including an unresolved
external program, file and record operations, and SQL read, update, insert,
and delete. The assertions cover reservation, rejection, quantity change,
and deletion outcomes. No production application or customer source is used.
`DEPEND.CLLE` adds independently curated continued calls, asynchronous
submissions, repeated sites, literal and symbolic overrides, and negative
controls for comments and quoted command lookalikes. D001–D011 and B001–B005
retain their original expectations. D004 is the known CHAIN defect reserved
for Task 02.5.

This is a bounded regression sample, not a representative IBM i corpus. It
does not establish performance on fixed-format RPG, embedded SQL, dynamic
calls, ambiguous libraries, service programs, multi-member copy expansion,
encoding variants, or large exports. Exact proposition/outcome labels are a
review interface: a person must check narrative meaning against source before
submitting observed assertions. The comparison utility cannot determine
semantic equivalence of arbitrary prose. An omitted `assertions` observation
means semantic preservation was not measured; an empty list means the reviewed
output preserved none.

From the repository root in PowerShell:

```powershell
& .\.venv\Scripts\python.exe -B -m scripts.reference_quality --baseline
& .\.venv\Scripts\python.exe -B -m scripts.reference_quality --observed .\observed.json
```

`observed.json` has `dependencies` and optionally `assertions` arrays using
the fields in `reference.json`. The first command scans the source members
directly and scores dependencies only. It does not run agents, pytest, or the
documentation pipeline. Thresholds in the report are future targets, not a
certification gate.
