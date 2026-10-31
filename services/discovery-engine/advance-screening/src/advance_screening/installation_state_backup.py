"""Operator entry for two already stopped own state volumes; no lifecycle action."""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import re
import sys
from pathlib import Path
from typing import Any

from .installation_client import reserve_root
from .installation_docker import Docker
from .installation_files import atomic
from .installation_journal import load, reason
from .installation_material import existing
from .installation_operator import operation
from .installation_state import ROLES, quiesced
from .json_codec import encode


def backup(
    docker: Docker, inventory: dict[str, Any], image_id: str, daemon_id: str, root: Path
) -> dict[str, Any]:
    """Publish a combined receipt only after both generations remain stopped."""
    with operation(docker, daemon_id, root):
        docker.wait_idle()
        generation = quiesced(docker, inventory)
        if re.fullmatch(r"sha256:[a-f0-9]{64}", image_id) is None:
            raise ValueError("ASC_INSTALL_STATE_BACKUP_SCOPE_INVALID")
        digest = hashlib.sha256(encode(generation)).hexdigest()
        directory = reserve_root(
            root / "state-backups" / digest, "installer-control", docker.installation_id
        )
        selection = {
            "owner": "advance-screening",
            "schema_version": 1,
            "installation_id": docker.installation_id,
            "project": docker.project,
            "daemon_id": daemon_id,
            "generation_sha256": digest,
            "image_id": image_id,
        }
        selected = directory / "selection.json"
        if selected.exists() or selected.is_symlink():
            if existing(selected, 0o600) != encode(selection):
                raise ValueError("ASC_INSTALL_STATE_BACKUP_SELECTION_CHANGED")
        else:
            atomic(selected, encode(selection))
        proofs: dict[str, Any] = {}
        for role in sorted(ROLES):
            if quiesced(docker, inventory) != generation:
                raise ValueError("ASC_INSTALL_STATE_WRITER_CHANGED")
            proofs[role] = docker.state_backup(
                inventory, role=role, image_id=image_id, daemon_id=daemon_id
            )
        if quiesced(docker, inventory) != generation:
            raise ValueError("ASC_INSTALL_STATE_WRITER_CHANGED")
        result = {
            "owner": "advance-screening",
            "schema_version": 1,
            "installation_id": docker.installation_id,
            "code": "ASC_INSTALL_STATE_BACKUPS_VERIFIED_NOT_DEPLOYED",
            "generation_sha256": digest,
            "image_id": image_id,
            "volumes": proofs,
            "runtime_switched": False,
            "queue_resumed": False,
        }
        path = directory / "result.json"
        if path.exists() or path.is_symlink():
            if load(path) != result:
                raise ValueError("ASC_INSTALL_STATE_ARCHIVE_REPORT_CHANGED")
        else:
            atomic(path, encode(result))
        return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inventory", type=Path, required=True)
    parser.add_argument("--image-id", required=True)
    parser.add_argument("--daemon-id", required=True)
    args = parser.parse_args()
    try:
        inventory = load(args.inventory, 65536)
        docker = Docker(
            inventory["source_project"], inventory["installation_id"], args.daemon_id
        )
        value = backup(
            docker,
            inventory,
            args.image_id,
            args.daemon_id,
            Path("/var/lib/aelev-installation"),
        )
        sys.stdout.buffer.write(encode(value) + b"\n")
    except (OSError, ValueError, TypeError, KeyError) as error:
        logging.getLogger(__name__).error(json.dumps({"code": reason(error)}))
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
