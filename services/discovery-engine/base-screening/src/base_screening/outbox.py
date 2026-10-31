from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class OutboxRecord:
    event_id: str
    topic: str
    partition_key: str
    payload: bytes
