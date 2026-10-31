"""Compile shipped recipes into owned Docker volumes, never host secret mounts."""

from __future__ import annotations

import copy
import json
import re
from typing import Any, cast
from urllib.parse import urlsplit

from .dashboard_publisher import grafana_scope
from .installation_bindings import ExistingBindings
from .installation_inventory import ROLES
from .installation_plan import Plan

PREFIX = "AELEV_ASC_"
SLOTS = "/installation/slots/"
MOUNTS = {
    "/run/secrets/database": ("database", "/run/secrets/database"),
    "/run/secrets/identity/ca.crt": ("identity", "/run/secrets/identity"),
    "/run/secrets/telemetry/client": (
        "telemetry-client",
        "/run/secrets/telemetry/client",
    ),
    "/run/secrets/telemetry/sender": (
        "telemetry-sender",
        "/run/secrets/telemetry/sender",
    ),
    "/run/secrets/kafka": ("kafka", "/run/secrets/kafka"),
    "/run/secrets/kafka-admin": ("kafka-admin", "/run/secrets/kafka-admin"),
    "/run/secrets/status": ("status", "/run/secrets/status"),
    "/run/secrets/status-admin": ("identity-admin", "/run/secrets/status-admin"),
    "/run/secrets/grafana": ("grafana", "/run/secrets/grafana"),
    "/run/secrets/egress": ("egress", "/run/secrets/egress"),
    "/run/egress-status": ("egress-status", "/run/egress-status"),
    "/run/sql-renewal": ("sql-renewal-status", "/run/sql-renewal"),
    "/run/telemetry-renewal": ("telemetry-renewal-status", "/run/telemetry-renewal"),
    "/run/model": ("model-release", "/run/model"),
    "/run/qwen": ("qwen-client", "/run/qwen"),
    "/etc/aelev": ("observation-configuration", "/etc/aelev"),
}
LOCAL_ONLY = {"/run/qwen-socket", "/run/training/requests", "/run/training/results"}
LOCAL_STATUS_GATEWAY_ALIASES = {"host.docker.internal", "keycloak"}


def _extra_host_routes(value: object) -> dict[str, str]:
    """Normalize the Compose representations accepted for ``extra_hosts``."""
    if isinstance(value, dict):
        return {
            str(alias): str(target)
            for alias, target in cast(dict[object, object], value).items()
        }
    if isinstance(value, list):
        routes: dict[str, str] = {}
        for item in cast(list[object], value):
            if not isinstance(item, str):
                return {}
            separator = "=" if "=" in item else ":"
            alias, found, target = item.partition(separator)
            if not found or not alias or not target:
                return {}
            routes[alias] = target
        return routes
    return {}


def _status_identity_url(plan: Plan) -> str:
    """Use the local Identity ingress without changing internal API/JWKS routing."""
    operator = urlsplit(plan.identity.operator_url)
    public = urlsplit(plan.identity.public_url)
    if plan.environment == "local" and operator.hostname == "keycloak":
        port = public.port or 443
        return f"https://keycloak:{port}"
    return plan.identity.operator_url


