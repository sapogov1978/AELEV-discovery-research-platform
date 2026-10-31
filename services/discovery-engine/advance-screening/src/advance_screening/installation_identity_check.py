"""Read only one delivered SVID with the exact runtime validation boundary."""

from __future__ import annotations

import argparse
import json
import ssl
import sys
import uuid
from pathlib import Path
from typing import Any

from .workload_identity import ServerIdentity, identity


def verify(
    root: Path, installation: str, trust: str, environment: str, role: str
) -> dict[str, Any]:
    if str(uuid.UUID(installation)) != installation:
        raise ValueError("ASC_INSTALL_UUID_INVALID")
    expected = identity(trust, role, installation)
    # load_cert_chain also rejects a certificate/private-key mismatch. This
    # neither binds a listener nor claims a successful peer connection.
    ServerIdentity(root, expected, environment).current()
    return {
        "owner": "advance-screening",
        "schema_version": 1,
        "installation_id": installation,
        "environment": environment,
        "role": role,
        "spiffe_id": expected,
        "identity_ready": True,
        "peer_connection_verified": False,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--installation-id", required=True)
    parser.add_argument("--trust-domain", required=True)
    parser.add_argument(
        "--environment", choices=("local", "test", "production"), required=True
    )
    parser.add_argument("--role", choices=("control", "compute"), required=True)
    args = parser.parse_args()
    try:
        result = verify(
            Path("/run/svid"),
            args.installation_id,
            args.trust_domain,
            args.environment,
            args.role,
        )
    except (OSError, ValueError, ssl.SSLError):
        sys.stderr.write('{"code":"ASC_INSTALL_SPIRE_IDENTITY_UNCONFIRMED"}\n')
        raise SystemExit(1) from None
    sys.stdout.write(json.dumps(result, sort_keys=True) + "\n")


if __name__ == "__main__":
    main()
