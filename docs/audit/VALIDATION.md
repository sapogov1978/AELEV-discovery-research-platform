# Validation record

Validation is recorded after neutralization and includes repository-boundary scanning, forbidden-domain vocabulary scanning, JSON parsing, Python syntax compilation, Compose rendering where environment-free rendering is possible, service-local contract artifact verification, Markdown link checks, whitespace/conflict-marker checks, and selected service tests.

The repository-local commands are `python tools/audit_boundary.py .`, `python tools/check_markdown_links.py .`, `python tools/check_json.py .`, `python tools/check_architecture_traceability.py .`, `python tools/check_mermaid_diagrams.py`, and `python -m compileall -q services tools`. The same dependency-free checks run in `.github/workflows/audit.yml`.

The Git hook scripts are syntax-checked with `sh -n .githooks/pre-commit tools/install_git_hooks.sh`. A local clone activates them with `tools/install_git_hooks.sh`; the installer sets only that clone's `core.hooksPath` to `.githooks`.

## Result for the initial snapshot

- Boundary scan: passed for 2,105 text files; no excluded application-domain term or path was found.
- Markdown links: passed for 2,498 repository-local targets.
- JSON parsing: passed for 106 files.
- Python syntax compilation: passed for `services` and `tools`.
- Contract pruning: repeated successfully and produced the same valid service-local manifests.
- Python tests: 83 passed and one external-provider case was skipped across Zone Ingestion delivery, Base Screening delivery, Advance Screening delivery, Deep Screening API/model/pipeline, and the remote-pilot module.
- UI tests: 340 passed across Platform UI and six owner applications.
- UI builds: TypeScript and Vite production builds passed for all seven UI packages.
- Secret scan: no `.env`, private-key material, provider token, or cloud access key is present; tracked `secrets` directories contain documentation only, and private-key-looking strings are explicit synthetic test fixtures or detection patterns.

## External gates

The complete Python suites were not installed into a new repository-local virtual environment during extraction; only dependency-compatible narrow suites were run against existing local tool environments. Compose rendering and container builds require owner-local `.env` files, secret mounts, and in some cases network-fetched digest-pinned build inputs. Database, Kafka, object storage, identity, browser, Kubernetes, model-weight, hardware, remote-provider, recovery, and end-to-end checks were not run. GitHub Actions was authored but cannot be reported as remote-passing until the repository exists on GitHub.

Checks requiring production credentials, external providers, running Docker infrastructure, model weights, hardware acceptance, registry access, or remote CI remain explicit external gates.

## Result for the architecture-lineage correction

- Boundary scan: passed for 2,259 text files after restoration and standalone adaptation.
- Markdown links: passed for 3,643 local targets; service documentation contains no ADR link to the generic index.
- JSON parsing: passed for 108 files, including ADR lineage and architecture traceability.
- Architecture traceability: passed for 158 ADRs, 69 concrete service ADR targets, 14 normative contracts and 12 executable behavior chains.
- Python syntax compilation: passed for `services` and `tools` with `PYTHONPYCACHEPREFIX` outside the repository.
- Code and runtime behavior were not changed by this correction; the initial 83 Python tests, 340 UI tests and seven UI builds remain the most recent runtime validation evidence.
- Remote workflow status for the corrective commit is recorded only after the normal `main` push; the initial snapshot workflow run passed before this correction.

## Result for the diagram-completeness correction

- Mermaid completeness: 21 owner diagrams, four clickable composition diagrams, and nine upper-level architecture views passed the repository-local validator.
- Every local Mermaid `click` target resolves inside the repository; active diagrams contain no out-of-scope downstream owner.
- Markdown links, architecture traceability, product-boundary scanning, and the current-terminology tests pass with the expanded diagram set.
- Diagram rendering with Mermaid CLI remains an external tooling gate when `mmdc` is not installed; structural headers and local navigation are validated without external dependencies.
