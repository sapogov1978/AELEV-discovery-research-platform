# Complete runtime model compatibility — 20 November 2026

**105/105 Compose models render and select the intended immutable image.** This is a planning/model result, not complete runtime configuration, startup, release admission or a closed goal outcome. [Pre-edit scope and estimates](full-runtime-configuration-plan-20261120.md), [exact recipe/image/model hashes](full-runtime-models-20261120.json).

The audit selected one authorized deployment variant for every catalog runtime role: 57 Infrastructure and 48 DRP. Standalone Translator HTTPS provider/worker, PostgreSQL SSH fencing and each opt-in network/identity profile are selected per role. Combining mutually alternative recipes is avoided. Existing native build results supply the selected image IDs for model comparison; receipts have not yet been refreshed for these final source trees.

The first audit rendered 100/105 models. Eight MinIO models retained a literal tag and could not match owner-build output. Three Scope operator models failed because an empty resource-overlay mapping declared an otherwise absent SQL preparer. Two compute failures came from integer planning substitutions and were corrected only in the private fixture. Original observations are retained by hash.

MinIO now offers an image-only opt-in overlay for eight servers and two administrative tasks. An actual default/overlay comparison found exactly ten image-field changes, no other model changes. The default recipe remains byte-identical and missing explicit image input fails closed. Existing seven MinIO configuration tests pass. The overlay changes no Dockerfile, version, dependency, topology, mount, UID, endpoint, healthcheck or running deployment.

Scope resource overlay removes only the empty SQL-preparer declaration. Its database recipe explicitly authorizes the same resource companion; the preparer's complete allowed recipe list and every role ID/kind/local-state/opaque flag remain unchanged. UI/status/sender models no longer require that unrelated SQL operation merely to normalize. The preparer's full model still renders; 25 existing database transport tests pass.

After both source fixes and the two fixture substitutions, all 105 selected models render and their image fields match. No credentials were created or delivered, and no runtime was started during this audit. Root source/image signature preflight and actual native image availability are separate requirements; these model hashes do not satisfy them.

The remaining configuration assembly must supply real owner inputs, node-local client networks and routed endpoints, current workload identities, configurable lifecycle/native SPIRE settings and complete readiness dependencies. Translator's bundled database placement/TLS selection requires history review before choosing its full-runtime recipe. Legacy defaults, working data/queues and recovery budgets are unchanged. [Six outcomes](production-ready-goal-20261119.md) remain open.
