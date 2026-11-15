"""Read the owner-local projection of an opaque compute provider."""

from __future__ import annotations

from typing import Any

from sqlalchemy import Connection, Engine, text

from .compute_admission import DIGEST


def provider(connection: Connection) -> dict[str, Any]:
    workers = (
        connection.execute(
            text(
                "SELECT blocker,model_info FROM stage_runtime_status "
                "WHERE role='worker' AND heartbeat_at>now()-interval '30 seconds' "
                "ORDER BY worker_id"
            )
        )
        .mappings()
        .all()
    )
    if not workers:
        selected = connection.execute(
            text("SELECT digest FROM stage_model_selection WHERE slot=1")
        ).scalar_one_or_none()
        if selected is None:
            return {
                "status": "MISSING",
                "blocker": "ASC_COMPUTE_NOT_CONFIGURED",
                "info": None,
            }
        return {
            "status": "UNAVAILABLE",
            "blocker": "ASC_WORKER_UNAVAILABLE",
            "info": None,
        }
    infos = [row["model_info"] for row in workers if row["model_info"] is not None]
    consistent = (
        len(infos) == len(workers)
        and len(
            {
                (
                    item["bundle_digest"],
                    item.get("image_digest"),
                    item.get("admission_digest"),
                )
                for item in infos
            }
        )
        == 1
    )
    if consistent and all(row["blocker"] is None for row in workers):
        admitted = (
            infos[0].get("admission_status") == "QUALITY_ADMITTED"
            and infos[0].get("quality_admitted") is True
            and bool(infos[0].get("admission_id"))
            and DIGEST.fullmatch(str(infos[0].get("image_digest", ""))) is not None
            and DIGEST.fullmatch(str(infos[0].get("admission_digest", ""))) is not None
        )
        return {
            "status": "ADMITTED" if admitted else "NOT_ADMITTED",
            "blocker": None if admitted else "ASC_COMPUTE_QUALITY_NOT_ADMITTED",
            "info": infos[0],
        }
    blocker = next(
        (row["blocker"] for row in workers if row["blocker"]),
        "ASC_COMPUTE_RELEASES_CONFLICT",
    )
    return {
        "status": "MISSING" if blocker == "ASC_COMPUTE_NOT_CONFIGURED" else "BLOCKED",
        "blocker": blocker,
        "info": infos[0] if consistent else None,
    }


def status(engine: Engine) -> dict[str, Any]:
    with engine.connect() as connection:
        connection.execute(text("SET LOCAL statement_timeout='5s'"))
        return {
            "owner": "advance-screening",
            "model": provider(connection),
            "provider": {
                "contract": "opaque-provider-v1",
                "task": "SITE_RELEVANCE",
                "capabilities": ["INFERENCE"],
                "implementation_in_repository": False,
                "training_managed_by_drp": False,
            },
        }
