# Repository Instructions

This file applies to the entire Discovery Research Platform repository. Read `CONVENTIONS.md`, `docs/00-vision.md`, `docs/01-axioms.md`, `docs/03-system-overview.md`, every applicable accepted ADR, the relevant architecture/API document, and the affected service `README.md` and `SPEC.md` before editing.

The product is domain-neutral. Do not introduce semantics, examples, contracts, identifiers, or dependencies from an unrelated application domain.

Kafka is the only inter-service domain transport. Each service owns its storage, lifecycle, credentials, UI, telemetry, and authorization. Services never access another service's canonical storage. HTTP is limited to operator, readiness, infrastructure, or explicitly documented gateway interfaces.

Discovery Engine is a deployment group, not a bounded context or shared data owner. Its four stages remain independent owners. Research Management is also a physical group without a shared backend or database.

Inspect before editing, preserve compatibility, use `apply_patch` for manual changes, update `CHANGELOG.md` for every repository change, and run the narrowest checks that prove the result. Never commit secrets, `.env` files, runtime data, model weights, or local credentials.
