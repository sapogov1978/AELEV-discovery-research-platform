"""CUDA orchestration failure boundaries; no GPU or real model is invoked."""

from __future__ import annotations

import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

SERVICE = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(SERVICE / "host-runtime"))

import asc_host_artifacts as artifacts  # noqa: E402
import asc_host_cuda_learning as cuda  # noqa: E402


class CudaLearningRuntimeTest(unittest.TestCase):
    def test_partial_is_archived_only_for_an_exact_known_attempt(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            partial = root / "training-jobs" / ("a" * 64)
            partial.mkdir(parents=True)
            (partial / "unfinished").write_bytes(b"preserve this computation")
            marker = {"owner": "advance-screening", "request_sha256": "a" * 64}
            with self.assertRaisesRegex(ValueError, "UNKNOWN_PARTIAL_PRESERVED"):
                cuda.preserve_partial(root, partial, marker)
            self.assertTrue((partial / "unfinished").exists())
            artifacts.save(partial / "attempt.json", marker)
            cuda.preserve_partial(root, partial, marker)
            self.assertFalse(partial.exists())
            saved = list((root / "training-interrupted").glob("*/unfinished"))
            self.assertEqual(len(saved), 1)
            self.assertEqual(saved[0].read_bytes(), b"preserve this computation")

    def test_cancellation_terminates_only_the_owned_child_and_preserves_log(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "runtime"
            (root / "learning").mkdir(parents=True)
            artifacts.save(
                root / "config.json", {"selection": {"devices": ["GPU-fixture"]}}
            )
            log = root / "learning/cuda-computation.log"
            log.write_bytes(b"previous attempt\n")
            stop = threading.Event()
            stop.set()
            child = Mock()
            child.poll.return_value = None
            with (
                patch.object(cuda, "available", return_value=True),
                patch.object(cuda.subprocess, "Popen", return_value=child) as launch,
                self.assertRaisesRegex(ValueError, "TRAINING_INTERRUPTED"),
            ):
                cuda.invoke(root, "train", [], stop, 123)
            child.terminate.assert_called_once()
            child.wait.assert_called_once_with(timeout=10)
            self.assertEqual(launch.call_args.kwargs["pass_fds"], (123,))
            self.assertEqual(log.read_bytes(), b"previous attempt\n")

    def test_only_a_safe_error_code_leaves_the_private_computation_log(self):
        with tempfile.TemporaryDirectory() as directory:
            log = Path(directory) / "computation.log"
            log.write_text(
                json.dumps({"reason": "unstructured external error"})
                + "\n"
                + json.dumps({"reason": "ASC_CUDA_TRAINING_MEMORY_UNAVAILABLE"})
                + "\n"
            )
            self.assertEqual(
                cuda.safe_reason(log, 0, "ASC_FALLBACK"),
                "ASC_CUDA_TRAINING_MEMORY_UNAVAILABLE",
            )
            self.assertEqual(
                cuda.safe_reason(log, log.stat().st_size, "ASC_FALLBACK"),
                "ASC_FALLBACK",
            )

    def test_training_requires_the_supervisors_actual_open_lock(self):
        with (
            tempfile.TemporaryDirectory() as directory,
            self.assertRaisesRegex(ValueError, "LOCK_HANDOFF_REQUIRED"),
        ):
            cuda.candidate(
                Path(directory),
                {},
                Path(directory) / "capsule",
                threading.Event(),
                None,
            )


if __name__ == "__main__":
    unittest.main()
