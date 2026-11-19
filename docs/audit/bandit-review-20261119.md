# ASGI listener fingerprint review, 19 November 2026

Pre-edit estimate: **15–20 minutes** for both repositories, complete pinned scans and existing negative gates. This baseline correction does not complete image/security, integrated runtime or release admission.

## History and selected change

The retained 483-file scan in the [SPIRE qualification](spire-native-workflow-20261119.md) fails on two Medium B104 findings. Both API files are unchanged by that adapter. Baseline history `fa59d75` and `6910fda` already admits exactly one wildcard listener in each owner. Before Scope `eb093f4` and Deep `229280c`, parent sources bind `ThreadingHTTPServer` to `0.0.0.0`. The approved [ASGI plan](scope-deep-asgi-plan-20261119.md) preserves listener intent but changes surrounding code context. No previous review refreshed these fingerprints.

Replace, rather than retain or broaden, two obsolete identities, count **1** each:

| Owner | Old context SHA-256 | New context SHA-256 |
| --- | --- | --- |
| Scope | `23de8b5dbf925111da0707207752f02da6fd8f971113f04c962b3b0b5dcbfea1` | `82fc72c84f038b2604e050a9df35ca0ff94ce9cfaacbd4718832984fdc878cd3` |
| Deep | `da8ddd88f87f4e0261520a80b65adf73c239d28b6ed5b8800e1a733a64d5a171` | `48ebaabf4dfa30bcaf3854b4c83e92bc24e9929a6dc0ba4d3bb4acdaf5a201a6` |

Container wildcard listening is distinct from the explicit published host address and routable per-instance endpoint. APIs require HTTPS outside explicit local, separate regular `0600` private keys, configured issuer/audience/JWKS and the owner operator role; proxy headers are disabled. Existing [Scope](scope-operator-network-20261119.md) and [Deep](deep-operator-network-20261119.md) network proofs retain their exact bindings and negative checks; no fresh full E2E is claimed.

## Whole-scope conflict review

- Preserve [ADR-0015 placement](../adr/20261113-0015-independent-component-placement.md), [ADR-0017 security](../adr/20260803-0017-zero-trust-and-operational-security.md), [Scope SPEC](../../services/research-management/discovery-scope/SPEC.md) and [Deep SPEC](../../services/discovery-engine/deep-screening/SPEC.md). Loopback container binding would break separately placed clients and cannot replace TLS/authorization.
- No runtime, published endpoint, network, key, OIDC, dependency or recovery change. No new domain transport or shared storage.
- Keep scanner 1.8.6, full source scope, schema 2 exact fingerprints and two counts. No rule-wide allowance, `nosec`, hidden wildcard string or excluded file. Unknown/duplicate Medium, any High, analyzer error and empty scan still fail.
- Infrastructure independently reviews one exact Keycloak directory fingerprint against its existing GID/DAC contract. No executable dependency, release or lock changes between repositories.
- Preserve original failures and qualification limits. A fresh SAST result does not transfer native/image proof to another source generation or complete the final verifier.

## Official grounds

[Bandit B104](https://bandit.readthedocs.io/en/1.8.6/plugins/b104_hardcoded_bind_all_interfaces.html) detects the wildcard string and potential unintended exposure. [Uvicorn binding](https://uvicorn.dev/settings/#socket-binding) documents socket availability; [HTTPS](https://uvicorn.dev/settings/#https) documents server TLS. [Docker publishing](https://docs.docker.com/engine/network/port-publishing/) distinguishes container listening and published host interfaces. Wildcard listening is neither an advertised address nor an authorization mechanism.

## Verification

**SAST PASS**: canonical checker and retained full scan both analyzed **483 files / 101,260 lines**, zero High, 55 exact admitted Medium. The old baseline refuses the same report on the two replaced fingerprints. Each refreshed finding rejects duplicate, High, changed context/path, analyzer error and empty scan: **12** negative checks. Existing audit suite: **6 passed**. API bytes still match `d556b1d8e909616263e091e7d82e77098492a597`.

The [machine-readable result](bandit-review-20261119.json) binds raw report SHA-256 `9621c17917b2b5a0de74310fe771cc1f1c567b8c08e854fe0f420878bca6b506` and exact baseline hash. Private qualification evidence retains complete reports and prior failures. Neither API listener nor scanner rules/scope changed. Full runtime/UI/E2E, image admission, independent final verifier and releases remain open.
