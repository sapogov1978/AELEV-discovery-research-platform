"""One semantic owner plan; final Compose variables are derived, not user-edited."""

from __future__ import annotations

import ipaddress
import re
import uuid
from typing import Any, Literal, Self
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .installation_docker import image_reference, private_subnet
from .installation_ui import public_url


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class Images(Strict):
    runtime: str
    ui: str
    installer: str
    compute: str
    sender: str
    postgresql_operator: str
    spire_runtime: str
    spire_operator: str
    gateway_operator: str

    @field_validator("*")
    @classmethod
    def reference(cls, value: str) -> str:
        return image_reference(value)


class Address(Strict):
    host: str
    port: int = Field(ge=1, le=65535)

    @field_validator("host")
    @classmethod
    def hostname(cls, value: str) -> str:
        try:
            ipaddress.ip_address(value)
            return value
        except ValueError:
            pass
        if len(value) > 253 or any(
            re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?", part) is None
            for part in value.split(".")
        ):
            raise ValueError("ASC_INSTALL_HOST_INVALID")
        return value


class PostgreSQL(Strict):
    addresses: list[Address] = Field(min_length=3, max_length=3)
    management_addresses: list[Address] = Field(min_length=3, max_length=3)
    database: str
    role: str
    admin_role: str

    @field_validator("database", "role", "admin_role")
    @classmethod
    def identifier(cls, value: str) -> str:
        if re.fullmatch(r"[a-z][a-z0-9_]{0,62}", value) is None:
            raise ValueError("ASC_INSTALL_SQL_IDENTIFIER_INVALID")
        return value

    @model_validator(mode="after")
    def separate(self) -> Self:
        if any(
            len({(address.host.casefold(), address.port) for address in members}) != 3
            for members in (self.addresses, self.management_addresses)
        ):
            raise ValueError("ASC_INSTALL_POSTGRESQL_DUPLICATE_MEMBER")
        if self.role == self.admin_role or self.database in {
            "postgres",
            "template0",
            "template1",
        }:
            raise ValueError("ASC_INSTALL_SQL_SCOPE_INVALID")
        if any(
            re.fullmatch(r"advance_screening(?:_[a-z0-9_]+)?", value) is None
            for value in (self.database, self.role)
        ):
            raise ValueError("ASC_INSTALL_SQL_OWNER_NAMESPACE_REQUIRED")
        if any(
            sql.host != management.host
            for sql, management in zip(
                self.addresses, self.management_addresses, strict=True
            )
        ):
            raise ValueError("ASC_INSTALL_POSTGRESQL_MEMBER_HOST_MISMATCH")
        return self


class Kafka(Strict):
    addresses: list[Address] = Field(min_length=1, max_length=16)
    protocol: Literal["SSL", "PLAINTEXT"]
    partitions: int = Field(default=6, ge=1, le=64)
    replicas: int = Field(default=1, ge=1, le=5)
    minimum_in_sync: int = Field(default=1, ge=1, le=5)

    @model_validator(mode="after")
    def quorum(self) -> Self:
        if self.minimum_in_sync > self.replicas:
            raise ValueError("ASC_INSTALL_KAFKA_QUORUM_INVALID")
        return self


class Identity(Strict):
    public_url: str
    operator_url: str
    realm: str = "aelev"
    operator_username: Literal["platform-operator"] = "platform-operator"

    @field_validator("public_url", "operator_url")
    @classmethod
    def https_origin(cls, value: str) -> str:
        public_url(value, origin_only=True)
        if not value.startswith("https://"):
            raise ValueError("ASC_INSTALL_IDENTITY_HTTPS_REQUIRED")
        return value

    @field_validator("realm")
    @classmethod
    def realm_name(cls, value: str) -> str:
        if re.fullmatch(r"[A-Za-z0-9_-]{1,128}", value) is None:
            raise ValueError("ASC_INSTALL_REALM_INVALID")
        return value


class Observability(Strict):
    platform_url: str
    grafana_url: str
    delivery_url: str
    datasource_uid: str = "aelev-prometheus"
    platform_audience: str = "platform-ui"

    @field_validator("platform_url", "grafana_url", "delivery_url")
    @classmethod
    def https_origin(cls, value: str) -> str:
        public_url(value, origin_only=True)
        if not value.startswith("https://"):
            raise ValueError("ASC_INSTALL_OBSERVATION_HTTPS_REQUIRED")
        return value

    @field_validator("datasource_uid", "platform_audience")
    @classmethod
    def identifier(cls, value: str) -> str:
        if re.fullmatch(r"[A-Za-z0-9_-]{1,128}", value) is None:
            raise ValueError("ASC_INSTALL_OBSERVATION_IDENTIFIER_INVALID")
        return value


