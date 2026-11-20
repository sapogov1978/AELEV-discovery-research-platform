# Native operator TLS identity delivery — 20 November 2026

**PASS for the 13-operation delivery prerequisite.** The complete platform startup, security/release admission and the six goal outcomes remain open. [Pre-edit plan and official/internal grounds](operator-identity-delivery-plan-20261120.md); [machine-readable bindings](operator-identity-delivery-20261120.json).

## Exact scope and evidence

Tested DRP commit `4644f87a64d319f20f7e6ffdb1045744a137eb21` with Infrastructure `234418fa96062122a8e28209125a7240a5932906`. Existing bundle builders, archive hash/mode verification and node materialization sealed both candidate trees; no published release or tracked lock changed. Both source trees remained exact after execution.

The existing prepared workflow delivered 13 private owner workspaces and executed 13 actual tasks: API/UI pairs for Policy, Scope, Zone, Base, Advance and Deep, plus Zone operator-ingress. The same-node explicit volumes replace only the role TLS mount. They do not make replicas or roles share storage across nodes. Runtime count remains 105 across both products; DRP catalog is 48 runtime + 53 operations.

For every pair the real owner API image, running at the intended role UID with all capabilities dropped, loaded its `0600` certificate/key through Python/OpenSSL. API UID is 10001, UI UID 101; Zone ingress retains its pre-existing root master UID 0. Foreign UID 10002 could read neither the private output volume nor operator-owned bootstrap source. This is role-UID/DAC evidence; actual UI/ingress Nginx listeners were not started in this fixture.

All 13 direct helper repeats returned `PRESERVED` using only CHOWN and DAC_READ_SEARCH. A second workflow execution preserved the exact original task receipts. Source hashes, baseline container/image/network IDs and volumes were unchanged after task cleanup. Existing host tests cover renewed-leaf preservation and unsafe/partial/foreign input refusal; native renewal itself was not exercised.

Host evidence: **108 passed / 0 failures / 0 errors / 0 skips**, XML digest in the linked JSON. Actual Compose normalized all 13 task/runtime mount replacements; the earlier 142 platform regressions, strict module typing/style and pinned whole-scope SAST green phase are recorded in the changelog. These are distinct from native task execution; no native Pytest claim is made here.

## Preserved failure and corrected fixture

The first attempt completed all 13 tasks and the first pair's private-volume positive/foreign-UID denial. It failed the bootstrap bind negative assertion before reaching the remaining probes. Read-only diagnosis observed the same `0600` Desktop-shared host file appearing as UID 0, 10001 or 10002 according to the container user, with zero effective capabilities. This is an observed fixture limitation, not a product PASS.

The repeat retained those assertions and used the same source/SDK/operator payload inside the owned Engine, with private controller/workspace files on its Linux filesystem. Public frozen source remained readonly. Docker's [daemon-host bind semantics](https://docs.docker.com/engine/storage/bind-mounts/) and [volume storage](https://docs.docker.com/engine/storage/volumes/) ground the placement choice; the exact UID observation comes from our retained diagnostics. No runtime permission policy or generic SDK was weakened.

Operator image transfer through save/load produced a different local store ID. Architecture, OS, RootFS and complete Config were compared equal before selecting the imported ID; both IDs/config digest are retained in JSON. Product image pins were unchanged.

## Preservation and next gate

Private evidence contains **4,743 files / 159,863,296 archive bytes**, SHA-256 `e4603228482acc0e6bd1d6fa8b0e4b0430810d8e67451d1021d44dee9e744576`. Every archived file was byte-verified before removal of the controller volume. Thirteen task volumes were removed by exact owned project/volume provenance. Own Engine/watch stopped; **161 other containers unchanged**, no registry credential copy, minimum free space **37.95 GiB** against the unchanged 15 GiB floor.

No canonical RESUME, OpenAI inference, production switch, release publication or physical multi-computer proof occurred. The next gate is [complete runtime configuration and readiness dependencies](integrated-owner-startup-plan-20261119.md), using this delivery prerequisite and the existing SQL/Kafka/SPIRE/build proofs. Those proofs are reused within their exact source/receipt boundaries.
