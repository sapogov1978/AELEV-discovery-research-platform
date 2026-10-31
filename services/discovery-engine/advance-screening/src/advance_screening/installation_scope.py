"""Canonical fixed runtime scope shared by inventory and native bootstrap."""

SQL_ROLES = {"api", "worker", "trainer", "consumer", "outbox", "durable-delivery"}
ROLES = SQL_ROLES | {"ui", "status-publisher", "telemetry-sender"}
