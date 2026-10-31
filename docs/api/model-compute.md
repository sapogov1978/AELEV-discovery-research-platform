# Model compute boundary

Model compute is an owner-internal technical interface with exact request/response schema, release digest, bounded concurrency, timeout semantics and health/status. It is not an inter-service domain transport and is never called directly by another functional owner.

Provider credentials remain in the compute module, are loaded from protected files, and are not included in requests, logs, metrics, images or Git.
