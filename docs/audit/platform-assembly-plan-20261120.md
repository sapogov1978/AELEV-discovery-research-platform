# Platform assembly: pre-edit scope — 20 November 2026

The owner approved parallel execution and a root reviewer/manager at **20:38:17 UTC**, with the next daily review on 21 November 20:38:17 UTC. This lane owns only `tools/platform_assembly.py`, its tests, this plan and its API document. The manager owns catalogs, locks, root CHANGELOG, graph, git delivery, final owner packs, source freezing and every Docker/node effect. No worker should edit those shared outputs.

## History and selected approach

History through `7cd04be` proves 105 model selections, owner-local networks, native operator identity delivery, SQL/Kafka/SPIRE primitives and build/startup handoff. It does not prove full runtime configuration. The old source-v3 inventory has 105 placeholder configuration hashes, 104 instances without endpoints and 104 connections to one SPIRE endpoint. The latest private model audit contains 834 planning substitutions across 90 roles and explicitly marks runtime/credentials/preflight false. Reusing that matrix as a configured deployment is forbidden.

`qualify_research_kafka_workflow.Builder` supplies a useful template/preparations pattern, but its one-node `Context(lock.sources=[])`, role-keyed paths and component compile are not a full assembler. `local_quickstart` intentionally omits compute/workers. The selected solution renders the **existing workflow v1**, final inventory, per-instance owner environment and input references, then calls the existing `load_context`, build `bind_results(startup_context=...)` and `compile_plan`. It adds no issuer, bootstrap protocol, runtime backend or transport.

Forecast before implementation: **60–90 minutes** for the contract/dependency review and **3–5 hours** for a reviewable full assembler with meaningful host coverage. A complete executable owner pack cannot be promised before its required real inputs arrive from the other lanes. Native/full-chain verification stays with the manager; unit mocks never count as that proof.

## Contract and conflict review

[API v1](../api/platform-assembly.md) defines explicit input-root-scoped owner files, all runtime instances/replicas, operation tasks, node bootstrap refs and complete readiness barriers. Missing input is a bounded failure; no planning/default values are generated. Root final placement preflight retains credential/state uniqueness, endpoint/node bindings, full runtime coverage and release/image checks. Task and environment image aliases resolve from verified build receipts or exact already immutable preflight inventory images on the same node/source/owner. Tools use authoritative tool metadata and the exact operation role. Opaque providers retain their image/command/environment contract. Native SPIRE `build_tool` refs and owner plans remain as implemented.

The build/final-env cycle is resolved by the already accepted two-inventory handoff: load the immutable original context; reconcile authoritative builds; render final files/refs/hashes; load final context through the same root preflight; reconcile using final startup_context; compile the entire existing DAG. Recheck source and private inputs before publishing completion. The initial build inventory may be the documented pre-configuration scope; none of its placeholder runtime bindings are copied to final instance configuration.

Each runtime instance has its own project/workspace; operations have separate workspace inputs even when deliberately initializing the matching instance's named volume. Every runtime belongs to exactly one declared await barrier. Bootstrap is per assigned node and precedes its runtime starts except the SPIRE Server. The bootstrap input adds explicit readiness predecessors so an alive command is not mistaken for a ready Server. All owner domain transport remains Kafka; peer URLs, browser origins, TLS/SNI and backchannel URLs are operator inputs and are never guessed or rewritten.

All env/private-file inputs are regular single-link operator-owned files under the explicit new private input root; files retain existing 1 MiB and 127-private-files-per-role bounds. Controller metadata and generated output are private and separate from sources/node state. A new output directory is created exclusively; no preexisting output is overwritten or recursively removed. On failure cleanup touches only files/directories whose created identity still matches. A final completion receipt appears only after full final preflight/handoff/compile checks. Metadata staging and target receipt observations are explicitly distinguished from runtime effects. This lane runs only host tests with external preflight/node observations mocked; it starts no SDK/Docker workload.

Whole-scope review found no need to change SDK schemas, owner lifecycle, credentials, queues, topology or stack. The manager accepted the input contract and non-build alias provenance clarification before code. Three unresolved architectural approaches would trigger manager interview; current changes stay within this approved metadata boundary.