class SPIRE(Strict):
    project: str
    trust_domain: str
    address: Address
    ttl_seconds: int = Field(default=300, ge=20, le=3600)

    @field_validator("project")
    @classmethod
    def project_name(cls, value: str) -> str:
        if re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,62}", value) is None:
            raise ValueError("ASC_INSTALL_SPIRE_PROJECT_INVALID")
        return value

    @field_validator("trust_domain")
    @classmethod
    def trust(cls, value: str) -> str:
        if (
            re.fullmatch(r"[a-z0-9]+(?:[.-][a-z0-9]+)*", value) is None
            or len(value) > 253
        ):
            raise ValueError("ASC_INSTALL_TRUST_DOMAIN_INVALID")
        return value


class Control(Strict):
    project: str
    api_url: str
    ui_url: str
    bind_address: str = "127.0.0.1"

    @field_validator("project")
    @classmethod
    def project_name(cls, value: str) -> str:
        if re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,62}", value) is None:
            raise ValueError("ASC_INSTALL_CONTROL_PROJECT_INVALID")
        return value

    @field_validator("api_url", "ui_url")
    @classmethod
    def origin(cls, value: str) -> str:
        public_url(value, origin_only=True)
        return value

    @field_validator("bind_address")
    @classmethod
    def binding(cls, value: str) -> str:
        ipaddress.ip_address(value)
        return value

    @model_validator(mode="after")
    def separate_origins(self) -> Self:
        if self.api_url == self.ui_url:
            raise ValueError("ASC_INSTALL_CONTROL_ORIGINS_CONFLICT")
        if (
            len(
                {
                    urlsplit(value).port
                    or (443 if value.startswith("https://") else 80)
                    for value in (self.api_url, self.ui_url)
                }
            )
            != 2
        ):
            raise ValueError("ASC_INSTALL_CONTROL_PORT_CONFLICT")
        if (
            any(value.startswith("http://") for value in (self.api_url, self.ui_url))
            and not ipaddress.ip_address(self.bind_address).is_loopback
        ):
            raise ValueError("ASC_INSTALL_LOOPBACK_HTTP_REQUIRED")
        return self


class Compute(Strict):
    project: str
    url: str
    backend: Literal["cpu", "cuda", "metal"]
    training: bool = True
    bind_address: str = "0.0.0.0"
    access_subnet: str | None = None
    node_id: str | None = None

    @field_validator("node_id")
    @classmethod
    def node(cls, value: str | None) -> str | None:
        if value is not None and (
            str(uuid.UUID(value)) != value or not uuid.UUID(value).int
        ):
            raise ValueError("ASC_INSTALL_COMPUTE_NODE_INVALID")
        return value

    @field_validator("access_subnet")
    @classmethod
    def subnet(cls, value: str | None) -> str | None:
        return None if value is None else private_subnet(value)

    @field_validator("project")
    @classmethod
    def project_name(cls, value: str) -> str:
        return Control.project_name(value)

    @field_validator("url")
    @classmethod
    def origin(cls, value: str) -> str:
        public_url(value, origin_only=True)
        host = urlsplit(value).hostname
        if not value.startswith("https://") or not host:
            raise ValueError("ASC_INSTALL_COMPUTE_HTTPS_REQUIRED")
        try:
            ipaddress.ip_address(host)
        except ValueError:
            Address.hostname(host)
            return value
        raise ValueError("ASC_INSTALL_COMPUTE_DNS_REQUIRED")

    @field_validator("bind_address")
    @classmethod
    def binding(cls, value: str) -> str:
        return Control.binding(value)


class Networks(Strict):
    access: str | None = None
    telemetry: str | None = None

    @field_validator("access", "telemetry")
    @classmethod
    def subnet(cls, value: str | None) -> str | None:
        return None if value is None else private_subnet(value)

    @model_validator(mode="after")
    def distinct(self) -> Self:
        if (self.access is None) != (self.telemetry is None):
            raise ValueError("ASC_INSTALL_NETWORK_PAIR_REQUIRED")
        if (
            self.access is not None
            and self.telemetry is not None
            and ipaddress.ip_network(self.access).overlaps(
                ipaddress.ip_network(self.telemetry)
            )
        ):
            raise ValueError("ASC_INSTALL_NETWORK_SUBNETS_OVERLAP")
        return self


