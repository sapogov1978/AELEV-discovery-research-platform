"""Full read verification batches transport, never samples or changes row hashes."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator
from typing import Any, Self, cast

import pytest
from sqlalchemy.dialects.postgresql import dialect
from sqlalchemy.engine import Engine
from sqlalchemy.exc import DBAPIError, SQLAlchemyError

from advance_screening import installation_restore as restore


class Rows:
    def __init__(self, values: list[Any]) -> None:
        self.values = values
        self.batch: int | None = None
        self.closed = False

    def __iter__(self) -> Iterator[Any]:
        return iter(self.values)

    def partitions(self, batch: int) -> Iterator[list[Any]]:
        assert self.batch == batch == 32
        for start in range(0, len(self.values), batch):
            yield self.values[start : start + batch]

    def close(self) -> None:
        self.closed = True

    def scalar_one(self) -> Any:
        assert len(self.values) == 1
        return self.values[0]

    def one(self) -> Any:
        return self.scalar_one()

    def mappings(self) -> Iterator[Any]:
        return iter(self.values)

    def yield_per(self, batch: int) -> Self:
        self.batch = batch
        return self

    def scalars(self) -> Iterator[str]:
        assert self.batch == 32
        return iter(self.values)


class Connection:
    def __init__(self) -> None:
        self.queries: list[str] = []
        self.options: list[dict[str, Any]] = []
        self.identity: tuple[str, int] = ("advance-screening", 11)
        self.head = restore.HEAD
        self.control = [
            {"role": role, "desired_state": "PAUSED", "revision": 2}
            for role in sorted(restore.ROLES)
        ]
        self.values = [json.dumps({"id": i, "value": "site"}) for i in range(65)]
        self.streams: list[Rows] = []
        self.database = restore.DATABASE
        self.collatable: list[str] = []
        self.defect: str | None = None

    def connect(self) -> Self:
        return self

    def execution_options(self, **values: Any) -> Self:
        self.options.append(values)
        return self

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_args: Any) -> None:
        pass

    def execute(self, statement: Any, parameters: dict[str, Any] | None = None) -> Rows:
        query = str(statement)
        self.queries.append(query)
        if query.startswith("SET"):
            assert not any(v.get("stream_results") for v in self.options)
            return Rows([])
        if query == "SELECT current_database()":
            return Rows([self.database])
        if "FROM pg_attribute" in query:
            assert parameters is not None and parameters["relation"].startswith(
                "public."
            )
            return Rows(self.collatable)
        if "FROM stage_identity" in query:
            return Rows([self.identity])
        if "FROM alembic_version" in query:
            return Rows([self.head])
        if "FROM process_control" in query:
            return Rows(self.control)
        if query.startswith("SELECT id FROM public.with_pk ORDER BY"):
            result = Rows([(index,) for index in range(len(self.values))])
        elif query.startswith(
            "SELECT id,row_to_json(t)::text FROM public.with_pk t WHERE"
        ):
            assert parameters is not None and 1 <= len(parameters) <= 32
            assert "ORDER BY" not in query
            assert self.options[-1] == {"stream_results": False}
            values: list[tuple[Any, Any]] = [
                (index, self.values[index])
                for index in reversed(list(parameters.values()))
            ]
            if self.defect == "missing":
                values.pop()
            elif self.defect == "duplicate":
                values.append(values[0])
            elif self.defect == "foreign":
                values[0] = (9999, self.values[0])
            elif self.defect == "payload":
                values[0] = (values[0][0], None)
            result = Rows(values)
        else:
            assert query.startswith(
                "SELECT row_to_json(t)::text FROM public.without_pk"
            )
            result = Rows(self.values)
        self.streams.append(result)
        return result


class Inspector:
    @staticmethod
    def get_table_names(**_kwargs: Any) -> list[str]:
        return ["without_pk", "with_pk"]

    @staticmethod
    def get_pk_constraint(table: str, **_kwargs: Any) -> dict[str, Any]:
        return {"constrained_columns": ["id"] if table == "with_pk" else []}


def inspector(_connection: Any) -> Inspector:
    return Inspector()


def engine(connection: Connection) -> Engine:
    class Adapter:
        def __init__(self) -> None:
            self.dialect = dialect()

        def connect(self) -> Connection:
            return connection

    return cast(Engine, Adapter())


def test_all_rows_and_both_ordering_paths_are_verified_in_bounded_batches(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    connection = Connection()
    monkeypatch.setattr(restore, "inspect", inspector)
    result = restore.contents(engine(connection))
    digest = hashlib.sha256()
    for value in connection.values:
        raw = value.encode()
        digest.update(len(raw).to_bytes(8, "big"))
        digest.update(raw)
    assert result == {
        "schema_head": restore.HEAD,
        "process_control": connection.control,
        "tables": {
            name: {"rows": 65, "sha256": digest.hexdigest()}
            for name in ("with_pk", "without_pk")
        },
    }
    assert len(connection.streams) == 5
    assert all(stream.batch == 32 for stream in connection.streams)
    assert all(stream.closed for stream in connection.streams)
    assert [
        query for query in connection.queries if query.startswith("SELECT row_to_json")
    ] == [
        "SELECT row_to_json(t)::text FROM public.without_pk t "
        'ORDER BY row_to_json(t)::text COLLATE "C"',
    ]
    assert "SELECT id FROM public.with_pk ORDER BY id" in connection.queries
    assert [len(stream.values) for stream in connection.streams[:4]] == [65, 32, 32, 1]
    assert connection.options[0] == {"isolation_level": "REPEATABLE READ"}
    assert connection.queries[:2] == [
        "SET TRANSACTION READ ONLY",
        "SET LOCAL statement_timeout='120s'",
    ]


def test_source_and_copy_share_canonical_settings_and_text_key_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    connection = Connection()
    connection.database = "advance_screening"
    connection.collatable = ["id"]
    monkeypatch.setattr(restore, "inspect", inspector)
    result = restore.contents(engine(connection), database="advance_screening")
    assert result["schema_head"] == restore.HEAD
    assert "SET LOCAL TIME ZONE 'UTC'" in connection.queries
    assert "SET LOCAL DateStyle='ISO, YMD'" in connection.queries
    assert any('ORDER BY id COLLATE "C"' in query for query in connection.queries)


@pytest.mark.parametrize("changed", ["identity", "head", "control"])
def test_wrong_identity_schema_or_control_never_streams_rows(
    monkeypatch: pytest.MonkeyPatch, changed: str
) -> None:
    connection = Connection()
    if changed == "identity":
        connection.identity = ("another-owner", 11)
    elif changed == "head":
        connection.head = "unrecognised"
    else:
        connection.control.pop()
    monkeypatch.setattr(restore, "inspect", inspector)
    with pytest.raises(ValueError, match="ASC_INSTALL_DATABASE_RESTORE_"):
        restore.contents(engine(connection))
    assert not connection.streams


def test_elapsed_restore_deadline_never_opens_the_database() -> None:
    connection = Connection()
    with pytest.raises(ValueError, match="ASC_INSTALL_DATABASE_RESTORE_DEADLINE"):
        restore.contents(engine(connection), deadline=-1)
    assert not connection.queries


def test_full_read_obeys_the_shared_restore_deadline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = 0

    def clock() -> float:
        nonlocal calls
        calls += 1
        return 0.0 if calls < 9 else 901.0

    connection = Connection()
    monkeypatch.setattr(restore, "inspect", inspector)
    monkeypatch.setattr(restore.time, "monotonic", clock)
    with pytest.raises(ValueError, match="ASC_INSTALL_DATABASE_RESTORE_DEADLINE"):
        restore.contents(engine(connection), deadline=900)
    assert len(connection.streams) == 2
    assert all(stream.closed for stream in connection.streams)


@pytest.mark.parametrize("defect", ["missing", "duplicate", "foreign", "payload"])
def test_key_batch_requires_exact_unique_complete_rows(
    monkeypatch: pytest.MonkeyPatch, defect: str
) -> None:
    connection = Connection()
    connection.defect = defect
    monkeypatch.setattr(restore, "inspect", inspector)
    with pytest.raises(ValueError, match="RESTORE_ROWS_INVALID"):
        restore.contents(engine(connection))
    assert all(stream.closed for stream in connection.streams)


@pytest.mark.parametrize(
    ("sqlstate", "code"),
    [("53400", "QUERY_LIMIT"), ("57014", "QUERY_DEADLINE"), ("08006", "QUERY_FAILED")],
)
def test_database_failure_exposes_only_safe_error_class(
    monkeypatch: pytest.MonkeyPatch, sqlstate: str, code: str
) -> None:
    class DatabaseFailure(Exception):
        sqlstate: str

    failure = DatabaseFailure("private database details")
    failure.sqlstate = sqlstate

    def fail(*_args: Any, **_kwargs: Any) -> Any:
        raise DBAPIError("private SQL", {"private": "value"}, failure)

    monkeypatch.setattr(restore, "_contents", fail)
    with pytest.raises(ValueError) as caught:
        restore.contents(engine(Connection()))
    assert str(caught.value) == "ASC_INSTALL_DATABASE_RESTORE_" + code
    assert caught.value.__suppress_context__


def test_driver_failure_does_not_expose_its_details(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail(*_args: Any, **_kwargs: Any) -> Any:
        raise SQLAlchemyError("private connection details")

    monkeypatch.setattr(restore, "_contents", fail)
    with pytest.raises(ValueError, match="^ASC_INSTALL_DATABASE_RESTORE_QUERY_FAILED$"):
        restore.contents(engine(Connection()))
