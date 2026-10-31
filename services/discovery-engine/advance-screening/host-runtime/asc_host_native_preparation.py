"""Prepare the existing Metal release before the coordinated writer handover."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

import asc_host_artifacts as artifacts
import asc_host_install as installer
import asc_host_installation_state as configuration
import asc_host_model_transfer as transfer
from asc_host_recovery import RecoveryOperator, require


def ensure(
    root: Path,
    document: dict[str, Any],
    *,
    client: RecoveryOperator,
    installation: str,
    installer_image: str,
) -> None:
    """One existing install journal; never apply, stop or replace a generation."""
    require(
        document.get("owner") == "advance-screening"
        and document.get("plan", {}).get("installation_id") == installation
        and document["plan"].get("control", {}).get("project") == client.project
        and document["plan"].get("compute", {}).get("backend") == "metal",
        "ASC_INSTALL_NATIVE_PREPARATION_SCOPE_INVALID",
    )
    root = artifacts.owner_root(root, read_only=True)
    # No destructive control stage is active while this local install lease is
    # held. The caller acquires its control-installation lock only afterwards.
    with artifacts.instance_lock(root, "install.lock"):
        if configuration.selected(root) is not None:
            # Preserve any existing generation verbatim. A missing invitation,
            # foreign UUID or drift fails here, never triggers a fresh install.
            transfer.preflight(root, installation)
            return
        source = configuration.current(root)
        require(source is not None, "ASC_INSTALL_NATIVE_EXISTING_RELEASE_REQUIRED")
        assert source is not None
        before = configuration.object_value(json.loads(source))
        require(
            before.get("owner") == "advance-screening"
            and before.get("schema_version") == 1
            and before.get("host", {}).get("system") == "Darwin"
            and before.get("selection", {}).get("backend") == "metal"
            and not before.get("native_compute"),
            "ASC_INSTALL_NATIVE_EXISTING_RELEASE_INVALID",
        )
        for field, minimum, maximum in (
            ("port", 1024, 65535),
            ("threads", 1, 64),
            ("memory_gib", 6, 64),
        ):
            value = before.get(field)
            require(
                type(value) is int and minimum <= value <= maximum,
                "ASC_INSTALL_NATIVE_RESOURCE_BINDING_INVALID",
            )
        for field in ("model", "client_directory"):
            require(
                isinstance(before.get(field), str)
                and Path(before[field]).is_absolute(),
                "ASC_INSTALL_NATIVE_EXISTING_RELEASE_INVALID",
            )
        require(
            client.command("info", "--format", "{{.ID}}").decode().strip()
            == client.daemon,
            "ASC_INSTALL_CONTROL_DAEMON_CHANGED",
        )
        inputs = artifacts.owner_root(root / "deployment-inputs")
        raw = configuration.encoded(document)
        require(len(raw) <= 262144, "ASC_INSTALL_CONTROL_REQUEST_TOO_LARGE")
        request = inputs / (configuration.sha(raw) + ".json")
        if request.exists() or request.is_symlink():
            require(
                artifacts.read_private(request, 262144) == raw,
                "ASC_INSTALL_NATIVE_PREPARATION_REQUEST_CHANGED",
            )
        else:
            artifacts.save(request, document)
        configuration.synchronize(inputs)
        configuration.synchronize(root)
        args = argparse.Namespace(
            root=root,
            backend="metal",
            model_directory=Path(before["model"]).parent,
            port=before["port"],
            threads=before["threads"],
            memory_gib=before["memory_gib"],
            client_directory=Path(before["client_directory"]),
            no_start=True,
            prepare_only=True,
            invitation=None,
            compute_request=request,
        )
        installer.install(
            args, compute_scope=(client.daemon, installer_image, configuration.sha(raw))
        )
        require(
            configuration.current(root) == source,
            "ASC_INSTALL_NATIVE_PREPARATION_CHANGED_LIVE_RELEASE",
        )
        transfer.preflight(root, installation)
