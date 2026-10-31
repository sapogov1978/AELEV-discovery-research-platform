"""Operator entry point for the shipped, networkless own restoration stage."""

from __future__ import annotations

import argparse
import json
import logging
import re
import sys
from typing import Any, cast

from .installation_backup import generation_fields
from .installation_docker import Docker
from .installation_journal import reason
from .json_codec import encode


def restore(
    docker: Docker,
    image_id: str,
    daemon_id: str,
    *,
    generation: str | None = None,
    preparation_source: str | None = None,
) -> dict[str, Any]:
    """Require an existing own backup; create only the separate restore volume."""
    generation_fields(generation)
    generation_fields(preparation_source)
    if generation is not None and preparation_source is not None:
        raise ValueError("ASC_INSTALL_DATABASE_RESTORE_PROFILE_INVALID")
    if re.fullmatch(r"sha256:[a-f0-9]{64}", image_id) is None:
        raise ValueError("ASC_INSTALL_RESTORE_IMAGE_INVALID")
    image = docker.inspect("image", image_id)
    if (
        image is None
        or image.get("Id") != image_id
        or image.get("Config", {}).get("Labels", {}).get("io.aelev.asc.restore-helper")
        != "1"
    ):
        raise ValueError("ASC_INSTALL_RESTORE_IMAGE_INVALID")
    if (
        generation is not None
        and image["Config"]["Labels"].get("io.aelev.asc.database-generation") != "1"
    ):
        raise ValueError("ASC_INSTALL_DATABASE_GENERATION_HELPER_REQUIRED")
    if (
        preparation_source is not None
        and image["Config"]["Labels"].get("io.aelev.asc.credential-archives") != "1"
    ):
        raise ValueError("ASC_INSTALL_DATABASE_CREDENTIAL_HELPER_REQUIRED")
    backup = docker.resource_name("database-backup")
    docker.require_owned("volume", backup, "database-backup")
    target = docker.volume("database-restore")
    docker.task(
        image_id=image_id,
        module="advance_screening.installation_material",
        initialize_root=True,
        arguments=(
            "initialize",
            "--root",
            "/var/lib/aelev-database-restore",
            "--role",
            "database-restore",
        ),
        volumes=[
            (target, "database-restore", "/var/lib/aelev-database-restore", False)
        ],
    )
    raw = docker.task(
        image_id=image_id,
        module="advance_screening.installation_restore",
        arguments=(
            "--installation-id",
            docker.installation_id,
            "--project",
            docker.project,
            "--daemon-id",
            daemon_id,
            *(("--generation", generation) if generation is not None else ()),
            *(
                ("--preparation-source", preparation_source)
                if preparation_source is not None
                else ()
            ),
        ),
        volumes=[
            (backup, "database-backup", "/var/lib/aelev-database-backup", True),
            (target, "database-restore", "/var/lib/aelev-database-restore", False),
        ],
    )
    report = json.loads(raw)
    if not isinstance(report, dict):
        raise ValueError("ASC_INSTALL_DATABASE_RESTORE_RESULT_INVALID")
    result = cast(dict[str, Any], report)
    if (
        result.get("owner") != "advance-screening"
        or result.get("installation_id") != docker.installation_id
        or result.get("restore_verified") is not True
        or result.get("runtime_switched") is not False
    ):
        raise ValueError("ASC_INSTALL_DATABASE_RESTORE_RESULT_INVALID")
    if generation is not None:
        raw_archive = result.get("archive")
        if (
            not isinstance(raw_archive, dict)
            or cast(dict[str, Any], raw_archive).get("generation_sha256") != generation
        ):
            raise ValueError("ASC_INSTALL_DATABASE_RESTORE_RESULT_INVALID")
    if preparation_source is not None:
        raw_archive = result.get("archive")
        if (
            not isinstance(raw_archive, dict)
            or cast(dict[str, Any], raw_archive).get("source_sha256")
            != preparation_source
        ):
            raise ValueError("ASC_INSTALL_DATABASE_RESTORE_RESULT_INVALID")
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("installation-id", "project", "daemon-id", "image"):
        parser.add_argument("--" + name, required=True)
    profile = parser.add_mutually_exclusive_group()
    profile.add_argument("--generation")
    profile.add_argument("--preparation-source")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    try:
        docker = Docker(args.project, args.installation_id, args.daemon_id)
        report = restore(
            docker,
            args.image,
            args.daemon_id,
            generation=args.generation,
            preparation_source=args.preparation_source,
        )
        sys.stdout.buffer.write(encode(report) + b"\n")
    except (OSError, ValueError, TypeError, KeyError) as error:
        logging.getLogger(__name__).error(json.dumps({"code": reason(error)}))
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