def environment(
    plan: Plan,
    *,
    release_digest: str = "UNCONFIGURED",
    existing: ExistingBindings | None = None,
) -> dict[str, str]:
    """Derive the public Compose input; no administrator/password value is accepted."""
    if (
        release_digest != "UNCONFIGURED"
        and re.fullmatch(r"sha256:[a-f0-9]{64}", release_digest) is None
    ):
        raise ValueError("ASC_INSTALL_RELEASE_DIGEST_INVALID")
    suffix = plan.installation_id.replace("-", "")
    client = "advance-screening-" + suffix
    api = urlsplit(plan.control.api_url)
    ui = urlsplit(plan.control.ui_url)
    values = {
        "COMPOSE_PROJECT": plan.control.project,
        "EXISTING_VOLUMES_EXTERNAL": "true",
        "MODE": "SERVICE",
        "ENVIRONMENT": plan.environment,
        "LOG_LEVEL": "INFO",
        "IMAGE": plan.images.runtime,
        # The distributed plan requires a real HTTPS compute origin. Native
        # unix/Desktop compatibility is the base recipe, never a TLS fallback.
        "COMPUTE_CONNECTION_PROFILE": "remote",
        "STATUS_IMAGE": plan.images.runtime,
        "TOPIC_PROVISIONER_IMAGE": plan.images.runtime,
        "UI_IMAGE": plan.images.ui,
        "HTTP_PORT": str(api.port or (443 if api.scheme == "https" else 80)),
        "UI_PUBLIC_PORT": str(ui.port or (443 if ui.scheme == "https" else 80)),
        "DATA_NETWORK": plan.control.project + "_access",
        "IDENTITY_NETWORK": plan.control.project + "_access",
        "KAFKA_NETWORK": plan.control.project + "_access",
        "EGRESS_NETWORK": plan.control.project + "_access",
        "KAFKA_BOOTSTRAP_SERVERS": ",".join(
            ("[" + address.host + "]" if ":" in address.host else address.host)
            + ":"
            + str(address.port)
            for address in plan.kafka.addresses
        ),
        "KAFKA_SECURITY_PROTOCOL": plan.kafka.protocol,
        "KAFKA_TOPIC_PARTITIONS": str(plan.kafka.partitions),
        "KAFKA_TOPIC_REPLICATION_FACTOR": str(plan.kafka.replicas),
        "KAFKA_TOPIC_MIN_INSYNC_REPLICAS": str(plan.kafka.minimum_in_sync),
        "KAFKA_TOPIC_MAX_MESSAGE_BYTES": "1048576",
        "DELIVERY_RETRY_SECONDS": "300",
        "MODEL_DIGEST": release_digest,
        "MODEL_FILE": "/run/model/qwen-review.json",
        "LORA_VALIDATION_CONFIRMED": "false",
        "SECRET_GID": "10001",
        "PRESENTATION_UI_PROVISION_UID": "10001",
        "OIDC_ISSUER": plan.identity.public_url + "/realms/" + plan.identity.realm,
        "OIDC_JWKS_URL": plan.identity.operator_url
        + "/realms/"
        + plan.identity.realm
        + "/protocol/openid-connect/certs",
        "OIDC_AUDIENCE": "advance-screening",
        "OIDC_CLIENT_ID": client + "-swagger",
        "UI_OIDC_CLIENT_ID": client + "-ui",
        "UI_IDENTITY_URL": plan.identity.public_url,
        "UI_IDENTITY_REALM": plan.identity.realm,
        "UI_IDENTITY_ORIGIN": plan.identity.public_url,
        "PLATFORM_UI_ORIGIN": plan.observability.platform_url,
        "OIDC_ADMIN_URL": plan.identity.operator_url,
        "OPERATOR_USER": plan.identity.operator_username,
        "PRESENTATION_UI_URL": plan.observability.platform_url,
        "PRESENTATION_UI_IDENTITY_URL": _status_identity_url(plan),
        "PRESENTATION_UI_REALM": plan.identity.realm,
        "PRESENTATION_UI_CLIENT_ID": client + "-status",
        "PRESENTATION_UI_AUDIENCE": plan.observability.platform_audience,
        "PRESENTATION_UI_MODULE_ID": plan.installation_id,
        "PRESENTATION_UI_INTERVAL_SECONDS": "30",
        "PRESENTATION_UI_TIMEOUT_SECONDS": "5",
        "PRESENTATION_UI_DESCRIPTION_REVISION": "8",
        "PRESENTATION_UI_PUBLIC_URL": plan.control.ui_url,
        "PRESENTATION_UI_SWAGGER_URL": plan.control.api_url + "/docs",
        "GRAFANA_URL": plan.observability.grafana_url,
        "GRAFANA_FOLDER_UID": grafana_scope(plan.installation_id)[0],
        "GRAFANA_INSTALLATION_ID": plan.installation_id,
        "GRAFANA_SECRET_GID": "10001",
        "EGRESS_GATEWAY_URL": plan.gateway_url,
        "TELEMETRY_SENDER_IMAGE": plan.images.sender,
        "TELEMETRY_MEMORY_LIMIT": "384m",
        # Used only to interpolate the original recipe. The compiled model drops
        # IPAM entirely and refers to separately verified owned bridge networks.
        "TELEMETRY_SUBNET": "10.254.250.0/24",
        "TELEMETRY_UPLINK_SUBNET": "10.254.251.0/24",
        "OTLP_HTTP_ENDPOINT": "https://advance-screening-telemetry-sender:4318",
    }
    for key, role in {
        "DATABASE_SECRET_ROOT": "database",
        "KAFKA_SECRET_ROOT": "kafka",
        "KAFKA_ADMIN_SECRET_ROOT": "kafka-admin",
        "MODEL_ROOT": "model-release",
        "TRAINING_REQUEST_SOURCE": "unused-learning-requests",
        "TRAINING_RESULT_SOURCE": "unused-learning-results",
        "PRESENTATION_UI_SECRET_ROOT": "status",
        "PRESENTATION_UI_ADMIN_ROOT": "identity-admin",
        "GRAFANA_SECRET_ROOT": "grafana",
        "QWEN_CLIENT_ROOT": "qwen-client",
        "QWEN_SOCKET_ROOT": "unused-qwen-socket",
        "EGRESS_SECRET_ROOT": "egress",
        "EGRESS_STATUS_ROOT": "egress-status",
        "SQL_RENEWAL_STATUS_ROOT": "sql-renewal-status",
        "TELEMETRY_RENEWAL_STATUS_ROOT": "telemetry-renewal-status",
        "TELEMETRY_SECRET_ROOT": "telemetry",
    }.items():
        values[key] = SLOTS + role
    values["OIDC_CA_SOURCE"] = SLOTS + "identity/ca.crt"
    if any(any(char in value for char in "\r\n\x00$") for value in values.values()):
        raise ValueError("ASC_INSTALL_COMPOSE_VALUE_INVALID")
    result = {PREFIX + key: value for key, value in values.items()}
    if existing is not None:
        overrides = existing.overrides(plan)
        if release_digest not in {"UNCONFIGURED", overrides[PREFIX + "MODEL_DIGEST"]}:
            raise ValueError("ASC_INSTALL_EXISTING_MODEL_CHANGED")
        result.update(overrides)
    if any(any(char in value for char in "\r\n\x00$") for value in result.values()):
        raise ValueError("ASC_INSTALL_COMPOSE_VALUE_INVALID")
    return result


