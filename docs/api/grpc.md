# gRPC exceptions

Kafka remains the only inter-service domain transport. gRPC or HTTP is permitted only for technical infrastructure APIs, owner-internal compute connectors, health/readiness, operator APIs, and controlled public egress. Such interfaces cannot transfer canonical domain ownership or replace a required Kafka event.
