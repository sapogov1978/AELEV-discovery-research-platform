# Changelog

## 2026-11-01

- Replaced the rejected summarized architecture snapshot with 158 individually identified ADRs: eight standalone product decisions, 69 decisions referenced directly by service documentation, and 81 supersedence/dependency records, including 34 historical files under `obsolete`.
- Restored every service ADR link to its exact target and added machine-readable ADR provenance, source/standalone SHA-256 values, statuses, supersedence relationships, and a generated complete index.
- Restored twelve source contract documents to their normative detail, authored product-specific complete Internal Events and Platform UI Modules contracts, and retained the Model Compute contract as the fourteenth normative API document.
- Added behavior-to-owner-to-ADR-to-contract-to-artifact-to-test traceability with a fail-closed architecture validator in local and GitHub audit workflows.
- Expanded the standalone ownership, storage, deployment, UI, cascade, model-evaluation, policy-management, and readiness architecture documentation without changing AELEV.
- Kept the initial commit as an auditable rejected snapshot instead of rewriting Git history.

- Created the standalone Discovery Research Platform audit snapshot from the infrastructure, Research Management, and Discovery Engine trees.
- Added a product-local vision, axioms, system overview, architecture, API documentation, ADR set, audit boundary, and validation tooling.
- Excluded the source repository's unrelated shared domain catalog and retained only service-owned executable artifacts.
- Removed unrelated application-domain branding, examples, schemas, and test fixtures from the standalone snapshot while leaving the source AELEV repository unchanged.
- Added dependency-free boundary, JSON, Markdown-link, and Python syntax checks with a standalone audit workflow.
- Rebranded visible UI, API, dashboard, container, and identity labels as DRP while retaining compatibility-critical technical identifiers.
- Validated 83 Python tests, 340 UI tests, seven UI production builds, contract manifests, JSON, links, and the standalone boundary.
