# Policy Management API

Kafka families: `PolicyPublishedV3/V4`, `PolicyLocalizationRequestedV3/V4`, `PolicyLocalizationProvidedV3/V4`, plus versioned translation request/result events. Policy Management is the only publisher of policy snapshots and localization results.

Operator HTTP supports health/readiness/status, immutable policy revision CRUD, activation, localization listing/request/retry, and bounded metrics. HTTP is not an inter-service domain interface.

The current definition contains `title`, `description`, `source_language=en`, non-empty `positive_terms`, non-empty `negative_terms`, and non-empty ordered `target_actions`. Algorithms, embeddings, thresholds, consumer configuration, and provider identity are forbidden.
