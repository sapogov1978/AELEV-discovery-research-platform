from collections.abc import Mapping
from concurrent.futures import Future
from typing import Any

from . import TopicCollection

class NewTopic:
    topic: str
    def __init__(
        self,
        topic: str,
        *,
        num_partitions: int,
        replication_factor: int,
        config: Mapping[str, str] | None = ...,
    ) -> None: ...

class ConfigResource:
    class Type:
        TOPIC: int

    def __init__(self, restype: int, name: str) -> None: ...

class AdminClient:
    def __init__(self, configuration: Mapping[str, object]) -> None: ...
    def list_topics(self, *, timeout: float) -> Any: ...
    def create_topics(self, topics: list[NewTopic]) -> dict[str, Future[None]]: ...
    def describe_configs(self, resources: list[ConfigResource]) -> Any: ...
    def describe_topics(
        self, topics: TopicCollection, *, request_timeout: float = ...
    ) -> dict[str, Future[Any]]: ...
