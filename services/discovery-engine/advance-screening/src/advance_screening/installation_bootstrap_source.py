"""Delegate one approved compute node to the public SPIRE operator only."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from . import installation_identity_operator
from .events import object_value
from .installation_bootstrap_channel import digest
from .installation_docker import Docker
from .installation_handover import preserve
from .installation_operator import operation
from .installation_plan import Plan
from .installation_spire import parameters, prepare


class Source:
    """Only the temporary operator has Docker access, never its remote client."""

    def __init__(self, plan: Plan, docker: Docker, daemon_id: str, root: Path) -> None:
        if plan.compute.node_id is None:
            raise ValueError("ASC_INSTALL_BOOTSTRAP_EXPLICIT_NODE_REQUIRED")
        # A per-node operator scope cannot overwrite a previous Mac request or
        # another node's staged files. It is not a new running application.
        project = (
            "asc-bootstrap-"
            + hashlib.sha256(
                (plan.installation_id + ":" + plan.compute.node_id).encode()
            ).hexdigest()[:32]
        )
        self.plan = Plan.model_validate(
            {
                **plan.public(),
                "control": {**plan.public()["control"], "project": project},
            }
        )
        self.docker = docker.peer(project)
        self.daemon_id = daemon_id
        self.root = root
        self.docker.volume("operator")
        with operation(self.docker, daemon_id, root):
            preserve(root / "bootstrap-source-plan.json", self.plan.public())
            prepare(parameters(self.plan), root / "bootstrap-registration")
            self.request = object_value(
                json.loads(
                    (root / "bootstrap-registration/compute/request.json").read_bytes()
                )
            )

    def __call__(self, initial: bool) -> dict[str, Any]:
        with operation(self.docker, self.daemon_id, self.root):
            report = installation_identity_operator.run(
                {
                    "owner": "advance-screening",
                    "schema_version": 1,
                    "plan": self.plan.public(),
                    "role": "compute",
                    "action": "prepare-bootstrap" if initial else "export-bootstrap",
                },
                self.docker,
                self.daemon_id,
                self.root,
            )
            exported = object_value(report["bootstrap"])
            if exported.get("node_id") != self.request["node_id"]:
                raise ValueError("ASC_INSTALL_BOOTSTRAP_SOURCE_CHANGED")
            image = self.docker.image(
                self.plan.images.installer,
                production=self.plan.environment == "production",
            )
            package = self.docker.bootstrap_package(
                self.plan, self.request["operation_id"], image
            )
            # Recheck current provider entry after copying; cached local bytes
            # alone never authorize another delivery after revoke.
            checked = installation_identity_operator.run(
                {
                    "owner": "advance-screening",
                    "schema_version": 1,
                    "plan": self.plan.public(),
                    "role": "compute",
                    "action": "export-bootstrap",
                },
                self.docker,
                self.daemon_id,
                self.root,
            )
            if digest(checked) != digest(report):
                raise ValueError("ASC_INSTALL_BOOTSTRAP_SOURCE_CHANGED")
            return package