## Grounds and gates

Official: [Compose startup versus readiness](https://docs.docker.com/compose/how-tos/startup-order/), [project isolation](https://docs.docker.com/compose/how-tos/project-name/), [SPIFFE Workload API](https://spiffe.io/docs/latest/spiffe-specs/spiffe_workload_api/), [Python TopologicalSorter](https://docs.python.org/3.13/library/graphlib.html), [exclusive filesystem creation](https://docs.python.org/3.13/library/os.html#os.open), [fsync](https://docs.python.org/3.13/library/os.html#os.fsync), [SLSA source/output provenance](https://slsa.dev/spec/v1.2/provenance).

Internal: [ADR-0015](../adr/20261113-0015-independent-component-placement.md), [ADR-0017](../adr/20260803-0017-zero-trust-and-operational-security.md), [workflow v1](../api/platform-workflow.md), [build handoff](../api/platform-build.md), [bootstrap](../api/platform-bootstrap.md), [readiness](../api/platform-readiness.md), [configuration plan](full-runtime-configuration-plan-20261120.md), [six outcomes](production-ready-goal-20261119.md). Mechanisms come from official docs; owner boundaries, exact receipts and no-RESUME are project policy.

Host gates cover a complete 105-instance fixture plus independent replicas, real template/env/hash generation, actual existing compile/DAG validation, missing/extra instances, role/node/recipe/alias binding, authoritative receipt mismatch, mode/admission refusal, private-file bounds/symlink/hardlink/FIFO/drift, unsafe/reused workspace/state/identity, incomplete/cyclic barriers, unchanged input contexts, source drift, output collision and ownership-safe failure cleanup. No native or full readiness claim follows from these tests.

## Reviewable handoff — 21:22 UTC

The four scoped files are implemented against DRP source `92ea718`; shared files, catalogs, locks, graph and git delivery remain with the manager. The pure pre-observation phase additionally delegates projected final credential/state/endpoint/connection bindings and exact node-bootstrap hashes to the pinned infrastructure `tools/placement.py plan`. Its private temporary controller snapshot is removed before receipt observation. This preserves the existing placement rules and rejects cross-instance conflicts before target access. The final ordinary `load_context` and full workflow compile remain mandatory. Bootstrap dependencies must transitively include the barrier awaiting the matching SPIRE Server; an arbitrary nonempty dependency list does not pass. Generated output inode/owner/mode/single-link/content drift prevents completion publication.

Host validation completed on Python **3.13.16**; this is a test interpreter, not a change to the fixed Python 3.13.7 runtime stack:

| Check | Result and boundary |
| --- | --- |
| `python -m unittest discover -s tools -p 'test_platform_*.py' -q` | **207 PASS** in 2.242 seconds: 65 assembler tests and 142 existing platform regressions |
| `mypy --strict tools/platform_assembly.py` | PASS |
| Ruff on the two scoped Python files | PASS |
| Black on the two scoped Python files | PASS |
| Scoped internal documentation links | PASS |
| Root `git diff --check` | PASS; these new files remain untracked for manager review |

The 105-instance fixture renders real per-instance templates/environment files/hashes, a complete existing workflow DAG, independent two-node replica placement, root CLI argument handling and private completion receipts. External source/signature `load_context`, pure placement process and node receipt transport are explicit unit doubles; the existing build plan/reconciliation and workflow compiler are exercised. Separate boundary tests assert pinned placement delegation, private snapshot removal, failure-code sanitization, timeout and validator drift. These tests do **not** establish that the current production owner input pack exists or that the full native system starts.

The manager still must supply the complete private owner pack (all required environment values and pinned files, final credentials/state/endpoints, complete owner operation dependencies/readiness gates, node bootstrap definitions and execution bindings), exact current source metadata, authoritative native build/tool results and state. The endpoint plan is desired routing only; no values are inferred from missing roles or reused canonical credentials. After the producer handoff, the manager runs the real assembler CLI under the fixed supported runtime, then the saved root workflow plan and authorized native qualification. Missing owner inputs, current provider admission/security and full pipeline/E2E readiness remain open at their own gates. This lane issues no RESUME, inference, deployment switching, Docker operation or runtime readiness claim.
