"""Fail-closed verification after restoring canonical PMS PostgreSQL state."""

from __future__ import annotations

import hashlib
from typing import cast

from sqlalchemy import text

from policy_management.domain import parse_stored_definition, sha256
from policy_management.repository import Repository


def verify_restored_state(repository: Repository) -> dict[str, int]:
    repository.ready()
    counts = {
        "policies": 0,
        "localizations": 0,
        "inbox_events": 0,
        "outbox_events": 0,
    }
    with repository.engine.connect() as connection:
        invalid_active = connection.execute(
            text("SELECT count(*) > 1 FROM policy_version WHERE state='ACTIVE'")
        ).scalar_one()
        if invalid_active:
            raise RuntimeError("PMS_RESTORE_ACTIVE_POLICY_INVALID")
        policies = connection.execute(
            text(
                "SELECT policy_ref,definition FROM policy_version ORDER BY version"
            )
        ).mappings()
        for row in policies:
            definition = parse_stored_definition(row["definition"])
            if (
                sha256(definition.canonical_bytes()) != row["policy_ref"]
            ):
                raise RuntimeError("PMS_RESTORE_POLICY_DIGEST_MISMATCH")
            counts["policies"] += 1
        localizations = connection.execute(
            text("""
                SELECT localization.*,policy.definition
                FROM policy_localization AS localization
                JOIN policy_version AS policy USING(policy_ref)
                ORDER BY localization.policy_ref,target_language
            """)
        ).mappings()
        for row in localizations:
            if row["state"] == "READY":
                definition = parse_stored_definition(row["definition"])
                lines = cast(list[str], row["translated_lines"])
                if len(lines) != len(definition.lines) or row[
                    "localization_ref"
                ] != repository._localization_ref(  # pyright: ignore[reportPrivateUsage]
                    str(row["policy_ref"]), str(row["target_language"]), lines
                ):
                    raise RuntimeError("PMS_RESTORE_LOCALIZATION_INVALID")
            counts["localizations"] += 1
        for table, key in (
            ("inbox_event", "inbox_events"),
            ("outbox_event", "outbox_events"),
        ):
            rows = connection.execute(
                text(f"SELECT payload,payload_digest FROM {table}")
            ).mappings()
            for row in rows:
                raw = bytes(row["payload"])
                actual = "sha256:" + hashlib.sha256(raw).hexdigest()
                if actual != row["payload_digest"]:
                    raise RuntimeError("PMS_RESTORE_EVENT_DIGEST_MISMATCH")
                counts[key] += 1
    return counts
