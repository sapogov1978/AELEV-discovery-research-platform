"""Prepare the same owner's compute installation from canonical recipes."""

from __future__ import annotations

import base64
import hashlib
import json
from pathlib import Path
from typing import Any

from . import installation_compute_configuration as configuration
from . import installation_compute_runtime as runtime
from . import installation_identity_operator as identities
from .events import object_value
from .installation_client import reserve_root
from .installation_docker import Docker
from .installation_handover import preserve
from .installation_identity_client import stage
from .installation_operator import observe, operation
from .installation_plan import Plan
from .installation_spire import parameters
from .installation_spire import prepare as prepare_registration
from .json_codec import encode

ROOT = "/var/lib/aelev-compute"
MATERIAL = "advance_screening.installation_material"


def run(
    value: dict[str, Any], docker: Docker, daemon_id: str, root: Path
) -> dict[str, Any]:
    if (
        (set(value) - {"start"})
        not in (
            {"owner", "schema_version", "action", "plan", "release"},
            {"owner", "schema_version", "action", "plan", "release", "bootstrap"},
            {
                "owner",
                "schema_version",
                "action",
                "plan",
                "release",
                "bootstrap_channel",
            },
        )
        or value.get("owner") != "advance-screening"
        or type(value.get("schema_version")) is not int
        or value["schema_version"] != 1
        or value.get("action") != "compute-prepare"
        or type(value.get("start", True)) is not bool
    ):
        raise ValueError("ASC_INSTALL_COMPUTE_REQUEST_INVALID")
    plan = Plan.model_validate(value["plan"])
    start = value.get("start", True)
    if plan.compute.backend == "metal" and not start:
        raise ValueError("ASC_INSTALL_COMPUTE_NATIVE_SCOPE_INVALID")
    release = object_value(value["release"])
    native = (
        configuration.native_plan(plan, release)
        if plan.compute.backend == "metal"
        else None
    )
    container = (
        configuration.container_selection(plan, release) if native is None else None
    )
    if (
        plan.control.project != docker.project
        or plan.installation_id != docker.installation_id
    ):
        raise ValueError("ASC_INSTALL_COMPUTE_SCOPE_INVALID")
    images: dict[str, str] = {}
    for role in ("installer", "compute"):
        identifier = docker.image(
            getattr(plan.images, role), production=plan.environment == "production"
        )
        image = docker.inspect("image", identifier)
        if (
            image is None
            or image.get("Id") != identifier
            or image.get("Config", {})
            .get("Labels", {})
            .get("io.aelev.asc.compute-bootstrap")
            != "1"
            or container is not None
            and image.get("Config", {})
            .get("Labels", {})
            .get("io.aelev.asc.compute-container")
            != "1"
            or role == "installer"
            and image.get("Config", {})
            .get("Labels", {})
            .get("io.aelev.asc.recovery-handoff")
            != "1"
            or role == "compute"
            and (
                image.get("Config", {}).get("Entrypoint")
                != ["python", "-m", "advance_screening.compute_bootstrap"]
                or image.get("Config", {}).get("Cmd")
                != (["serve-native"] if native is not None else ["serve"])
            )
        ):
            raise ValueError("ASC_INSTALL_COMPUTE_IMAGE_UNCONFIRMED")
        images[role] = identifier
    with operation(docker, daemon_id, root):
        docker.wait_idle()

        def enroll_identity(bootstrap: Any = None, *, existing: bool = False) -> None:
            agent = identities.run(
                {
                    "owner": "advance-screening",
                    "schema_version": 1,
                    "plan": plan.public(),
                    "role": "compute",
                    **({"action": "existing-agent"} if existing else {}),
                    **(
                        {"action": "import-bootstrap", "bootstrap": bootstrap}
                        if bootstrap is not None
                        else {}
                    ),
                },
                docker,
                daemon_id,
                root,
            )
            if agent.get("identity_ready") is not True:
                raise ValueError("ASC_INSTALL_COMPUTE_IDENTITY_NOT_READY")

        if "bootstrap_channel" not in value:
            enroll_identity(value.get("bootstrap"))
        selection = {
            "owner": "advance-screening",
            "schema_version": 1,
            "plan": plan.public(),
            "native": native,
            "images": images,
            "daemon_id": daemon_id,
        }
        if container is not None:
            selection["container"] = container
        generation = hashlib.sha256(encode(selection)).hexdigest()
        context = reserve_root(
            root / "compute-preparation" / generation,
            "installer-control",
            plan.installation_id,
        )
        preserve(context / "selection.json", selection)
        compute = docker.peer(plan.compute.project)
        compute.wait_idle()
        source, _ = stage(
            compute,
            images["installer"],
            "spire-compute-plan",
            {"plan.json": encode(parameters(plan))},
        )
        if native is not None:
            stage(
                compute,
                images["installer"],
                "native-plan",
                {"native-plan.json": encode(native)},
            )
        target = compute.volume("compute-state")
        compute.task(
            image_id=images["installer"],
            module=MATERIAL,
            arguments=["initialize", "--root", ROOT, "--role", "compute-state"],
            volumes=[(target, "compute-state", ROOT, False)],
            initialize_root=True,
        )

        def confirm() -> None:
            docker.require_idle()
            compute.require_idle()
            compute.require_owned("volume", source, "spire-compute-plan")
            compute.require_owned("volume", target, "compute-state")
            if (
                object_value(json.loads((context / "selection.json").read_bytes()))
                != selection
            ):
                raise ValueError("ASC_INSTALL_COMPUTE_SELECTION_CHANGED")

        for check in (False, True):

            def enroll(check: bool = check) -> dict[str, Any]:
                compute.task(
                    image_id=images["installer"],
                    module="advance_screening.installation_spire",
                    arguments=[
                        "--plan",
                        "/var/lib/aelev-spire-plan/plan.json",
                        "--root",
                        ROOT,
                        "--role",
                        "compute",
                        *(["--check"] if check else []),
                    ],
                    volumes=[
                        (
                            source,
                            "spire-compute-plan",
                            "/var/lib/aelev-spire-plan",
                            True,
                        ),
                        (target, "compute-state", ROOT, check),
                    ],
                )
                return {}

            observe(compute, "compute-enrollment", enroll, confirm)

        def native_scope() -> dict[str, Any]:
            compute.task(
                image_id=images["compute"],
                module="advance_screening.installation_native",
                arguments=["--stdin", "--root", ROOT],
                payload=encode(native),
                volumes=[(target, "compute-state", ROOT, False)],
            )
            return {}

        if native is not None:
            observe(compute, "compute-native-plan", native_scope, confirm)
        compute.network("access", internal=False, subnet=plan.compute.access_subnet)

        def weights() -> dict[str, Any]:
            compute.task(
                image_id=images["compute"],
                module="advance_screening.compute_bootstrap",
                arguments=(
                    ["prepare-native", "--root", ROOT]
                    if native is not None
                    else ["prepare", "--root", ROOT, "--selection-stdin"]
                ),
                network_role="access",
                volumes=[(target, "compute-state", ROOT, False)],
                payload=encode(container) if container is not None else None,
                gpu_id=(
                    (container["devices"] or [None])[0]
                    if container is not None
                    else None
                ),
            )
            return {}

        observe(compute, "compute-canonical-weights", weights, confirm)
        bootstrap = value.get("bootstrap")
        if "bootstrap_channel" in value:
            from .installation_bootstrap_https import fetch

            repeated = False
            if (
                docker.inspect("volume", plan.agent_project("compute") + "_installer")
                is not None
            ):
                try:
                    enroll_identity(existing=True)
                    repeated = True
                except ValueError as error:
                    if str(error) != "ASC_INSTALL_SPIRE_INSTALL_INITIAL_PLAN_REQUIRED":
                        raise
            if not repeated:
                prepare_registration(parameters(plan), context / "registration")
                request = object_value(
                    json.loads(
                        (context / "registration/compute/request.json").read_bytes()
                    )
                )
                bootstrap = fetch(
                    object_value(value["bootstrap_channel"]),
                    plan.installation_id,
                    request,
                )
                # Request the native token only after image/weight preparation.
                enroll_identity(bootstrap)
        compute.spire_resource(plan.agent_project("compute"), "svid")
        recipe = (
            configuration.compile_model(configuration.resolve(plan), plan, images)
            if native is not None
            else configuration.compile_model(
                configuration.resolve(plan, release), plan, images, release
            )
        )
        raw = encode(recipe)
        preserve(context / "compute.compose.json", recipe)
        confirm()
        started = (
            observe(
                compute,
                "compute-facade-start",
                lambda: runtime.start(compute, daemon_id, context, recipe, generation),
                confirm,
            )
            if start
            else {"runtime_started": False, "model_ready": False}
        )
        report = {
            "owner": "advance-screening",
            "schema_version": 1,
            "installation_id": plan.installation_id,
            "code": "ASC_INSTALL_COMPUTE_RUNTIME_STARTED_NATIVE_BINDING_REQUIRED",
            "compute_project": plan.compute.project,
            "state_volume": target,
            "native_plan": native,
            "images": images,
            "recipe_base64": base64.b64encode(raw).decode(),
            "recipe_sha256": hashlib.sha256(raw).hexdigest(),
            "generation": generation,
            "weights_prepared": True,
            "runtime_started": start,
            "model_ready": False,
            "runtime": started,
            "installation_ready": False,
            "queue_resumed": False,
        }
        if container is not None:
            report["code"] = (
                "ASC_INSTALL_COMPUTE_CONTAINER_STARTED_READINESS_REQUIRED"
                if start
                else "ASC_INSTALL_COMPUTE_CONTAINER_PREPARED_NOT_STARTED"
            )
            report["container_selection"] = container
        preserve(context / ("result.json" if start else "prepared.json"), report)
        return report
