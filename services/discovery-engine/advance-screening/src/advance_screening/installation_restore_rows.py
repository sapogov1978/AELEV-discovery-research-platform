"""Sort narrow keys, never wide payloads, while preserving exact row order."""

from __future__ import annotations

from collections.abc import Callable, Generator, Sequence
from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine

INVALID = "ASC_INSTALL_DATABASE_RESTORE_ROWS_INVALID"


def table_rows(
    connection: Connection,
    engine: Engine,
    table: str,
    primary: Sequence[str],
    order: str,
    batch: int,
    check: Callable[[], None],
) -> Generator[str]:
    """Yield every canonical JSON row; a batch is transport, not a sample."""
    quote = engine.dialect.identifier_preparer.quote
    relation = "public." + quote(table)
    if not primary:
        cursor = (
            connection.execution_options(stream_results=True)
            .execute(
                text(f"SELECT row_to_json(t)::text FROM {relation} t ORDER BY {order}")
            )
            .yield_per(batch)
        )
        try:
            yield from cursor.scalars()
        finally:
            cursor.close()
        return
    columns = ",".join(quote(key) for key in primary)
    cursor = (
        connection.execution_options(stream_results=True)
        .execute(text(f"SELECT {columns} FROM {relation} ORDER BY {order}"))
        .yield_per(batch)
    )
    try:
        for partition in cursor.partitions(batch):
            check()
            keys = [tuple(row) for row in partition]
            if not 0 < len(keys) <= batch or any(
                len(key) != len(primary) for key in keys
            ):
                raise ValueError(INVALID)
            wanted = set(keys)
            if len(wanted) != len(keys):
                raise ValueError(INVALID)
            parameters: dict[str, Any] = {}
            predicates: list[str] = []
            for row_index, key in enumerate(keys):
                terms: list[str] = []
                for column_index, column in enumerate(primary):
                    parameter = f"r{row_index}_k{column_index}"
                    parameters[parameter] = key[column_index]
                    terms.append(quote(column) + "=:" + parameter)
                predicates.append("(" + " AND ".join(terms) + ")")
            # Do not ORDER BY the payload query: reorder at most `batch` rows
            # by the authoritative key cursor after an exact completeness check.
            # Keep only narrow keys in a server cursor. The complete payload
            # result is bounded by the exact key batch and is safe to buffer.
            rows = (
                connection.execution_options(stream_results=False)
                .execute(
                    text(
                        f"SELECT {columns},row_to_json(t)::text "
                        f"FROM {relation} t WHERE " + " OR ".join(predicates)
                    ),
                    parameters,
                )
                .yield_per(batch)
            )
            values: dict[tuple[Any, ...], str] = {}
            try:
                for row in rows:
                    check()
                    identity = tuple(row[index] for index in range(len(primary)))
                    value = row[len(primary)]
                    if (
                        identity not in wanted
                        or identity in values
                        or not isinstance(value, str)
                    ):
                        raise ValueError(INVALID)
                    values[identity] = value
            finally:
                rows.close()
            if values.keys() != wanted:
                raise ValueError(INVALID)
            for key in keys:
                check()
                yield values[key]
    finally:
        cursor.close()
