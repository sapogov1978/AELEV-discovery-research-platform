"""Runtime envelopes keep the common AELEV CloudEvents shape."""

import json

from discovery_scope.contracts import MODE_TYPE, base_data, cloud_event
from discovery_scope.domain import list_digest


def test_mode_event_has_common_envelope_and_provenance() -> None:
    data = {
        **base_data({"actor_id": "operator"}),
        "scope_id": "discovery",
        "scope_revision": 1,
        "mode": "INTERNET_AND_USER_LIST",
        "list_version": 2,
        "list_digest": list_digest(("https://example.test/",)),
        "entry_count": 1,
    }
    event = json.loads(cloud_event(MODE_TYPE, "discovery", data))
    assert set(
        (
            "specversion",
            "id",
            "source",
            "type",
            "time",
            "subject",
            "datacontenttype",
            "dataschema",
            "correlationid",
            "causationid",
            "traceparent",
            "data",
        )
    ).issubset(event)
    assert event["time"] == data["recorded_at"]
    assert data["provenance"] == {
        "owner_context": "DISCOVERY_SCOPE",
        "producer_id": "discovery-scope",
        "producer_version": "2.0.0",
        "input_refs": [],
    }