def control_model(
    resolved: dict[str, Any], plan: Plan, routes: dict[str, str]
) -> dict[str, Any]:
    """Remove every host bind and build source from the verified shipped recipe."""
    if set(routes) != set(plan.host_gateway_aliases):
        raise ValueError("ASC_INSTALL_ROUTING_SCOPE_MISMATCH")
    model = copy.deepcopy(resolved)
    for key in list(model):
        if key.startswith("x-"):
            del model[key]
    if set(model) - {"name", "services", "volumes", "networks"}:
        raise ValueError("ASC_INSTALL_COMPOSE_UNKNOWN_SECTION")
    model["name"] = plan.control.project
    model["volumes"] = {}
    model["networks"] = {
        "advance-screening-access": {
            "name": plan.control.project + "_access",
            "external": True,
        },
        "advance-screening-telemetry": {
            "name": plan.control.project + "_telemetry",
            "external": True,
        },
    }

    def mount(role: str, target: str, readonly: bool) -> dict[str, Any]:
        logical = "advance-screening-" + role
        model["volumes"][logical] = {
            "name": (
                plan.agent_project("control") + "_svid"
                if role == "spire-control-svid"
                else plan.control.project + "_" + role
            ),
            "external": True,
        }
        item: dict[str, Any] = {
            "type": "volume",
            "source": logical,
            "target": target,
            "read_only": readonly,
        }
        if role == "qwen-client":
            # installation_spire and the compatible enrollment producer both
            # publish under qwen/, not at the control-client volume root.
            item["volume"] = {"subpath": "qwen"}
        return item

    for name, service in model["services"].items():
        if not name.startswith("advance-screening-"):
            raise ValueError("ASC_INSTALL_COMPOSE_FOREIGN_SERVICE")
        if name == "advance-screening-telemetry-data-init":
            service["read_only"] = True
        if (
            service.get("privileged")
            or service.get("network_mode") not in {None, "none"}
            or not service.get("read_only")
        ):
            raise ValueError("ASC_INSTALL_COMPOSE_SECURITY_CHANGED")
        service.pop("build", None)
        service["labels"] = {
            "io.aelev.owner": "advance-screening",
            "io.aelev.installation": plan.installation_id,
            "io.aelev.project": plan.control.project,
            "io.aelev.role": name,
        }
        if name in {"advance-screening-" + role for role in ROLES}:
            service["restart"] = "no"
        service_routes = dict(routes)
        if name in {
            "advance-screening-status-publisher",
            "advance-screening-status-provision",
        } and plan.environment == "local":
            endpoint_hosts = {
                urlsplit(plan.observability.platform_url).hostname,
                urlsplit(_status_identity_url(plan)).hostname,
            }
            required = LOCAL_STATUS_GATEWAY_ALIASES.intersection(endpoint_hosts)
            if required:
                declared = _extra_host_routes(service.get("extra_hosts"))
                if any(declared.get(alias) != "host-gateway" for alias in required):
                    raise ValueError("ASC_INSTALL_LOCAL_STATUS_ROUTE_CHANGED")
                if any(
                    service_routes.get(alias, "host-gateway") != "host-gateway"
                    for alias in required
                ):
                    raise ValueError("ASC_INSTALL_LOCAL_STATUS_ROUTE_CHANGED")
                service_routes.update(
                    {alias: "host-gateway" for alias in sorted(required)}
                )
        if (
            name == "advance-screening-telemetry-sender"
            and plan.environment == "local"
            and urlsplit(plan.observability.delivery_url).hostname == "delivery"
        ):
            # This route is explicitly owned by the shipped local sender, not
            # guessed from another container's addresses or inherited globally.
            declared = _extra_host_routes(service.get("extra_hosts"))
            if declared != {"delivery": "host-gateway"}:
                raise ValueError("ASC_INSTALL_LOCAL_DELIVERY_ROUTE_CHANGED")
            if service_routes.get("delivery", "host-gateway") != "host-gateway":
                raise ValueError("ASC_INSTALL_LOCAL_DELIVERY_ROUTE_CHANGED")
            service_routes["delivery"] = "host-gateway"
        service.pop("extra_hosts", None)
        if service_routes:
            service["extra_hosts"] = service_routes
        mounts: list[dict[str, Any]] = []
        for item in service.get("volumes", []):
            target = item["target"]
            if target in LOCAL_ONLY:
                continue
            if item["type"] == "bind":
                if target not in MOUNTS:
                    raise ValueError("ASC_INSTALL_COMPOSE_UNKNOWN_HOST_MOUNT")
                role, target = MOUNTS[target]
            elif item["type"] == "volume" and target in {
                "/var/lib/aelev-status",
                "/var/lib/delivery",
                "/journal",
            }:
                role = (
                    "status-data"
                    if target == "/var/lib/aelev-status"
                    else "telemetry-data"
                )
            else:
                raise ValueError("ASC_INSTALL_COMPOSE_UNKNOWN_MOUNT")
            mounts.append(mount(role, target, item.get("read_only", False)))
        if name == "advance-screening-ui":
            mounts += [
                mount("ui-nginx", "/etc/nginx/conf.d", True),
                mount("ui-public", "/run/aelev-ui", True),
            ]
            if any(
                value.startswith("https://")
                for value in (plan.control.ui_url, plan.control.api_url)
            ):
                mounts.append(mount("frontend-tls", "/run/secrets/frontend", True))
        if name in {"advance-screening-worker", "advance-screening-trainer"}:
            mounts.append(mount("spire-control-svid", "/run/qwen/svid", True))
        if name == "advance-screening-dashboard-publisher":
            mounts.append(mount("observation-configuration", "/etc/aelev", True))
            service["environment"][
                "AELEV_ASC_GRAFANA_DASHBOARD_FILE"
            ] = "/etc/aelev/dashboard.json"
            service["environment"][
                "AELEV_ASC_GRAFANA_INSTALLATION_ID"
            ] = plan.installation_id
        service["volumes"] = mounts
        access: set[str] = set()
        private: set[str] = set()
        networks = service.get("networks", {})
        for network, settings in networks.items():
            aliases: list[str] = settings.get("aliases", []) if settings else []
            (private if network == "advance-screening-telemetry" else access).update(
                aliases
            )
        if "network_mode" not in service:
            service["networks"] = {
                "advance-screening-access": {"aliases": sorted(access)}
            }
            if "advance-screening-telemetry" in networks:
                service["networks"]["advance-screening-telemetry"] = {
                    "aliases": sorted(private)
                }
        service["group_add"] = ["10001"]
    api = model["services"]["advance-screening-api"]
    ui = model["services"]["advance-screening-ui"]
    api.pop("ports", None)
    ui["ports"] = []
    for address, service, target in (
        (
            plan.control.ui_url,
            ui,
            8443 if plan.control.ui_url.startswith("https://") else 8080,
        ),
        (
            plan.control.api_url,
            ui if plan.control.api_url.startswith("https://") else api,
            8444 if plan.control.api_url.startswith("https://") else 8080,
        ),
    ):
        parsed = urlsplit(address)
        service.setdefault("ports", []).append(
            {
                "target": target,
                "published": str(
                    parsed.port or (443 if parsed.scheme == "https" else 80)
                ),
                "host_ip": plan.control.bind_address,
                "protocol": "tcp",
            }
        )
    return model


