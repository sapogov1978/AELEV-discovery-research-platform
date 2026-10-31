from collections.abc import Mapping, Sequence
from typing import Any

class _Future:
    def result(self, timeout: float | None = ...) -> Any: ...

class _PartitionMetadata:
    replicas: list[int]

class _TopicMetadata:
    error: object | None
    partitions: dict[int, _PartitionMetadata]

class _ClusterMetadata:
    topics: dict[str, _TopicMetadata]

class _ConfigEntry:
    value: str

class AdminClient:
    def __init__(self, config: Mapping[str, object]) -> None: ...
    def list_topics(
        self, topic: str | None = ..., timeout: float = ...
    ) -> _ClusterMetadata: ...
    def create_topics(self, new_topics: Sequence[NewTopic]) -> dict[str, _Future]: ...
    def describe_configs(
        self, resources: Sequence[ConfigResource]
    ) -> dict[ConfigResource, _Future]: ...

class NewTopic:
    topic: str
    num_partitions: int
    replication_factor: int
    config: Mapping[str, str] | None
    def __init__(
        self,
        topic: str,
        num_partitions: int = ...,
        replication_factor: int = ...,
        config: Mapping[str, str] | None = ...,
    ) -> None: ...

class ConfigResource:
    class Type:
        TOPIC: int

    name: str
    def __init__(self, restype: int, name: str) -> None: ...
