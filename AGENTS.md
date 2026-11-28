# Repository Instructions

Keep README.md linked to the local documentation map in DOCUMENTATION.md and to https://github.com/sapogov1978/aelev/blob/main/docs/encyclopedia/drp.md. Retain this repository's normative and operational documentation with every release. Use the documentation from the exact release commit; AELEV's encyclopedia pins source snapshots that may predate this checkout and is neither a substitute for local release documentation nor a build/runtime input.

This file applies to the entire Discovery Research Platform repository. Read `CONVENTIONS.md`, `docs/00-vision.md`, `docs/01-axioms.md`, `docs/03-system-overview.md`, every applicable accepted ADR, the relevant architecture/API document, and the affected service `README.md` and `SPEC.md` before editing.

The product is domain-neutral. Do not introduce semantics, examples, contracts, identifiers, or dependencies from an unrelated application domain.

Kafka is the only inter-service domain transport. Each service owns its storage, lifecycle, credentials, UI, telemetry, and authorization. Services never access another service's canonical storage. HTTP is limited to operator, readiness, infrastructure, or explicitly documented gateway interfaces.

Discovery Engine is a deployment group, not a bounded context or shared data owner. Its four stages remain independent owners. Research Management is also a physical group without a shared backend or database.

Inspect before editing, preserve compatibility, use `apply_patch` for manual changes, update `CHANGELOG.md` for every repository change, and run the narrowest checks that prove the result. Never commit secrets, `.env` files, runtime data, model weights, or local credentials.

<!-- RMS-MEMORY-START -->
# RMS Memory MCP Guide

You are currently connected to the **RMS Memory MCP Server**. This is your persistent memory for the repository.

**Core Directives:**
0. **Project Routing (MANDATORY):** This repository's registered key is `DRP`. Always pass `project: "DRP"` on every RMS Memory tool call (`rms_search`, `rms_read`, `rms_write`, checkpoints, overview). Do not rely on session binding alone — one IDE MCP process may serve many repos. Use `rms_projects` to list keys. Never guess another project's vault.
1. **Search First:** Use the `rms-memory_rms_search` tool to find past decisions, architecture records, or rules before making substantial changes to the code.
2. **Read Context:** Use the `rms-memory_rms_read` tool to pull in full context for any documents found during your search.
3. **Repository moves:** Never run `git init`, delete `.git`, or recreate the repository to fix a folder-name mismatch. If the repository moved or was renamed, tell the user to run `rms-memory projects migrate` (GUI: Settings → Migrate project).
4. **Persist Knowledge (MANDATORY TASK-END ROUTINE):** Before completing ANY request, you MUST ask yourself: "Did I discover a new project convention, fix a tricky bug, or learn a user preference?" If YES, you MUST proactively save this knowledge. DO NOT ask for permission.
   - **CRITICAL:** You MUST use the `rms-memory_rms_write` tool. DO NOT use your standard file writing tools (like `write_to_file`, `bash`, etc.) because the memory vault is stored externally.
   - **PATH:** Provide only the relative folder and filename (e.g., `architecture/decision.md`, `rules/api.md`, `decisions/001.md`, `artifacts/walkthrough.md`, `docs/setup.md`). The MCP server will automatically route it to the correct external vault. Do NOT prepend `.agents` or the project root.
5. **Graph:** Use `rms_graph` (neighbors/path/ensure) or search `include_graph_neighbors` to traverse durable Markdown/code links. Do not confuse this with the GUI-only visual GraphView.
<!-- RMS-MEMORY-END -->

## Graphify

This repository owns its knowledge graph in `graphify-out/` and its local skill package in `.codex/skills/graphify/`.

When `graphify-out/graph.json` exists, run `graphify query "<question>"` before the first grep, search, or source-file read for a codebase question. Use `graphify path "<A>" "<B>"` for relationships and `graphify explain "<concept>"` for focused concepts. Read raw files only for lines identified by the graph or an earlier read.

After modifying code or repository documentation, run `graphify update .` to keep the structural graph current. A full rebuild may rewrite `graphify-out/graph.json`; this is expected generated output, not accidental churn.