def frontend(plan: Plan, configured_template: str) -> str:
    """Keep the internal health listener; expose HTTPS, never raw production API."""
    marker = "listen 8080;"
    if configured_template.count(marker) != 1:
        raise ValueError("ASC_INSTALL_UI_TEMPLATE_CHANGED")
    result = configured_template
    if plan.control.ui_url.startswith("https://"):
        result += "\n" + configured_template.replace(
            marker,
            (
                "listen 8443 ssl;\n"
                "    ssl_protocols TLSv1.2 TLSv1.3;\n"
                "    ssl_certificate /run/secrets/frontend/ui.crt;\n"
                "    ssl_certificate_key /run/secrets/frontend/ui.key;"
            ),
        )
    if plan.control.api_url.startswith("https://"):
        result += """
server {
    listen 8444 ssl;
    ssl_protocols TLSv1.2 TLSv1.3;
    ssl_certificate /run/secrets/frontend/api.crt;
    ssl_certificate_key /run/secrets/frontend/api.key;
    resolver 127.0.0.11 ipv6=off valid=10s;
    location = /metrics { return 404; }
    location / {
        set $owner http://advance-screening-api:8080;
        proxy_pass $owner;
        proxy_set_header Host $http_host;
        proxy_set_header X-Forwarded-Proto https;
        proxy_connect_timeout 2s;
        proxy_read_timeout 10s;
        proxy_buffering off;
    }
    add_header X-Content-Type-Options nosniff always;
}
"""
    return result


