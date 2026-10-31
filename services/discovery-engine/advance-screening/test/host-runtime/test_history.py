"""Persistent technical history never depends on a model or real user service."""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "host-runtime"))

import asc_host_runtime as runtime  # noqa: E402
import asc_host_services as services  # noqa: E402


class HistoryTest(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.config = {
            "selection": {"backend": "metal"},
            "model_digest": "weights",
            "binary_digest": "engine",
        }

    def records(self) -> list[dict]:
        return [
            json.loads(line)
            for line in (self.root / "state-history.jsonl").read_text().splitlines()
        ]

    def test_heartbeats_do_not_duplicate_transition_or_reset_failure_time(self) -> None:
        runtime.state(
            self.root, self.config, "BLOCKED_MEMORY", "HOST_MEMORY_BUDGET_UNAVAILABLE"
        )
        first = json.loads((self.root / "status.json").read_text())
        runtime.state(
            self.root, self.config, "BLOCKED_MEMORY", "HOST_MEMORY_BUDGET_UNAVAILABLE"
        )
        last = json.loads((self.root / "status.json").read_text())
        self.assertEqual(len(self.records()), 1)
        self.assertEqual(first["last_error"], last["last_error"])
        self.assertNotEqual(first["updated_at"], last["updated_at"])

    def test_ready_stop_and_supervisor_restart_preserve_last_failure(self) -> None:
        runtime.state(
            self.root, self.config, "FAILED", "MODEL_PROCESS_EXITED", exit_code=-9
        )
        original = json.loads((self.root / "status.json").read_text())["last_error"]
        runtime.state(self.root, self.config, "STOPPED")
        with patch.object(runtime, "RUN_ID", "another-supervisor"):
            runtime.state(self.root, self.config, "STARTING")
            runtime.state(self.root, self.config, "READY")
        current = json.loads((self.root / "status.json").read_text())
        self.assertEqual(current["last_error"], original)
        self.assertEqual(original["exit_code"], -9)
        self.assertEqual(
            [v["state"] for v in self.records()],
            ["FAILED", "STOPPED", "STARTING", "READY"],
        )

    def test_engine_history_appends_and_old_offload_does_not_admit_new_process(
        self,
    ) -> None:
        path = self.root / "engine.log"
        path.write_text("MTL0 offloaded 33/33 layers to GPU\n")
        offset = path.stat().st_size
        with runtime.append_log(path) as log:
            log.write("new startup without offload\n")
        self.assertTrue(runtime.full_offload(path.read_text(), "metal"))
        self.assertFalse(
            runtime.full_offload(runtime.current_engine_log(path, offset), "metal")
        )
        self.assertTrue(path.read_text().startswith("MTL0 offloaded"))

    def test_incomplete_record_is_preserved_and_next_record_separated(self) -> None:
        path = self.root / "state-history.jsonl"
        path.write_bytes(b'{"incomplete":')
        runtime.state(self.root, self.config, "STARTING")
        self.assertTrue(path.read_bytes().startswith(b'{"incomplete":\n'))
        self.assertEqual(
            json.loads(path.read_text().splitlines()[1])["state"], "STARTING"
        )

    def test_log_symlink_refused_without_changing_target(self) -> None:
        target = self.root / "foreign"
        target.write_text("preserve")
        try:
            (self.root / "engine.log").symlink_to(target)
        except OSError:
            self.skipTest("symlinks unavailable")
        with (
            self.assertRaisesRegex(ValueError, "SYMLINK"),
            runtime.append_log(self.root / "engine.log"),
        ):
            self.fail("must not open foreign log")
        self.assertEqual(target.read_text(), "preserve")

    def test_journal_has_private_permissions(self) -> None:
        runtime.state(self.root, self.config, "STARTING")
        if os.name != "nt":
            self.assertEqual(
                (self.root / "state-history.jsonl").stat().st_mode & 0o777, 0o600
            )


class RegistrationTest(unittest.TestCase):
    def test_transient_bootstrap_does_not_repeat_bootout(self) -> None:
        with (
            patch.object(
                services.subprocess,
                "run",
                side_effect=[Mock(returncode=5), Mock(returncode=0)],
            ) as run,
            patch.object(services.time, "sleep") as pause,
        ):
            services.bootstrap("gui/test", Path("owned.plist"))
        self.assertEqual(run.call_count, 2)
        self.assertTrue(all(c.args[0][1] == "bootstrap" for c in run.call_args_list))
        pause.assert_called_once_with(2)

    def test_registration_attempts_are_finite(self) -> None:
        with (
            patch.object(
                services.subprocess, "run", return_value=Mock(returncode=5)
            ) as run,
            patch.object(services.time, "sleep") as pause,
            self.assertRaisesRegex(RuntimeError, "BOOTSTRAP_IO_ERROR"),
        ):
            services.bootstrap("gui/test", Path("owned.plist"))
        self.assertEqual(run.call_count, 3)
        self.assertEqual([c.args[0] for c in pause.call_args_list], [2, 5])

    def test_other_rejection_not_retried(self) -> None:
        with (
            patch.object(
                services.subprocess, "run", return_value=Mock(returncode=112)
            ) as run,
            patch.object(services.time, "sleep") as pause,
            self.assertRaisesRegex(RuntimeError, "BOOTSTRAP_REJECTED"),
        ):
            services.bootstrap("gui/test", Path("owned.plist"))
        self.assertEqual(run.call_count, 1)
        pause.assert_not_called()


if __name__ == "__main__":
    unittest.main()
