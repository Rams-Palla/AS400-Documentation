# Isolated package work directory runtime change

This change is separate from GAP-04 SQL provenance and prerequisite recognition.

The package renderer uses `.runtime/package-work/render-<uuid>` instead of the operating system's private temporary-directory ACL. On Windows, the private temporary directory ACL prevented the Doxygen/Graphviz child processes from writing generated assets. A unique workspace-local directory inherits the workspace permissions required by those renderers.

`app.assembly._package_workdir()` creates the directory for one packaging operation and removes it in a `finally` block, including when rendering raises an exception. The parent `.runtime/package-work` directory remains available for later invocations. `tests/test_assembly_workdir.py::test_package_workdir_is_project_local_and_removed_on_success_and_error` verifies location and cleanup for both successful and exceptional exits.
