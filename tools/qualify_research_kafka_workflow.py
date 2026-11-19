#!/usr/bin/env python3
"""Qualify six canonical Kafka provisioners through existing owner workflows.

Requires an empty disposable native Engine and private native evidence visible
at the same path to that Engine. No release admission, domain work, or RESUME.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import platform
import re
import secrets
import subprocess
import time
import uuid
from pathlib import Path
from typing import Any

import platform_workflow as workflow
from qualify_research_sql_workflow import OWNERS, envfile, envtext, manifest

OUT: Path
DRP: Path
INFRA: Path
ENGINE: str
BROKER_IMAGE: str
DOCKER_CONFIG: str
SCOPE: str
BEFORE: dict[str, set[str]] | None = None
PREFIX = "AELEV_INFRASTRUCTURE_KAFKA_"
DECLARATIONS = {
    "policy-management": "from policy_management.contracts import POLICY_PUBLISHED_TOPIC,LOCALIZATION_REQUEST_TOPIC,LOCALIZATION_RESULT_TOPIC;names=(POLICY_PUBLISHED_TOPIC,LOCALIZATION_REQUEST_TOPIC,LOCALIZATION_RESULT_TOPIC)",
    "discovery-scope": "from discovery_scope.topics import OWNED_TOPICS as names",
    "zone-ingestion": "from zone_ingestion.kafka_topics import OWNED_TOPICS as names",
    "base-screening": "from base_screening.kafka_topics import REQUIRED_TOPICS as names",
    "advance-screening": "from advance_screening.handoff import PUBLICATION_TOPICS as names",
    "deep-screening": "from deep_screening.topics import OWNED_TOPICS as names",
}


def save(path: Path, value: Any) -> None:
    write(path, json.dumps(value, indent=2) + "\n")


def write(path: Path, value: str) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.write_text(value)
    path.chmod(0o600)


def run(
    *args: str, check: bool = True, timeout: int = 180
) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
    with (OUT / "commands.private.jsonl").open("a") as stream:
        stream.write(
            json.dumps(
                {
                    "argv": args,
                    "exit_code": result.returncode,
                    "stdout": result.stdout,
                    "stderr": result.stderr,
                }
            )
            + "\n"
        )
    if check and result.returncode:
        raise RuntimeError("KAFKA_WORKFLOW_COMMAND_FAILED:" + str(result.returncode))
    return result


def docker(*args: str, **kwargs: Any) -> subprocess.CompletedProcess[str]:
    return run("docker", *args, **kwargs)


def inventory() -> dict[str, set[str]]:
    return {
        key: set(docker(*command).stdout.split())
        for key, command in {
            "containers": ("ps", "-aq", "--no-trunc"),
            "volumes": ("volume", "ls", "-q"),
            "networks": ("network", "ls", "-q", "--no-trunc"),
            "images": ("image", "ls", "-aq", "--no-trunc"),
        }.items()
    }


def network(name: str) -> str:
    docker("network", "create", "--label", "io.aelev.qualification=" + SCOPE, name)
    return json.loads(docker("network", "inspect", name).stdout)[0]["IPAM"]["Config"][
        0
    ]["Gateway"]


def issue(name: str, gateway: str | None = None) -> Path:
    root = OUT / "identities" / name
    root.mkdir(mode=0o700, parents=True)
    issuer = OUT / "issuer"
    run(
        "openssl",
        "req",
        "-new",
        "-newkey",
        "rsa:2048",
        "-nodes",
        "-subj",
        "/CN=" + name,
        "-keyout",
        str(root / "client.key"),
        "-out",
        str(root / "request.csr"),
    )
    extensions = "basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature,keyEncipherment\n"
    extensions += (
        "extendedKeyUsage="
        + ("serverAuth,clientAuth" if gateway else "clientAuth")
        + "\n"
    )
    extensions += (
        "subjectKeyIdentifier=hash\nauthorityKeyIdentifier=keyid:always,issuer\n"
    )
    if gateway:
        extensions += "subjectAltName=DNS:localhost,IP:127.0.0.1,IP:" + gateway + "\n"
    write(root / "extensions", extensions)
    run(
        "openssl",
        "x509",
        "-req",
        "-in",
        str(root / "request.csr"),
        "-CA",
        str(issuer / "ca.crt"),
        "-CAkey",
        str(issuer / "ca.key"),
        "-set_serial",
        str(secrets.randbits(120)),
        "-days",
        "2",
        "-extfile",
        str(root / "extensions"),
        "-out",
        str(root / "client.crt"),
    )
    write(root / "ca.crt", (issuer / "ca.crt").read_text())
    write(
        root / "identity.pem",
        (root / "client.key").read_text() + (root / "client.crt").read_text(),
    )
    write(
        root / "client.properties",
        "security.protocol=SSL\nssl.keystore.type=PEM\nssl.keystore.location=/run/client/identity.pem\nssl.truststore.type=PEM\nssl.truststore.location=/run/client/ca.crt\nssl.endpoint.identification.algorithm=HTTPS\nrequest.timeout.ms=5000\ndefault.api.timeout.ms=8000\n",
    )
    return root


class Builder:
    def __init__(
        self,
        name: str,
        roots: dict[str, Path],
        manifests: dict[str, Any],
        catalogs: dict[str, Any],
    ) -> None:
        self.name, self.roots = name, roots
        self.manifests, self.catalogs = manifests, catalogs
        self.configurations: dict[str, str] = {}
        self.preparations: dict[str, Any] = {}
        self.steps: list[dict[str, Any]] = []
        self.instances: list[dict[str, Any]] = []
        self.path = OUT / name
        self.path.mkdir(mode=0o700)

    def configuration(
        self,
        owner: str,
        role: str,
        recipes: list[str],
        values: dict[str, str],
        files: dict[str, tuple[Path, int]],
    ) -> tuple[str, str]:
        name = role.split("/", 1)[1].removesuffix("-topic-provisioner")
        workspace = OUT / "workspaces" / name
        environment = self.path / "inputs" / name / "environment"
        write(environment, envtext(values))
        template = environment.with_name("template.json")
        save(
            template,
            {
                "recipes": [owner + "/" + recipe for recipe in recipes],
                "project_directory": str(workspace),
                "env_file": str(workspace / ".env"),
                "project": values[
                    (
                        PREFIX
                        if owner == "kafka"
                        else next(
                            k[: -len("COMPOSE_PROJECT")]
                            for k in values
                            if k.endswith("COMPOSE_PROJECT")
                        )
                    )
                    + "COMPOSE_PROJECT"
                ],
                "inputs": {
                    str(workspace / ".env"): workflow.preflight.sha(environment)
                },
                "configuration_sha256": None,
            },
        )
        reference = "config:" + name
        self.configurations[reference] = str(template)
        self.preparations[reference] = {
            "node": "node-local",
            "role": role,
            "environment_file": str(environment),
            "private_files": {
                destination: {
                    "source": str(source),
                    "sha256": workflow.preflight.sha(source),
                    "mode": mode,
                }
                for destination, (source, mode) in files.items()
            },
        }
        return reference, "sha256:" + workflow.preflight.sha(template)

    def task(
        self, role: str, image: str, reference: str, checksum: str, needs: list[str]
    ) -> str:
        identity = role.split("/", 1)[1]
        self.steps.append(
            {
                "id": identity,
                "action": "task",
                "node": "node-local",
                "role": role,
                "image": image,
                "configuration_ref": reference,
                "configuration_sha256": checksum,
                "needs": needs,
            }
        )
        return identity

    def compile(self) -> workflow.Plan:
        save(self.path / "binding.json", {"kind": "local"})
        file = self.path / "workflow.json"
        save(
            file,
            {
                "schema_version": 1,
                "mode": "qualification",
                "deployment_id": str(uuid.uuid4()),
                "bindings": {"operator:local": str(self.path / "binding.json")},
                "nodes": {
                    "node-local": {
                        "source_roots": {
                            name: str(root) for name, root in self.roots.items()
                        },
                        "artifact_root": str(OUT / "workspaces"),
                        "journal_root": str(OUT / "node-journals"),
                        "environment": {
                            "DOCKER_HOST": "unix:///run/docker.sock",
                            "DOCKER_CONFIG": DOCKER_CONFIG,
                        },
                    }
                },
                "configurations": self.configurations,
                "preparations": self.preparations,
                "steps": self.steps,
            },
        )
        context = workflow.Context(
            lock={"sources": []},
            inventory={
                "mode": "local",
                "nodes": [
                    {
                        "id": "node-local",
                        "platform": "linux/"
                        + {"aarch64": "arm64", "x86_64": "amd64"}[platform.machine()],
                        "executor": {"kind": "local", "reference": "operator:local"},
                    }
                ],
                "instances": self.instances,
            },
            roots=self.roots,
            manifests=self.manifests,
            catalogs=self.catalogs,
        )
        return workflow.compile_plan(context, file)


def model(plan: workflow.Plan, step: dict[str, Any]) -> dict[str, Any]:
    template = plan.templates[step["configuration_ref"]]
    command = [
        "docker",
        "compose",
        "--project-name",
        template["project"],
        "--project-directory",
        template["project_directory"],
        "--env-file",
        template["env_file"],
        "--profile",
        "*",
    ]
    command += [
        value
        for recipe in template["recipes"]
        for value in ("--file", str(plan.context.roots[step["source"]] / recipe))
    ]
    return json.loads(run(*command, "config", "--format", "json").stdout)


def cli_client(
    network_name: str, address: str, operator: Path, tool: str, *arguments: str
) -> None:
    docker(
        "run",
        "--rm",
        "--pull",
        "never",
        "--user",
        "0:0",
        "--network",
        network_name,
        "--label",
        "io.aelev.qualification=" + SCOPE,
        "--read-only",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges",
        "--mount",
        "type=bind,source=" + str(operator) + ",target=/run/client,readonly",
        "--entrypoint",
        "/opt/kafka/bin/" + tool,
        BROKER_IMAGE,
        "--bootstrap-server",
        address,
        "--command-config",
        "/run/client/client.properties",
        *arguments,
    )


def python_client(
    image: str,
    network_name: str,
    source: str,
    kind: str,
    address: str,
    code: str,
    *,
    operator: bool = False,
) -> Any:
    result = docker(
        "run",
        "--rm",
        "--pull",
        "never",
        "--network",
        network_name,
        "--label",
        "io.aelev.qualification=" + SCOPE,
        "--user",
        "0:0" if operator else "10001:10001",
        "--group-add",
        "0",
        "--read-only",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges",
        "--mount",
        "type=" + kind + ",source=" + source + ",target=/run/client,readonly",
        "--entrypoint",
        "python",
        image,
        "-c",
        "import json\nfrom confluent_kafka.admin import AdminClient\na=AdminClient({"
        "'bootstrap.servers':" + repr(address) + ",'security.protocol':'SSL',"
        "'ssl.ca.location':'/run/client/ca.crt','ssl.certificate.location':'/run/client/client.crt',"
        "'ssl.key.location':'/run/client/client.key','ssl.endpoint.identification.algorithm':'https',"
        "'socket.timeout.ms':5000,'request.timeout.ms':5000})\n" + code,
    )
    return json.loads(result.stdout)


def topic_state(image: str, network_name: str, operator: Path, address: str) -> Any:
    return python_client(
        image,
        network_name,
        str(operator),
        "bind",
        address,
        """
