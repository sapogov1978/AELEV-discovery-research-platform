"""Owner API transport inputs; never an issuer or another service's key loader."""

from __future__ import annotations

import os
import ssl
import stat
from pathlib import Path


def api_tls_files() -> tuple[str | None, str | None]:
    certificate = os.environ.get("AELEV_DSC_API_TLS_CERT_FILE", "").strip()
    key = os.environ.get("AELEV_DSC_API_TLS_KEY_FILE", "").strip()
    if (
        not certificate
        and not key
        and os.environ.get("AELEV_DSC_ENVIRONMENT") == "local"
    ):
        return None, None
    if not certificate or not key:
        raise ValueError("DSC_API_TLS_REQUIRED")
    for filename in (certificate, key):
        if not stat.S_ISREG(Path(filename).lstat().st_mode):
            raise ValueError("DSC_API_TLS_REGULAR_FILE_REQUIRED")
    if stat.S_IMODE(Path(key).stat().st_mode) != 0o600:
        raise ValueError("DSC_API_TLS_KEY_EXPOSED")
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(certificate, key, password=lambda: "")
    return certificate, key
