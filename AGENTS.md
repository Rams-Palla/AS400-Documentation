# AS400 documentation architecture

- Preserve A1 (Program Analyst), A2 (Data & Integration), and A3 (Documentation) on Azure OpenAI `gpt-5-mini`.
- Keep ingestion, discovery, citation checks, document assembly, and publishing deterministic. Preserve the existing CLI, versioned review gates, and the separation between direct Azure execution and offline deterministic validation.
- Changing the model assignments, agent responsibilities, or deterministic processing boundaries requires the user's explicit approval. Keep fixed deployment routing and its regression test in place. Direct inference uses the configured model endpoint and inference credential.
- When the active local review draft or its viewer settings change, update the README with the verified URL, revision, source, runtime, checkpoint directory, and matching launch command.

## Codex IDE Subagent Model Routing (Developer Workflow Only)

- These rules apply only to Codex subagent delegation during development and do not alter the application's runtime Azure OpenAI `gpt-5-mini` routing for A1, A2, or A3.
- Use `code_explorer` (`6.2 Sol`) for read-only file discovery and tracing across `app/`, `blueprints/`, and `tests/`.
- Use `fast_worker` (`6.2 Sol`) for writing or updating tests in `tests/`, scripts in `scripts/`, and isolated JSON/Markdown files.
- Use `deep_architect` (`6.3 Astra High`) only for multi-file refactoring in `app/` (`assembly.py`, `agents.py`, `workflow.py`, `semantic_recovery.py`) or debugging failing semantic/completeness gates.