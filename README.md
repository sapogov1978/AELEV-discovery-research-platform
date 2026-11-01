# Discovery Research Platform

Discovery Research Platform (DRP) is a domain-neutral product for defining web research scope, acquiring authoritative domain inputs, screening public web material in independent stages, and publishing versioned research packages for downstream consumers.

The repository contains the complete infrastructure composition, Research Management, and Discovery Engine. It deliberately excludes every unrelated application-domain subsystem from the source platform.

## Product areas

- `services/infrastructure` provides Kafka, PostgreSQL, MinIO, Keycloak, SPIRE, observability, controlled public egress, translation, and the operator shell.
- `services/research-management` owns research policy and exact operator-selected targets.
- `services/discovery-engine` contains the independent `zone-ingestion`, `base-screening`, `advance-screening`, and `deep-screening` stages.
- `docs` contains the standalone vision, axioms, architecture, APIs, ADRs, and audit evidence.

## Entry points

Each composition is rendered independently after the operator has created every owner-local `.env` from its documented `.env.example` and supplied the required secret mounts:

```sh
docker compose -f services/infrastructure/compose.yml config --quiet
docker compose -f services/research-management/compose.yml config --quiet
docker compose -f services/discovery-engine/compose.yml config --quiet
```

These commands validate configuration and do not start containers. A fresh audit checkout intentionally contains no `.env`, secret, runtime state, database, queue, model weight, or credential. Runtime startup, credentials, data restoration, and recovery remain owner-specific procedures documented inside each service tree.

## Audit status

This repository is an isolated audit snapshot derived from the current working state of AELEV without modifying or deleting any AELEV file. The normative architecture contains the [complete ADR registry](docs/adr/INDEX.md), [API contracts](docs/api/index.md), and [executable traceability](docs/audit/TRACEABILITY.md). See [scope](docs/audit/SCOPE.md), [provenance](docs/audit/PROVENANCE.md), and [validation](docs/audit/VALIDATION.md).
