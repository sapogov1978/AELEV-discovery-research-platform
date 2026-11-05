# Validation record

Validation is recorded after neutralization and includes repository-boundary scanning, forbidden-domain vocabulary scanning, JSON parsing, Python syntax compilation, Compose rendering where environment-free rendering is possible, service-local contract artifact verification, Markdown link checks, whitespace/conflict-marker checks, and selected service tests.

The repository-local commands are `python tools/audit_boundary.py .`, `python tools/check_markdown_links.py .`, `python tools/check_json.py .`, `python tools/check_architecture_traceability.py .`, `python tools/check_mermaid_diagrams.py`, and `python -m compileall -q services tools`. The same dependency-free checks run in `.github/workflows/audit.yml`.

The Git hook scripts are syntax-checked with `sh -n .githooks/pre-commit tools/install_git_hooks.sh`. A local clone activates them with `tools/install_git_hooks.sh`; the installer sets only that clone's `core.hooksPath` to `.githooks`.

## Continuous audit controls after the architect review

The workflow now validates an exhaustive inventory of 28 Poetry projects and seven UI packages. Every declared Python test suite and UI test/build runs in a matrix; lock-only hardware/client projects still require `poetry check --lock` and their platform-specific binary audit remains part of target hardware admission. Dependencies of executable Python suites are exported from the exact lock and checked by `pip-audit`; UI dependencies run `npm audit`.

Repository gates additionally run Bandit 1.8.6 against canonical non-test Python with an explicit no-regression baseline, local Semgrep rules, a tracked/untracked non-ignored secret scan, container final-user classification, an offline supply-chain check for pinned GitHub Action revisions and the exact active Platform UI client, quickstart unit tests, `./drp init`, and `./drp plan`.

These controls do not record a passing remote run until GitHub executes the workflow. Image vulnerability scan, SBOM/signature evidence, clean-machine full cascade, restore drills, load/chaos results and measured RPO/RTO remain external gates listed in [REMEDIATION.md](REMEDIATION.md).

## Local remediation validation on 2026-11-05

Первый удалённый запуск [41943279367](https://github.com/sapogov1978/discovery-research-platform/actions/runs/41943279367) прошёл архитектурные/security gates, quickstart и все семь UI tests/build/dependency audits, но выявил дефекты Python test entrypoints, устаревшие restart assertions и checksum Translator. Эти дефекты исправлены последующим изменением; результат повторного workflow фиксируется после его завершения. Локально подтверждены Platform UI 238 passed, Kafka 70 passed, MinIO 15 passed, PostgreSQL 174 passed, Public Egress Gateway 101 passed и Translator 322 passed / 17 skipped. Все 27 закреплённых contract artifacts теперь проверяет отдельный checksum gate.

Второй удалённый запуск [41944384307](https://github.com/sapogov1978/discovery-research-platform/actions/runs/41944384307) подтвердил все jobs, кроме PostgreSQL: полная Advance suite, семь UI, SAST, quickstart и recovery coverage прошли. Четыре отказа PostgreSQL локализованы в несовместимом с OpenSSL 3.0 продлении leaf и исправлены CSR-путём; результат следующего запуска фиксируется отдельно. Пропущенные opt-in проверки внешних БД, моделей и оборудования остаются пропущенными.

Trivy 0.76.1 с БД от 2026-11-04 проверил прежний Platform UI `sha256:c390869b62d45c401bf9c3cacd4b54991f36f42b46d6a35c8d343412c142c099`: 64 High и 3 Critical. Пересобранный в рабочем дереве образ `sha256:e0bd2590ac1b9fcda3e801d2e486b77a868aa197d50bbc0959291c5f6dc02f7c` после security patches в Alpine 3.22 содержит 70 учтённых пакетов и не имеет найденных уязвимостей. Проверены CycloneDX SBOM, совпадение image ID, UID/GID 101 и `nginx -t` без сети, capabilities и записи в root filesystem. Это локальное ARM64-доказательство сборки, не подпись registry release; CI повторяет scan на точном commit для всех семи UI.

- Boundary scan passed for 2,622 text files; Markdown links passed for 3,767 local targets; JSON parsing passed for 2,296 files.
- Architecture traceability passed for 160 ADRs, 69 concrete service ADR targets, 14 normative contracts and 12 behavior chains; Mermaid completeness remained 21 owner diagrams, four compositions and nine upper-level views.
- CI inventory passed for all 28 Poetry projects and seven UI packages; container classification passed for 48 Dockerfiles with 38 explicit non-root final users and ten reviewed exact exceptions.
- Secret scan passed with two explicit synthetic malformed-key fixtures; supply-chain reference check passed for 12 full-SHA workflow uses and exact active Platform UI client 1.1.1.
- Bandit 1.8.6 scanned 518 canonical non-test Python files with no High finding and unchanged bounded Medium counts; Semgrep 1.136.0 ran four local rules over 596 Python targets including new untracked tools and returned zero findings.
- Full SPIRE and Advance Screening Python suites exited successfully outside the restricted sandbox; the sandbox-only first SPIRE attempt failed solely because loopback bind was denied. Four quickstart unit tests, seven `npm audit` checks and `./drp plan` passed.
- Poetry export and `pip-audit` were smoke-tested against the Platform UI client lock with no known vulnerability. The CUDA lock cannot be resolved on macOS because its exact wheel is Linux x86-64; the workflow therefore checks its lock integrity and leaves binary vulnerability admission to the matching target platform.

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
