# Provenance

- Source repository: `/Users/ksap/AELEV`
- Source branch: `main`
- Source commit: `84cef338a6f8bc416a5156d225e7a2daadb83f1c`
- Snapshot date: `2026-11-01` (`Europe/Belgrade`)
- Included roots: `services/infrastructure`, `services/research-management`, `services/discovery-engine`
- Working-tree policy: in-scope modified and untracked files were overlaid on the committed snapshot; no out-of-scope file was copied.

The initial standalone commit records the extracted snapshot and product-local documentation. It does not claim that previously uncommitted source changes were authored during extraction.

## Architecture lineage correction

Initial standalone commit `6ea31362c7208a3dd9e7cde2547faee2a30739ea` is preserved as the rejected summarized audit snapshot. The corrective commit does not rewrite it and restores applicable ADR identity, status, supersedence and normative contract detail on top of that history.

`docs/audit/adr-lineage.json` records the source path and SHA-256 of each adapted source ADR together with the SHA-256 of its standalone representation. Product-local ADR-0001–ADR-0008 remain separate decisions and do not replace the restored source identities.

The restored set contains 158 ADR files: eight product-local decisions, 69 source decisions referenced directly by service documentation, and 81 decisions needed for their dependency or supersedence lineage. Thirty-four historical decisions remain under `docs/adr/obsolete` rather than being presented as active sources of truth.