from confluent_kafka import TopicCollection
from confluent_kafka.admin import ConfigResource
names=sorted(n for n in a.list_topics(timeout=10).topics if not n.startswith('__'))
descriptions=a.describe_topics(TopicCollection(names),request_timeout=10)
out={}
for n in names:
    resource=ConfigResource(ConfigResource.Type.TOPIC,n)
    values=a.describe_configs([resource],request_timeout=10)[resource].result(timeout=15)
    out[n]={'topic_id':str(descriptions[n].result(timeout=15).topic_id),
            'config':{k:values[k].value for k in ['cleanup.policy','retention.ms','retention.bytes','max.message.bytes','min.insync.replicas']}}
print(json.dumps(out))
""",
        operator=True,
    )


def main(images: dict[str, str]) -> dict[str, Any]:
    global BEFORE
    assert docker("info", "--format", "{{.ID}}").stdout.strip() == ENGINE
    BEFORE = inventory()
    assert (
        not BEFORE["containers"] and not BEFORE["volumes"]
    ), "EMPTY_DISPOSABLE_ENGINE_REQUIRED"
    roots = {"infrastructure": INFRA, "research-platform": DRP}
    manifests = {name: manifest(root) for name, root in roots.items()}
    catalogs = {
        name: json.loads((root / "deployment-catalog.json").read_text())
        for name, root in roots.items()
    }
    save(OUT / "baseline.json", {key: sorted(value) for key, value in BEFORE.items()})
    expected_arch = {"aarch64": "arm64", "x86_64": "amd64"}[platform.machine()]
    declarations = {}
    for image in [BROKER_IMAGE, *images.values()]:
        data = json.loads(docker("image", "inspect", image).stdout)[0]
        assert data["Os"] == "linux" and data["Architecture"] == expected_arch
        if image != BROKER_IMAGE:
            assert data["Config"]["User"].split(":", 1)[0] == "10001"
    for owner, group, _ in OWNERS:
        package = owner.replace("-", "_")
        code = (
            "import hashlib,json\nfrom pathlib import Path\n"
            + DECLARATIONS[owner]
            + "\n"
        )
        code += (
            "r=Path('/opt/aelev/src/"
            + package
            + "')\nprint(json.dumps({'topics':sorted(names),'files':{str(p.relative_to(r)):hashlib.sha256(p.read_bytes()).hexdigest() for p in r.rglob('*.py')}}))"
        )
        observation = json.loads(
            docker(
                "run",
                "--rm",
                "--pull",
                "never",
                "--network",
                "none",
                "--label",
                "io.aelev.qualification=" + SCOPE,
                "--entrypoint",
                "python",
                images[owner],
                "-c",
                code,
            ).stdout
        )
        source = DRP / "services" / group / owner / "src" / package
        assert observation["files"] == {
            str(p.relative_to(source)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in source.rglob("*.py")
        }, "OWNER_IMAGE_SOURCE_DRIFT"
        declarations[owner] = observation["topics"]
    save(OUT / "owner-declarations.json", declarations)
    route_network = SCOPE + "-route"
    gateway = network(route_network)
    address = gateway + ":19092"
    client_network = SCOPE + "-operator"
    network(client_network)
    issuer = OUT / "issuer"
    issuer.mkdir(mode=0o700)
    run(
        "openssl",
        "req",
        "-x509",
        "-newkey",
        "rsa:2048",
        "-nodes",
        "-days",
        "2",
        "-subj",
        "/CN=owner-kafka-test-issuer",
        "-keyout",
        str(issuer / "ca.key"),
        "-out",
        str(issuer / "ca.crt"),
        "-addext",
        "basicConstraints=critical,CA:TRUE",
        "-addext",
        "keyUsage=critical,keyCertSign,cRLSign",
    )
    broker, operator = issue("broker", gateway), issue("operator")
    values = envfile(INFRA / "kafka/.env.example")
    values.update(
        {
            PREFIX + "COMPOSE_PROJECT": SCOPE,
            PREFIX + "IMAGE": BROKER_IMAGE,
            PREFIX + "NETWORK": SCOPE,
            PREFIX + "DATA_VOLUME": SCOPE + "-data",
            PREFIX + "DATA_VOLUME_EXTERNAL": "false",
            PREFIX + "BIND": gateway,
            PREFIX + "PORT": "19092",
            PREFIX + "ADVERTISED_LISTENERS": "CLIENT://" + address,
            PREFIX
            + "CLUSTER_ID": base64.urlsafe_b64encode(uuid.uuid4().bytes)
            .rstrip(b"=")
            .decode(),
            PREFIX + "TLS_SECRET_ROOT": "./secrets/broker",
            PREFIX + "TLS_SECRET_GID": "0",
            PREFIX + "TLS_SUPER_USERS": "User:CN=broker;User:CN=operator",
        }
    )
    builder = Builder("broker", roots, manifests, catalogs)
    reference, checksum = builder.configuration(
        "kafka",
        "platform-infrastructure/kafka",
        ["compose.yml", "compose.network.yml"],
        values,
        {
            "secrets/broker/broker.pem": (broker / "identity.pem", 0o640),
            "secrets/broker/client-ca.crt": (broker / "ca.crt", 0o640),
        },
    )
    builder.instances.append(
        {
            "id": "broker",
            "node": "node-local",
            "role": "platform-infrastructure/kafka",
            "image": BROKER_IMAGE,
            "configuration_ref": reference,
            "configuration_sha256": checksum,
        }
    )
    builder.steps.append(
        {"id": "broker", "action": "start", "instance": "broker", "needs": []}
    )
    broker_plan = builder.compile()
    workflow.run_plan(broker_plan, builder.path / "state", prepare_only=True)
    save(
        builder.path / "apply.json",
        workflow.run_plan(broker_plan, builder.path / "state"),
    )
    identifier = docker(
        "ps", "-q", "--filter", "label=com.docker.compose.project=" + SCOPE
    ).stdout.strip()
    assert identifier
    deadline = time.monotonic() + 90
    while True:
        state = json.loads(
            docker("inspect", "--format", "{{json .State}}", identifier).stdout
        )
        assert state["Running"], "BROKER_NOT_RUNNING"
        if state.get("Health", {}).get("Status") == "healthy":
            break
        assert time.monotonic() < deadline, "BROKER_HEALTH_TIMEOUT"
        time.sleep(1)
    print(json.dumps({"stage": "BROKER_READY"}), flush=True)
    owner_builder = Builder("owners", roots, manifests, catalogs)
    identities = {}
    for owner, group, prefix in OWNERS:
        admin, runtime = issue(owner + "-admin"), issue(owner + "-runtime")
        identities[owner] = (admin, runtime)
        for principal, permissions in [
            (owner + "-admin", ["Create", "Describe", "DescribeConfigs"]),
            (owner + "-runtime", ["Read", "Write", "Describe", "DescribeConfigs"]),
        ]:
            arguments = ["--add", "--allow-principal", "User:CN=" + principal]
            for operation in permissions:
                arguments += ["--operation", operation]
            for topic in declarations[owner]:
                arguments += ["--topic", topic]
            cli_client(client_network, address, operator, "kafka-acls.sh", *arguments)
        ownerpath = "services/" + group + "/" + owner
        values = envfile(DRP / ownerpath / ".env.example")
        op = "AELEV_" + prefix + "_"
        own_network = SCOPE + "-" + owner + "-client"
        network(own_network)
        values.update(
            {
                op + "COMPOSE_PROJECT": SCOPE + "-" + owner,
                op + "IMAGE": images[owner],
                op + "TOPIC_PROVISIONER_IMAGE": images[owner],
                op + "ENVIRONMENT": "production",
                op + "SECRET_GID": "0",
                op + "TELEMETRY_SECRET_GID": "0",
                op + "KAFKA_SECURITY_PROTOCOL": "SSL",
                op + "KAFKA_BOOTSTRAP_SERVERS": address,
                op + "KAFKA_NETWORK": own_network,
                op + "KAFKA_NETWORK_EXTERNAL": "true",
                op + "KAFKA_ADMIN_SECRET_ROOT": "./secrets/kafka-admin",
                op + "KAFKA_SECRET_ROOT": "./secrets/kafka",
                op + "TELEMETRY_SECRET_ROOT": "./secrets/telemetry",
                op + "EXISTING_NETWORKS_EXTERNAL": "false",
                op + "EXISTING_VOLUMES_EXTERNAL": "false",
            }
        )
        files = {
            "secrets/"
            + purpose
            + "/"
            + name: (identity / name, 0o600 if prefix == "PMS" else 0o640)
            for purpose, identity in [("kafka-admin", admin), ("kafka", runtime)]
            for name in ("ca.crt", "client.crt", "client.key")
        }
        if prefix in {"PMS", "BSS"}:
            telemetry = issue(owner + "-telemetry")
            for source_name, target_name in [
                ("ca.crt", "sender-ca.crt"),
                ("client.crt", "runtime.crt"),
                ("client.key", "runtime.key"),
            ]:
                files["secrets/telemetry/client/" + target_name] = (
                    telemetry / source_name,
                    0o640,
                )
        if prefix == "PMS":
            for suffix, name in [
                ("CA", "ca.crt"),
                ("CLIENT_CERT", "client.crt"),
                ("CLIENT_KEY", "client.key"),
            ]:
                values[op + "KAFKA_ADMIN_" + suffix + "_SOURCE"] = (
                    "./secrets/kafka-admin/" + name
                )
                values[op + "KAFKA_" + suffix + "_SOURCE"] = "./secrets/kafka/" + name
        recipes = ["compose.source.yml" if prefix == "ASC" else "compose.yml"]
        if prefix == "PMS":
            recipes.append("deployment/compose.kafka-network.yml")
        role = "discovery-research-platform/" + owner + "-topic-provisioner"
        reference, checksum = owner_builder.configuration(
            ownerpath, role, recipes, values, files
        )
        needs = []
        if prefix == "PMS":
            for purpose in ("admin", "runtime"):
                needs.append(
                    owner_builder.task(
                        "discovery-research-platform/policy-management-kafka-"
                        + purpose
                        + "-identity-preparer",
                        images[owner],
                        reference,
                        checksum,
                        [],
                    )
                )
        owner_builder.task(role, images[owner], reference, checksum, needs)
    plan = owner_builder.compile()
    save(
        owner_builder.path / "prepare.json",
        workflow.run_plan(plan, owner_builder.path / "state", prepare_only=True),
    )
    models = {}
    for step in plan.steps:
        rendered = model(plan, step)
        selected = rendered["services"][step["role"].split("/", 1)[1]]
        for mount in selected.get("volumes", []):
            if mount["type"] == "bind":
                assert Path(mount["source"]).exists(), "BIND_INPUT_MISSING"
        if step["role"].endswith("-topic-provisioner"):
            owner = step["role"].split("/", 1)[1].removesuffix("-topic-provisioner")
            models[owner] = rendered
    print(
        json.dumps({"stage": "OWNERS_PREPARED", "tasks": len(plan.steps)}), flush=True
    )
    save(
        owner_builder.path / "apply.json",
        workflow.run_plan(plan, owner_builder.path / "state"),
    )
    state = topic_state(images["policy-management"], client_network, operator, address)
    assert set(state) == {topic for topics in declarations.values() for topic in topics}
    receipts = {
        str(p): (workflow.preflight.sha(p), p.stat().st_mtime_ns)
        for p in (OUT / "node-journals").rglob("receipt.json")
    }
    save(OUT / "receipts-before-replay.json", receipts)
    save(
        owner_builder.path / "replay.json",
        workflow.run_plan(plan, owner_builder.path / "state"),
    )
    assert state == topic_state(
        images["policy-management"], client_network, operator, address
    ), "REPLAY_CHANGED_TOPICS"
    after_receipts = {
        str(p): (workflow.preflight.sha(p), p.stat().st_mtime_ns)
        for p in (OUT / "node-journals").rglob("receipt.json")
    }
    assert all(
        after_receipts.get(name) == value for name, value in receipts.items()
    ), "REPLAY_CHANGED_TARGET_RECEIPTS"
    fresh_observations = set(after_receipts) - set(receipts)
    for name in fresh_observations:
        receipt = json.loads(Path(name).read_text())
        assert receipt["owner_result"]["status"] in {
            "OWNER_CONFIGURATION_PREPARED",
            "OWNER_COMPOSE_PLANNED",
        }, "REPLAY_CREATED_NEW_EFFECT_RECEIPT"
    task_receipts = [
        name
        for name in receipts
        if json.loads(Path(name).read_text())["owner_result"]["status"]
        == "OWNER_TASK_COMPLETED"
    ]
    assert len(task_receipts) == len(plan.steps), "TASK_RECEIPT_COUNT_MISMATCH"
    save(OUT / "topics-after-replay.json", state)
    denials = []
    for owner, _, _ in OWNERS:
        rendered = models[owner]
        for purpose in ("admin", "runtime"):
            if owner == "policy-management":
                key = "policy-management-kafka-" + purpose + "-identity"
                source = rendered["volumes"][key]["name"]
                kind = "volume"
            else:
                source = str(
                    OUT
                    / "workspaces"
                    / owner
                    / "secrets"
                    / ("kafka-admin" if purpose == "admin" else "kafka")
                )
                kind = "bind"
            topic = "aelev.unowned." + owner + "." + purpose
            code = "from confluent_kafka import KafkaException\nfrom confluent_kafka.admin import NewTopic\n"
            code += (
                "try:\n a.create_topics([NewTopic("
                + repr(topic)
                + ",num_partitions=1,replication_factor=1)],request_timeout=8)["
                + repr(topic)
                + "].result(timeout=12)\n"
            )
            code += "except KafkaException as error:\n print(json.dumps({'code':error.args[0].code()}))\nelse:\n raise AssertionError('UNAUTHORIZED_TOPIC_CREATED')\n"
            outcome = python_client(
                images[owner],
                SCOPE + "-" + owner + "-client",
                source,
                kind,
                address,
                code,
            )
            assert outcome["code"] in {29, 31}, "AUTHORIZATION_DENIAL_NOT_CONFIRMED"
            denials.append({"owner": owner, "purpose": purpose, **outcome})
    assert state == topic_state(
        images["policy-management"], client_network, operator, address
    )
    observations = OUT / "workspace-observations"
    observations.mkdir()
    for reference in plan.workflow["preparations"]:
        workflow.configuration_call(plan, reference, "status", observations)
    altered = OUT / "workspaces/base-screening/.env"
    original = altered.read_bytes()
    altered.write_bytes(original + b"\n# deliberate qualification drift\n")
    try:
        step = next(
            step
            for step in plan.steps
            if step["role"].endswith("base-screening-topic-provisioner")
        )
        workflow.plan_owner_step(plan, step, observations)
    except workflow.WorkflowError as error:
        assert str(error) == "PLATFORM_WORKFLOW_PREPARATION_FAILED"
    else:
        raise AssertionError("WORKSPACE_DRIFT_NOT_REFUSED")
    finally:
        altered.write_bytes(original)
    return {
        "status": "PASS",
        "scope": SCOPE,
        "native_architecture": expected_arch,
        "source_release_admission_exercised": False,
        "platform_preflight_exercised": False,
        "full_platform_e2e_verified": False,
        "physical_distribution_verified": False,
        "inference_requested": False,
        "queue_resume_issued": False,
        "canonical_topic_provisioners": 6,
        "canonical_owner_tasks": len(plan.steps),
        "owner_private_workspaces": len(plan.workflow["preparations"]),
        "owner_image_sources_verified": 6,
        "topics": declarations,
        "topic_count": len(state),
        "topic_identity_and_config_unchanged_on_replay": True,
        "target_task_receipts_unchanged_on_replay": len(task_receipts),
        "all_prior_receipts_unchanged_on_replay": len(receipts),
        "new_read_only_receipts_on_replay": len(fresh_observations),
        "fresh_workspace_observations": len(plan.workflow["preparations"]),
        "configuration_drift_refused": True,
        "authorization_denials": denials,
        "independent_client_networks": 6,
        "broker_image": BROKER_IMAGE,
        "owner_images": images,
        "qualifier_sha256": workflow.preflight.sha(Path(__file__)),
        "infrastructure_catalog_sha256": workflow.preflight.sha(
            INFRA / "deployment-catalog.json"
        ),
        "research_catalog_sha256": workflow.preflight.sha(
            DRP / "deployment-catalog.json"
        ),
    }


def cleanup() -> bool:
    if BEFORE is None:
        return True
    assert docker("info", "--format", "{{.ID}}").stdout.strip() == ENGINE
    current = inventory()
    assert current["images"] == BEFORE["images"], "IMAGE_BASELINE_CHANGED"
    volumes: set[str] = set()
    removals: list[tuple[tuple[str, ...], str]] = []
    for kind, inspect, remove in [
        ("containers", ("inspect",), ("rm", "--force")),
        ("volumes", ("volume", "inspect"), ("volume", "rm")),
        ("networks", ("network", "inspect"), ("network", "rm")),
    ]:
        for name in sorted(current[kind] - BEFORE[kind]):
            row = json.loads(docker(*inspect, name).stdout)[0]
            labels = (
                row.get("Config", {}).get("Labels")
                if kind == "containers"
                else row.get("Labels")
            ) or {}
            project = labels.get("com.docker.compose.project", "")
            owned = (
                project == SCOPE
                or project.startswith(SCOPE + "-")
                or labels.get("io.aelev.qualification") == SCOPE
            )
            assert (
                owned or kind == "volumes" and name in volumes
            ), "FOREIGN_RESOURCE_PRESERVED"
            if kind == "containers":
                volumes.update(
                    mount["Name"]
                    for mount in row.get("Mounts", [])
                    if mount.get("Type") == "volume"
                )
            removals.append((remove, name))
    for remove, name in removals:
        docker(*remove, name)
    return inventory() == BEFORE


def cli() -> int:
    global OUT, DRP, INFRA, ENGINE, BROKER_IMAGE, DOCKER_CONFIG, SCOPE
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--infrastructure-source", type=Path, required=True)
    parser.add_argument("--client-images", type=Path, required=True)
    parser.add_argument("--broker-image", required=True)
    parser.add_argument("--expected-engine-id", required=True)
    parser.add_argument("--docker-config", type=Path, required=True)
    parser.add_argument("--evidence", type=Path, required=True)
    args = parser.parse_args()
    os.umask(0o077)
    assert (
        os.getuid() == 0 and platform.python_version() == "3.13.7"
    ), "PINNED_ROOT_OPERATOR_REQUIRED"
    DRP, INFRA, OUT = (
        args.root.resolve(),
        args.infrastructure_source.resolve(),
        args.evidence.resolve(),
    )
    assert DRP.is_dir() and INFRA.is_dir()
    assert not any(
        OUT.is_relative_to(root) or root.is_relative_to(OUT) for root in (DRP, INFRA)
    ), "EVIDENCE_OUTSIDE_SOURCES_REQUIRED"
    images = json.loads(args.client_images.read_text())
    assert set(images) == {owner for owner, _, _ in OWNERS}
    assert all(
        isinstance(image, str) and re.fullmatch(r"sha256:[a-f0-9]{64}", image)
        for image in [args.broker_image, *images.values()]
    )
    ENGINE, BROKER_IMAGE, DOCKER_CONFIG = (
        args.expected_engine_id,
        args.broker_image,
        str(args.docker_config.resolve()),
    )
    SCOPE = "drp-kafka-workflow-" + secrets.token_hex(4)
    OUT.mkdir(mode=0o700)
    report: dict[str, Any] = {
        "status": "FAIL",
        "scope": SCOPE,
        "source_release_admission_exercised": False,
        "full_platform_e2e_verified": False,
        "inference_requested": False,
        "queue_resume_issued": False,
    }
    started = time.monotonic()
    try:
        report = main(images)
    except BaseException as error:
        save(
            OUT / "failure.private.json",
            {"type": type(error).__name__, "reason": str(error)},
        )
    finally:
        try:
            report["baseline_preserved"] = cleanup()
            assert report["baseline_preserved"], "ENGINE_BASELINE_CHANGED"
        except BaseException as error:
            save(
                OUT / "cleanup-failure.private.json",
                {"type": type(error).__name__, "reason": str(error)},
            )
            report.update(status="FAIL", baseline_preserved=False)
        report["seconds"] = round(time.monotonic() - started, 3)
        save(OUT / "result.json", report)
    print(
        json.dumps(
            {
                key: report[key]
                for key in ("status", "scope", "seconds", "baseline_preserved")
            }
        ),
        flush=True,
    )
    return 0 if report["status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(cli())
