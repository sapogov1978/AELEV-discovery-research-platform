"""Native optimizer imports must not depend on the caller's working directory."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

SERVICE = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("script", ["asc_mlx_runner.py", "asc_mlx_export.py"])
def test_native_entrypoint_needs_no_external_pythonpath(
    script: str,
    tmp_path: Path,
) -> None:
    environment = {
        key: value
        for key, value in os.environ.items()
        if key not in {"PYTHONPATH", "PYTHONHOME"}
    }
    result = subprocess.run(
        [sys.executable, str(SERVICE / "training-runtime" / script), "--help"],
        cwd=tmp_path,
        env=environment,
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert result.returncode == 0, result.stderr
    assert "usage:" in result.stdout
