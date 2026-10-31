"""Compatibility reader for localization progress created before PMS ownership."""

from typing import cast

PROGRESS_KIND = "PROFILE_LOCALIZATION_PROGRESS_V1"
_FIELDS = ("positive_terms", "excluded_terms", "excluded_topics")


def partial_localized_profile(progress: object) -> dict[str, object] | None:
    """Expose already saved units as hints, without executing a translator."""
    if not isinstance(progress, dict):
        return None
    data = cast(dict[str, object], progress)
    if data.get("kind") != PROGRESS_KIND:
        return None
    request = data.get("request")
    units = data.get("units")
    if not isinstance(request, dict) or not isinstance(units, list):
        return None
    source_value = cast(dict[str, object], request).get("profile")
    typed_units = cast(list[object], units)
    if not isinstance(source_value, dict) or len(typed_units) < 2:
        return None
    source = cast(dict[str, object], source_value)
    values: list[object] = [source.get("subject_area")]
    counts: dict[str, int] = {}
    for field in _FIELDS:
        raw = source.get(field)
        if not isinstance(raw, list):
            return None
        counts[field] = len(cast(list[object], raw))
        values.extend(cast(list[object], raw))
    translated: list[str] = []
    for index, raw_unit in enumerate(typed_units):
        if index >= len(values) or not isinstance(raw_unit, dict):
            return None
        unit = cast(dict[str, object], raw_unit)
        if unit.get("source_text") != values[index]:
            return None
        response = unit.get("response")
        if not isinstance(response, dict):
            return None
        raw_profile = cast(dict[str, object], response).get("profile")
        if not isinstance(raw_profile, dict):
            return None
        value = cast(dict[str, object], raw_profile).get("subject_area")
        if not isinstance(value, str) or not value.strip():
            return None
        translated.append(value)
    result: dict[str, object] = {"subject_area": translated[0]}
    offset = 1
    for field in _FIELDS:
        count = counts[field]
        result[field] = translated[offset : offset + count]
        offset += count
    return result if result["positive_terms"] else None
