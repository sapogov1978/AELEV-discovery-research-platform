"""Private operator pipe from the provider's published bootstrap output only."""

from __future__ import annotations

import base64
import stat
import sys
from pathlib import Path

from .installation_identity_import import NAMES
from .json_codec import encode


def read(root: Path) -> dict[str, str]:
    """Never mount or inspect SPIRE registration, audit, CA or node storage."""
    if any(path.is_symlink() for path in (root, *root.parents)):
        raise ValueError("ASC_INSTALL_SPIRE_EXPORT_PATH_INVALID")
    if stat.S_IMODE(root.stat().st_mode) != 0o700:
        raise ValueError("ASC_INSTALL_SPIRE_EXPORT_PATH_INVALID")
    result: dict[str, str] = {}
    for name in sorted(NAMES):
        path = root / name
        info = path.lstat()
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1
            or stat.S_IMODE(info.st_mode) != 0o600
            or not 0 < info.st_size <= 65536
        ):
            raise ValueError("ASC_INSTALL_SPIRE_EXPORT_FILE_INVALID")
        result[name] = base64.b64encode(path.read_bytes()).decode()
    return result


if __name__ == "__main__":
    # This pipe is captured privately by the owning installer, never its CLI log.
    sys.stdout.buffer.write(encode(read(Path("/run/bootstrap-export/package"))))
