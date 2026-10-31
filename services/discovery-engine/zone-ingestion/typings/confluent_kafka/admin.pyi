from collections.abc import Mapping, Sequence

class _PartitionMetadata:
    replicas: list[int]

class _TopicMetadata:
    error: object | None
    partitions: dict[int, _PartitionMetadata]

class _ClusterMetadata:
    topics: dict[str, _TopicMetadata]

class _CreateFuture:
    def result(self, timeout: float = ...) -> None: ...

class _ConfigEntry:
    value: str

class _DescribeFuture:
    def result(self, timeout: float = ...) -> dict[str, _ConfigEntry]: ...

class NewTopic:
    topic: str
    num_partitions: int
    replication_factor: int
    config: dict[str, str]
    def __init__(
        self,
        topic: str,
        *,
        num_partitions: int,
        replication_factor: int,
        config: Mapping[str, str],
    ) -> None: ...

class _ConfigResourceType:
    TOPIC: int

class ConfigResource:
    Type: _ConfigResourceType
    name: str
    def __init__(self, resource_type: int, name: str) -> None: ...

class AdminClient:
    def __init__(self, configuration: Mapping[str, object]) -> None: ...
    def list_topics(self, *, timeout: float = ...) -> _ClusterMetadata: ...
    def create_topics(
        self, topics: Sequence[NewTopic]
    ) -> dict[str, _CreateFuture]: ...
    def describe_configs(
        self, resources: Sequence[ConfigResource]
    ) -> dict[ConfigResource, _DescribeFuture]: ...
