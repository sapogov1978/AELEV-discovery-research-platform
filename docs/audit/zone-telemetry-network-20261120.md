# Zone telemetry network profile, 20 November 2026

Result: `ZONE_TELEMETRY_NETWORK_HOST_PASS_NATIVE_PENDING`; [source hashes, commands and catalog comparison](zone-telemetry-network-20261120.json). The history-first four-owner scope forecast90–130 minutes including host checks, with common native qualification separate. Existing Zone operator-network already supplies routed HTTPS scraping; it is reused without another API or metrics transport.

The new opt-in recipe publishes the explicitly assigned sender4318 and replaces only `sender.local.json` from its private configuration root. Its offline renderer changes Delivery destinations to the supplied HTTPS origin, refuses unsafe/conflicting/partial output and preserves exact repeats. Existing Prometheus/rules/operator renderer, API/UI/ingress, image, UID, storage, recovery and default env remain unchanged.

51 tests, strict typing/style and actual Compose comparisons pass. Existing default and operator-network models across15 roles remain byte-identical. The normal catalog builder preserves all101 roles,48 runtime/53 operations; only `zone-ingestion-telemetry-sender` gains this recipe and required variables. The joint scope preserves all96 Infrastructure roles as well. Host tests do not prove Linux private-file DAC or real telemetry delivery.

Official mechanisms: [published ports](https://docs.docker.com/engine/network/port-publishing/), [Compose merge](https://docs.docker.com/reference/compose-file/merge/) and [Prometheus TLS configuration](https://prometheus.io/docs/prometheus/latest/configuration/configuration/#tls_config). Internal constraints: [ADR-0015](../adr/20261113-0015-independent-component-placement.md), [prepared workflow](../api/platform-workflow.md), [existing Zone operator proof](zone-operator-network-20261119.md), owner SPEC and deployment documentation.

Current common-run routing, sender/API/Delivery TLS, owner observations and replay remain open. No Docker workload, OpenAI call, canonical runtime/credential/queue change or RESUME occurred.