def observation_files(
    plan: Plan,
    *,
    sender: dict[str, Any],
    prometheus: str,
    rules: str,
    dashboard: dict[str, Any],
) -> dict[str, bytes]:
    """Parameterize canonical owner templates; never invent a second metrics set."""
    sender = copy.deepcopy(sender)
    if sender.get("mode") != "sender" or set(sender.get("destinations", {})) != {
        "logs",
        "traces",
        "metrics",
        "otlp_metrics",
    }:
        raise ValueError("ASC_INSTALL_SENDER_TEMPLATE_CHANGED")
    for key, path in {
        "logs": "/v1/logs",
        "traces": "/v1/traces",
        "metrics": "/api/v1/write",
        "otlp_metrics": "/v1/metrics",
    }.items():
        destination = sender["destinations"][key]
        if not isinstance(destination, str) or urlsplit(destination).path != path:
            raise ValueError("ASC_INSTALL_SENDER_TEMPLATE_CHANGED")
        sender["destinations"][key] = plan.observability.delivery_url + path
    marker = "    owner_id: advance-screening\n"
    if prometheus.count(marker) != 1 or "owner_instance:" in prometheus:
        raise ValueError("ASC_INSTALL_PROMETHEUS_TEMPLATE_CHANGED")
    prometheus = prometheus.replace(
        marker, marker + "    owner_instance: " + plan.installation_id + "\n"
    )
    selector = 'owner_id="advance-screening"'
    scoped = selector + ',owner_instance="' + plan.installation_id + '"'
    # Rules run in this owner's local Prometheus. external_labels are applied
    # only to remote writes, so adding those selectors here would disable them.
    if dashboard.get("uid") != "aelev-advance-screening":
        raise ValueError("ASC_INSTALL_DASHBOARD_TEMPLATE_CHANGED")
    raw = json.dumps(dashboard, ensure_ascii=False)
    if selector.replace('"', '\\"') not in raw:
        raise ValueError("ASC_INSTALL_DASHBOARD_TEMPLATE_CHANGED")
    prepared = json.loads(
        raw.replace(selector.replace('"', '\\"'), scoped.replace('"', '\\"'))
    )
    prepared["uid"] = grafana_scope(plan.installation_id)[1]

    def datasource(value: Any) -> None:
        if isinstance(value, dict):
            document = cast(dict[str, Any], value)
            if (
                document.get("type") == "prometheus"
                and document.get("uid") == "aelev-prometheus"
            ):
                document["uid"] = plan.observability.datasource_uid
            for item in document.values():
                datasource(item)
        elif isinstance(value, list):
            for item in cast(list[Any], value):
                datasource(item)

    datasource(prepared)
    return {
        "sender.local.json": json.dumps(sender, sort_keys=True).encode(),
        "prometheus.yml": prometheus.encode(),
        "rules.yml": rules.encode(),
        "dashboard.json": json.dumps(
            prepared, ensure_ascii=False, sort_keys=True
        ).encode(),
    }