class Plan(Strict):
    owner: Literal["advance-screening"]
    schema_version: Literal[1]
    installation_id: str
    environment: Literal["local", "test", "production"]
    images: Images
    control: Control
    compute: Compute
    postgresql: PostgreSQL
    kafka: Kafka
    identity: Identity
    observability: Observability
    spire: SPIRE
    gateway_url: str
    actor: str
    networks: Networks = Field(default_factory=Networks)
    host_gateway_aliases: list[str] = Field(default_factory=list, max_length=32)

    @field_validator("schema_version", mode="before")
    @classmethod
    def version(cls, value: Any) -> int:
        if type(value) is not int or value != 1:
            raise ValueError("ASC_INSTALL_PLAN_VERSION_INVALID")
        return value

    @field_validator("installation_id")
    @classmethod
    def installation(cls, value: str) -> str:
        if str(uuid.UUID(value)) != value or uuid.UUID(value).int == 0:
            raise ValueError("ASC_INSTALL_UUID_INVALID")
        return value

    @field_validator("gateway_url")
    @classmethod
    def gateway(cls, value: str) -> str:
        return Observability.https_origin(value)

    @field_validator("actor")
    @classmethod
    def actor_name(cls, value: str) -> str:
        if re.fullmatch(r"[A-Za-z0-9_.:@-]{1,128}", value) is None:
            raise ValueError("ASC_INSTALL_ACTOR_INVALID")
        return value

    @model_validator(mode="after")
    def deployment(self) -> Self:
        if len({self.control.project, self.compute.project, self.spire.project}) != 3:
            raise ValueError("ASC_INSTALL_PROJECTS_MUST_BE_SEPARATE")
        if any(
            re.fullmatch(r".+@sha256:[a-f0-9]{64}", reference) is None
            for reference in (self.images.installer, self.images.compute)
        ):
            raise ValueError("ASC_INSTALL_COMPUTE_PINNED_IMAGE_REQUIRED")
        if self.environment != "local" and self.kafka.protocol == "PLAINTEXT":
            raise ValueError("ASC_INSTALL_KAFKA_TLS_REQUIRED")
        if self.environment != "test" and self.spire.ttl_seconds < 300:
            raise ValueError("ASC_INSTALL_SPIRE_TTL_INVALID")
        if self.environment == "production":
            if self.host_gateway_aliases:
                raise ValueError("ASC_INSTALL_LOCAL_ROUTING_FORBIDDEN")
            if not self.control.api_url.startswith(
                "https://"
            ) or not self.control.ui_url.startswith("https://"):
                raise ValueError("ASC_INSTALL_CONTROL_HTTPS_REQUIRED")
            if any(
                re.fullmatch(r".+@sha256:[a-f0-9]{64}", reference) is None
                for reference in self.images.model_dump().values()
            ):
                raise ValueError("ASC_INSTALL_APPROVED_IMAGE_DIGEST_REQUIRED")
        hosts = (
            {
                urlsplit(value).hostname
                for value in (
                    self.identity.public_url,
                    self.identity.operator_url,
                    self.observability.platform_url,
                    self.observability.delivery_url,
                    self.observability.grafana_url,
                    self.gateway_url,
                )
            }
            | {address.host for address in self.postgresql.addresses}
            | {address.host for address in self.kafka.addresses}
        )
        if len(set(self.host_gateway_aliases)) != len(self.host_gateway_aliases) or any(
            name not in hosts
            or name in {"localhost", "api"}
            or name.startswith("advance-screening-")
            or re.fullmatch(r"[a-z0-9][a-z0-9.-]{0,252}", name) is None
            for name in self.host_gateway_aliases
        ):
            raise ValueError("ASC_INSTALL_LOCAL_ROUTING_INVALID")
        return self

    def public(self) -> dict[str, Any]:
        value = self.model_dump(mode="json")
        # Preserve old journal/selection hashes when the optional address plan
        # was not supplied. An absent subnet never selects one automatically.
        if self.compute.access_subnet is None:
            value["compute"].pop("access_subnet", None)
        if self.compute.node_id is None:
            value["compute"].pop("node_id", None)
        return value

    def agent_project(self, role: Literal["control", "compute"]) -> str:
        return "asc-" + self.installation_id.replace("-", "") + "-" + role + "-identity"

    def agent_compose_project(self, role: Literal["control", "compute"]) -> str:
        """Return the canonical operator-facing Compose group name."""
        return "aelev_infrastructure_spire_advance_screening_" + role + "_identity"

    def agent_container_name(self, role: Literal["control", "compute"]) -> str:
        """Return the stable operator-facing name; labels retain exact identity."""
        return "aelev_infrastructure_spire_advance_screening_" + role + "_agent"
