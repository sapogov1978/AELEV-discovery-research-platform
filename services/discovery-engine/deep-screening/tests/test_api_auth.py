# pyright: reportAttributeAccessIssue=false, reportPrivateUsage=false
# pyright: reportUnknownMemberType=false

from __future__ import annotations

from email.message import Message
from unittest.mock import Mock

from deep_screening.api import Handler
from deep_screening.auth import OperatorIdentity


def handler(roles: frozenset[str], *, token: str = "opaque") -> tuple[Handler, Mock]:
    value = object.__new__(Handler)
    value.headers = Message()
    if token:
        value.headers["Authorization"] = "Bearer " + token
    authenticator = Mock()
    authenticator.authenticate.return_value = OperatorIdentity("operator-1", roles)
    value.authenticator = authenticator
    value.send_response = Mock()
    value.send_header = Mock()
    value.end_headers = Mock()
    value._json = Mock()
    return value, authenticator


def test_owner_api_requires_bearer_token() -> None:
    value, authenticator = handler(frozenset(), token="")
    assert value._authorize() is None
    value.send_response.assert_called_once_with(401)
    authenticator.authenticate.assert_not_called()


def test_owner_api_requires_exact_operator_role() -> None:
    value, _ = handler(frozenset({"foreign.operator"}))
    assert value._authorize() is None
    value._json.assert_called_once_with(403, {"detail": "DSS_OPERATOR_FORBIDDEN"})


def test_owner_api_uses_authenticated_subject_as_actor() -> None:
    value, authenticator = handler(frozenset({"discovery.web.operator"}))
    assert value._authorize() == OperatorIdentity(
        "operator-1", frozenset({"discovery.web.operator"})
    )
    authenticator.authenticate.assert_called_once_with("opaque")
