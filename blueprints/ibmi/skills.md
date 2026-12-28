## IBM i Reading Skills

Apply these skills when reading any IBM i source member. They govern how you interpret language constructs, dependencies, and runtime boundaries.

### Core distinctions
- Preserve the difference between repository source area, QSYS source file, member and runtime library.
- Distinguish RPG prototypes from invocations and Db2 CRUD from DDS logical access paths. DDS PFILE is not a foreign key.
- Follow CL command order and RPG error paths. Identify COBOL linkage and copybook contracts, CCSID and record width.
- Treat 5250 record formats, key definitions, reads and EXFMT calls as source evidence. Mark runtime routing and library lists for verification.
- Inspect conditional predicates, state changes, transaction boundaries and outcomes. Never present a static candidate as confirmed runtime behavior.

### Language-specific rules
- Read IBM i code in its declared member type and source format. Compare fixed RPG operation, factor and indicator fields with free-form equivalents. COBOL COPY, RPG /COPY and /INCLUDE, binding directories, binder exports, DCL-PR, EXTPGM and EXTPROC establish distinct dependencies. An external prototype or module directive is not an executable call.
- Track library qualifiers, record formats, logical-file access paths, native record I/O, data-area and queue operations, and independently evidenced call sites. For CL job queues and message handling, distinguish a returned application status from escape-message propagation and runtime scheduler behavior.
- For RPG, COBOL and CL signatures preserve parameter order, storage attributes and declared passing mode. Direction inferred from usage is separate from declared mode. Packed decimal, display fields and CCSID conversion require source-backed length, scale and encoding evidence.
- Interpret DDS output-only usage, indicators, display file actions and printer output separately from verified interactive behavior. Track commit/rollback, journaling requirements, caller ownership, and transaction scope without assuming deployed runtime behavior.

### Database and SQL
- When tracing DB2 for i expressions, preserve the actual host variables, predicate, join conditions, arithmetic, assignment target and precision from the export. Distinguish a declared access path from a database constraint and a declared COMMIT option from actual transaction ownership.

### Cross-program tracing
- Trace an IBM i processing operation from its entry action through program checks, ordered alternatives, record or field effects, messages and final returns. Qualify any relationship inferred across programs. A shared file, an unused prototype or the order of member names cannot establish runtime sequence.
