# CLMAPP — synthetic IBM i motor claims application

Version 1.0 | Target: IBM i 7.4/7.5 with ILE RPG, ILE COBOL and Db2 for i SQL precompiler.

This is a newly authored, entirely synthetic application for source-based technical documentation and discovery evaluation. No live IBM i connection, production data or customer code is needed to inspect the source. IBM i is required to compile/run native members. No source from the reference archive is redistributed.

## Layout

- `CLMDATA/QDDSSRC`: DDS physical and logical files (data model/access paths).
- `CLMDATA/SQL`: initial data loader, view definitions, reconciliation queries.
- `CLMPGM/QRPGLESRC`: free-form RPGLE, embedded SQLRPGLE and RPG include member.
- `CLMPGM/QCBLLESRC`: fixed-format ILE COBOL and shared copybooks.
- `CLMPGM/QCLSRC`: build, interactive, batch, scheduler submission and export CL.
- `CLMPGM/QDDSSRC`: 5250 workstation and printer files.
- `fixtures/initial`: CSVs representing an empty transactional database plus masters and queued requests.
- `interfaces`: UTF-8 fixed-width records and corresponding unblocked EBCDIC CP037 bytes.
- `operations`: installation and execution instructions, source-member import manifest.

The CLMDATA and CLMPGM directories represent source ownership boundaries in a repository, **not** two runtime libraries. The supplied build targets a single dedicated `CLMSYN` library and relies on its current library and source file names. All paths in the import manifest are relative to this directory.

## Documentation POC

Upload this directory or this ZIP alone to the documentation engine. Include source members and interface examples in discovery; distinguish source objects, include members, fixture data and operations files instead of counting every file as a program. Do not feed the separately distributed evaluator answer key into the documentation engine. Source code, DDS, copybooks and data provide the evidence for program descriptions, calls, CRUD, data structure/interface analysis and business rules.

## Important constraints

This is a source-level benchmark with a separately executed portable behavior oracle. Native build, 5250, spool output, Db2 journaling, RPG-to-COBOL ABI and CCSID conversion require verification on a licensed/authorized IBM i sandbox. The workload models one collision feature per claim; comprehensive coverage is present in masters but not processed. Single writer only: never run batch, online entry, export or another writer concurrently. Request IDs are immutable; no production scheduler, authentication integration, FX, multi-coverage adjudication, or HA is implemented. Inbound actors are trusted synthetic feed identities; do not expose this interface to untrusted clients. This application is not a production insurance system.
