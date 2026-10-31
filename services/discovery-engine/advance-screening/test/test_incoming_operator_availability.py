"""Manual incoming decisions never depend on Qwen or training availability."""

from unittest.mock import Mock, patch

import pytest

from advance_screening.review import OperatorReview
from advance_screening.training import TrainingService


@pytest.mark.parametrize("state", ["PENDING", "RETRY"])
def test_unleased_input_is_available_without_reading_model_state(state: str) -> None:
    connection = Mock()
    with patch.object(
        TrainingService, "model", side_effect=AssertionError("Must not consult model")
    ) as model:
        assert OperatorReview.initial_review_allowed(
            connection, {"state": state, "result": None}
        )
    model.assert_not_called()
    connection.execute.assert_not_called()


@pytest.mark.parametrize("state", ["RUNNING", "FAILED", "COMPLETED", "CANCELLED"])
def test_other_states_do_not_gain_an_incoming_override(state: str) -> None:
    assert not OperatorReview.initial_review_allowed(
        Mock(), {"state": state, "result": None}
    )


@pytest.mark.parametrize("state", ["PENDING", "RETRY"])
def test_model_result_is_not_overwritten_by_incoming_review(state: str) -> None:
    assert not OperatorReview.initial_review_allowed(
        Mock(), {"state": state, "result": {"classification_stage": "QWEN"}}
    )
