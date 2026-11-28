# Audit scope

The audit repository contains the complete tracked source snapshot for `services/infrastructure`, `services/research-management`, and `services/discovery-engine`, including the in-scope uncommitted working-tree additions present at extraction time.

The source repository remains unchanged. No source file, branch, remote, container, volume, queue, database, or runtime process was removed, reset, started, stopped, or reconfigured by the extraction.

The source repository's global shared domain catalog is excluded because the copied services are already self-contained and the catalog contains unrelated bounded contexts. Service-local digest-pinned contract artifacts remain the executable contract inputs of this snapshot.

Source-compatible technical identifiers such as environment-variable prefixes, HTTP header names, package namespaces, archive metadata keys, and vendored artifact names are retained where changing them would alter executable contracts. They are compatibility identifiers, not the standalone product name or application-domain semantics. New public documentation and visible product branding use Discovery Research Platform (DRP).

## Normative documentation scope

The standalone architecture includes every ADR directly referenced by in-scope service documentation and the dependency/supersedence records required to interpret its current status. Source decisions are adapted only where a paragraph referred exclusively to an excluded bounded context; each adapted file retains its original identity and records source/standalone hashes in the machine-readable lineage.

The API layer contains fourteen complete product contracts. Service-local AsyncAPI, JSON Schema, exported bundles and Python contract implementations remain the executable sources. The documentation links to them through the traceability matrix and does not recreate a global cross-domain contract catalog.

The boundary excludes source documents, schemas and services that are used only by unrelated bounded contexts. A historical ADR can remain in `obsolete` only when it is part of the supersedence chain of an included decision; historical placement does not make it normative.

The executable boundary is purpose-neutral. It contains no trading, investment, financial-market, market-data, portfolio, capital-allocation, brokerage, or order-execution service, contract, runtime role, data model, example profile, or operational workflow. The repository audit rejects those application-domain terms while allowing protocol-specific technical uses such as a Kafka broker or a message exchange.

Application-specific target addresses and manual quality decisions belong to the application owner's documentary collection. Local DRP reports retain technical lineage, counts, immutable identifiers, evidence digests and checks; a reference to the application report does not copy its policy semantics into this product or become a build/runtime dependency.
