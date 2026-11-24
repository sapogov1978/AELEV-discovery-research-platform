"""Cold startup reads only the owner control; it never resumes or claims work."""

from typing import cast
from unittest.mock import MagicMock

import pytest

from advance_screening.single_step import paused_status
from advance_screening.repository import Repository


@pytest.mark.parametrize(
    "desired,leases,steps,ready",
    [
        ("PAUSED", 0, 0, True),
        ("RUNNING", 0, 0, False),
        ("PAUSED", 1, 0, False),
        ("PAUSED", 0, 1, False),
    ],
)
def test_owner_status_is_read_only_and_requires_a_drained_pause(
    desired: str,
    leases: int,
    steps: int,
    ready: bool,
) -> None:
    repository = MagicMock(spec=Repository)
    repository.engine = MagicMock()
    connection = repository.engine.connect.return_value.__enter__.return_value
    responses = [MagicMock()]
    for value in (desired, leases, steps):
        response = MagicMock()
        response.scalar_one.return_value = value
        responses.append(response)
    connection.execute.side_effect = responses
    actual = paused_status(cast(Repository, repository))
    assert actual["ready_for_bounded_processing"] is ready
    assert actual["desired_state"] == desired
    statements = [
        str(call.args[0]).strip() for call in connection.execute.call_args_list
    ]
    assert statements[0] == "SET TRANSACTION READ ONLY"
    assert all(statement.startswith("SELECT ") for statement in statements[1:])
