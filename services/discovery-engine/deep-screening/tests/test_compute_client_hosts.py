"""Daemon-free full-model checks; public fixture declarations are not runtime proof."""

import copy
import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
PROFILE = "deployment/compose.compute-client.hosts.yml"
CLIENTS = ("deep-screening-api", "deep-screening-worker")
DNS_VARIABLE = "AELEV_DSS_MODEL_DNS_NAME"
ADDRESS_VARIABLE = "AELEV_DSS_MODEL_NODE_ADDRESS"


@pytest.fixture
def environment(tmp_path: Path) -> dict[str, str]:
    # Never inherit credentials, operator env, Docker contexts or a reachable Engine.
    environment = {
        "PATH": os.defpath,
        "HOME": str(tmp_path),
        "DOCKER_CONFIG": str(tmp_path),
        "DOCKER_HOST": "unix://" + str(tmp_path / "unavailable.sock"),
    }
    for source in (
        ROOT / ".env.example",
        ROOT / "deployment/operator-network.env.example",
    ):
        if source.exists():
            for line in source.read_text().splitlines():
                if line and not line.startswith("#") and "=" in line:
                    key, value = line.split("=", 1)
                    environment[key] = value
    environment.update(
        AELEV_DSS_MODEL_CLIENT_SVID_VOLUME="model-test-control",
        AELEV_DSS_MODEL_CLIENT_IDENTITY_FILE=str(tmp_path / "identity.json"),
    )
    return environment


def _compose(
    environment: dict[str, str],
    *,
    networked: bool,
    hosts: bool,
    hosts_last: bool = True,
) -> subprocess.CompletedProcess[str]:
    candidates = (
        shutil.which("docker-compose"),
        "/Applications/Docker.app/Contents/Resources/cli-plugins/docker-compose",
        "/usr/libexec/docker/cli-plugins/docker-compose",
        "/usr/lib/docker/cli-plugins/docker-compose",
        "/usr/local/lib/docker/cli-plugins/docker-compose",
    )
    executable = next(
        (path for path in candidates if path and os.access(path, os.X_OK)), None
    )
    if executable is None:
        pytest.skip("standalone Docker Compose plugin is required; no daemon is used")
    recipes = ["compose.yml", "deployment/compose.compute-client.spire.yml"]
    if networked:
        recipes += [
            "deployment/compose.operator-network.yml",
            "deployment/compose.instance-resources.yml",
        ]
    if hosts:
        if hosts_last:
            recipes.append(PROFILE)
        else:
            recipes.insert(2, PROFILE)
    command = [
        executable,
        "--project-directory",
        str(ROOT),
        "--env-file",
        os.devnull,
    ]
    for recipe in recipes:
        command += ["-f", recipe]
    command += [
        "--profile",
        "*",
        "config",
        "--no-env-resolution",
        "--format",
        "json",
    ]
    return subprocess.run(
        command,
        cwd=ROOT,
        env=environment,
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )


def _model(result: subprocess.CompletedProcess[str]) -> dict[str, Any]:
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


@pytest.mark.parametrize("networked", [False, True])
def test_omitted_profile_keeps_full_model_bytes(
    environment: dict[str, str], networked: bool
) -> None:
    before = _compose(environment, networked=networked, hosts=False)
    _model(before)
    environment.update(
        {DNS_VARIABLE: "provider.node.example", ADDRESS_VARIABLE: "192.0.2.31"}
    )
    after = _compose(environment, networked=networked, hosts=False)
    _model(after)
    assert after.stdout == before.stdout


@pytest.mark.parametrize("networked", [False, True])
@pytest.mark.parametrize(
    ("hostname", "address"),
    [
        ("provider.node.example", "192.0.2.31"),
        ("other-provider.node.example", "198.51.100.74"),
        ("provider-v6.node.example", "2001:db8::31"),
    ],
)
def test_profile_changes_only_client_host_mapping(
    environment: dict[str, str], networked: bool, hostname: str, address: str
) -> None:
    # The endpoint and mapping name remain the TLS hostname, never the route IP.
    environment["AELEV_DSS_MODEL_ENDPOINT"] = f"https://{hostname}:18496"
    environment.update({DNS_VARIABLE: hostname, ADDRESS_VARIABLE: address})
    before = _model(_compose(environment, networked=networked, hosts=False))
    after = _model(_compose(environment, networked=networked, hosts=True))
    expected = copy.deepcopy(before)
    for name in CLIENTS:
        service = expected["services"][name]
        assert not service.get("extra_hosts")
        # Compose's config JSON preserves the short-form list here.
        service["extra_hosts"] = [f"{hostname}={address}"]
    assert after == expected


@pytest.mark.parametrize(
    ("missing", "empty"),
    [
        (DNS_VARIABLE, False),
        (ADDRESS_VARIABLE, False),
        (DNS_VARIABLE, True),
        (ADDRESS_VARIABLE, True),
    ],
)
def test_selected_profile_rejects_missing_or_empty_input(
    environment: dict[str, str], missing: str, empty: bool
) -> None:
    environment.update(
        {DNS_VARIABLE: "provider.node.example", ADDRESS_VARIABLE: "192.0.2.31"}
    )
    if empty:
        environment[missing] = ""
    else:
        del environment[missing]
    result = _compose(environment, networked=True, hosts=True)
    assert result.returncode != 0
    assert missing in result.stderr
    assert not result.stdout


def test_operator_reset_requires_hosts_profile_last(
    environment: dict[str, str],
) -> None:
    environment.update(
        {DNS_VARIABLE: "provider.node.example", ADDRESS_VARIABLE: "192.0.2.31"}
    )
    ordered = _model(_compose(environment, networked=True, hosts=True))
    reset = _model(_compose(environment, networked=True, hosts=True, hosts_last=False))
    # The older operator profile intentionally resets API host overrides.
    expected = copy.deepcopy(ordered)
    del expected["services"]["deep-screening-api"]["extra_hosts"]
    assert reset == expected
